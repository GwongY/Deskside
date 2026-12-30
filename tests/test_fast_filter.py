"""Offline tests for code-triggered non-thinking batch fill (`agent_loop/fast_filter.py`)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from secretary.agent_loop import fast_filter
from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.agent_loop.fast_filter import FilterFillPlan, FilterStep
from secretary.agent_loop.runner import AgentTaskState, _next_planned_call, _record_plan_stop
from secretary.agent_loop.tools import ToolContext
from secretary.collectors.portal.agent_actions import InteractiveControl, PageObservation
from secretary.config import Settings


def _obs(
    url: str = "https://canvas.polyu.edu.hk/timetable",
    controls: list[InteractiveControl] | None = None,
    snap: str = "hash1",
) -> PageObservation:
    ctrls = controls if controls is not None else [
        InteractiveControl(n=1, kind="select", label="Semester", tier="T0", options=("Semester 1", "Semester 2")),
        InteractiveControl(n=2, kind="select", label="Department", tier="T0", options=("COMP", "ABCT")),
        InteractiveControl(n=3, kind="input", label="Course code", tier="T0"),
        InteractiveControl(n=4, kind="button", label="Show timetable", tier="T0"),
    ]
    return PageObservation(
        url=url,
        title="Timetable search",
        text="Select filters and click Show timetable.",
        tables=[],
        controls=ctrls,
        snapshot_hash=snap,
    )


def _ctx(tmp_path: Path, llm: Any, *, multi: bool = True, req: str = "Check Sem 2 ABCT2326 timetable") -> ToolContext:
    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db",
                        agent_multi_step=multi, agent_fast_filter=False, computer_use_enabled=True)
    from datetime import datetime, timezone
    return ToolContext(
        db_path=settings.db_path,
        settings=settings,
        llm=llm,
        now_fn=lambda: datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc),
        owner_request=req,
        computer_use=True,
        mode="live",
        session=ComputerUseSession(),
    )


def test_eligible_checks_flag_mode_snapshot_and_safe_controls(tmp_path: Path):
    obs = _obs()
    ctx_off = _ctx(tmp_path, llm=None, multi=False)
    assert fast_filter.eligible(ctx_off, obs, set()) is False

    ctx_on = _ctx(tmp_path, llm=None, multi=True)
    assert fast_filter.eligible(ctx_on, obs, set()) is True
    assert fast_filter.eligible(ctx_on, obs, {fast_filter.page_key(obs)}) is False
    # Same URL path (even with query params or a different snapshot hash) is not re-proposed
    updated_obs = _obs(url="https://canvas.polyu.edu.hk/timetable?sem=2#results", snap="hash2")
    assert fast_filter.eligible(ctx_on, updated_obs, {fast_filter.page_key(obs)}) is False
    # A different URL path is eligible
    other_path = _obs(url="https://canvas.polyu.edu.hk/exams", snap="hash2")
    assert fast_filter.eligible(ctx_on, other_path, {fast_filter.page_key(obs)}) is True

    # Password / T3 inputs do not count as safe filter controls
    pw_obs = _obs(controls=[
        InteractiveControl(n=1, kind="input", label="Username", tier="T3"),
        InteractiveControl(n=2, kind="input", label="Password", tier="T3", type_attr="password"),
        InteractiveControl(n=3, kind="button", label="Sign in", tier="T3"),
    ])
    assert fast_filter.eligible(ctx_on, pw_obs, set()) is False

    # Single filter control is not eligible
    one_obs = _obs(controls=[
        InteractiveControl(n=1, kind="input", label="Search", tier="T0"),
        InteractiveControl(n=2, kind="button", label="Go", tier="T0"),
    ])
    assert fast_filter.eligible(ctx_on, one_obs, set()) is False


def test_propose_uses_non_thinking_temp0_and_hides_password_controls(tmp_path: Path):
    seen_calls: list[dict[str, Any]] = []

    class _FakeLLM:
        def complete_planner_turn(self, **kw: Any):
            seen_calls.append(kw)
            return FilterFillPlan(steps=[
                FilterStep(tool="choose", name="Semester", option="Semester 2"),
                FilterStep(tool="type", name="Course code", text="ABCT2326"),
                FilterStep(tool="click", name="Show timetable"),
            ]), {"role": "assistant", "content": "{}"}

    obs = _obs(controls=[
        InteractiveControl(n=1, kind="select", label="Semester", tier="T0", options=("Semester 1", "Semester 2")),
        InteractiveControl(n=2, kind="input", label="Course code", tier="T0"),
        InteractiveControl(n=3, kind="input", label="Secret pin", tier="T3", type_attr="password"),
        InteractiveControl(n=4, kind="button", label="Show timetable", tier="T0"),
    ])
    ctx = _ctx(tmp_path, llm=_FakeLLM(), multi=True)
    steps = fast_filter.propose(ctx.llm, ctx, obs, step="agent_filter_2")
    assert len(steps) == 3
    assert len(seen_calls) == 1
    assert seen_calls[0]["thinking"] is False
    assert seen_calls[0]["temperature"] == 0.0
    user_text = seen_calls[0]["messages"][-1]["content"]
    assert "Secret pin" not in user_text
    assert "Semester 2" in user_text
    assert "Show timetable" in user_text


def test_bind_step_exact_near_vault_and_error_codes():
    obs = _obs(controls=[
        InteractiveControl(n=1, kind="button", label="View", near="ABCT2326", tier="T0"),
        InteractiveControl(n=2, kind="button", label="View", near="COMP1011", tier="T0"),
        InteractiveControl(n=3, kind="input", label="Student ID", tier="T0"),
    ])
    # Ambiguous without near
    call, code, _ = fast_filter.bind_step(FilterStep(tool="click", name="View"), obs, obs.url)
    assert call is None and code == "ambiguous"
    # Disambiguated with near
    call, code, _ = fast_filter.bind_step(FilterStep(tool="click", name="View", near="abct2326"), obs, obs.url)
    assert call is not None and code == "" and call.args["n"] == 1
    # Missing control
    call, code, _ = fast_filter.bind_step(FilterStep(tool="click", name="Nope"), obs, obs.url)
    assert call is None and code == "no_match"
    # Vault value refused when page changed (ignoring #fragment)
    same_frag = _obs(url="https://canvas.polyu.edu.hk/timetable#section", controls=obs.controls)
    call, code, _ = fast_filter.bind_step(
        FilterStep(tool="type", name="Student ID", text="vault:student_id"),
        same_frag,
        "https://canvas.polyu.edu.hk/timetable#top",
    )
    assert call is not None and code == ""
    other_page = _obs(url="https://canvas.polyu.edu.hk/other", controls=obs.controls)
    call, code, _ = fast_filter.bind_step(
        FilterStep(tool="type", name="Student ID", text="vault:student_id"),
        other_page,
        "https://canvas.polyu.edu.hk/timetable",
    )
    assert call is None and code == "vault_page_changed"


def test_bind_step_falls_back_to_unique_near_label_for_inputs():
    obs = PageObservation(
        url="https://school.example/filter",
        title="Room Filter",
        controls=[
            InteractiveControl(n=1, kind="input", label="YYYY-MM-DD", near="Date", tier="T2"),
            InteractiveControl(n=2, kind="input", label="20", near="Seats", tier="T2"),
        ],
    )
    call, code, _ = fast_filter.bind_step(FilterStep(tool="type", name="Date", text="2027-05-12"), obs, obs.url)
    assert code == "" and call is not None and call.args["n"] == 1 and call.args["text"] == "2027-05-12"
    call2, code2, _ = fast_filter.bind_step(FilterStep(tool="type", name="Seats", text="50"), obs, obs.url)
    assert code2 == "" and call2 is not None and call2.args["n"] == 2 and call2.args["text"] == "50"


def test_next_planned_call_queues_steps_and_clears_on_stop(tmp_path: Path):
    calls: list[str] = []

    class _FakeLLM:
        def complete_planner_turn(self, **kw: Any):
            calls.append(kw["step"])
            return FilterFillPlan(steps=[
                FilterStep(tool="choose", name="Semester", option="Semester 2"),
                FilterStep(tool="type", name="Course code", text="ABCT2326"),
                FilterStep(tool="click", name="Show timetable"),
            ]), {"role": "assistant", "content": "{}"}

    ctx = _ctx(tmp_path, llm=_FakeLLM(), multi=True)
    obs = _obs()
    session = ComputerUseSession()
    session.last_browser_obs = obs
    state = AgentTaskState(task_id="t1", owner_request=ctx.owner_request, session=session, computer_use=True, mode="live")

    c1 = _next_planned_call(state, ctx, step_num=1, has_custom_planner=False)
    assert c1 is not None and c1.tool == "choose" and c1.args["n"] == 1
    assert state.plans_written == 1 and len(state.planned) == 2 and len(calls) == 1

    c2 = _next_planned_call(state, ctx, step_num=2, has_custom_planner=False)
    assert c2 is not None and c2.tool == "type" and c2.args["n"] == 3 and len(calls) == 1

    # Simulate stop (e.g. T2 card or injection)
    _record_plan_stop(state, "needs_approval")
    assert state.planned == [] and state.plan_stops == {"needs_approval": 1}

    # Same URL path (even with a new snapshot hash or query params) is never re-proposed
    assert _next_planned_call(state, ctx, step_num=3, has_custom_planner=False) is None
    session.last_browser_obs = _obs(url="https://canvas.polyu.edu.hk/timetable?updated=1", snap="hash_after_filter")
    assert _next_planned_call(state, ctx, step_num=4, has_custom_planner=False) is None
    assert len(calls) == 1


def test_queued_filter_steps_survive_approved_t2_type_and_clear_on_decline(tmp_path: Path):
    from secretary.agent_loop.runner import resume_agent_loop, run_agent_loop
    from secretary.agent_loop.schemas import PlannerCall

    obs = PageObservation(
        url="https://canvas.polyu.edu.hk/filter",
        title="Room Filter",
        controls=[
            InteractiveControl(n=1, kind="select", label="building", options=("Select", "North"), tier="T0"),
            InteractiveControl(n=2, kind="input", label="YYYY-MM-DD", near="Date", tier="T2"),
            InteractiveControl(n=3, kind="input", label="20", near="Seats", tier="T2"),
            InteractiveControl(n=4, kind="button", label="Apply Filter", tier="T0"),
        ],
        snapshot_hash="h1",
    )

    class _FakeBrowser:
        def __init__(self) -> None:
            self.actions: list[tuple[str, int, str]] = []

        def current_url(self) -> str:
            return obs.url

        def look(self) -> PageObservation:
            return obs

        def choose(self, ctrl: InteractiveControl, option: str, snapshot_hash: str, approved: bool = False) -> tuple[PageObservation, str]:
            self.actions.append(("choose", ctrl.n, option))
            return obs, f"Chose '{option}'."

        def type_text(self, ctrl: InteractiveControl, text: str, snapshot_hash: str, approved: bool = False) -> tuple[PageObservation, str]:
            self.actions.append(("type", ctrl.n, text))
            return obs, f"Typed into [{ctrl.n}]."

        def click(self, ctrl: InteractiveControl, snapshot_hash: str, approved: bool = False) -> tuple[PageObservation, str]:
            self.actions.append(("click", ctrl.n, ""))
            return obs, "Clicked Apply Filter."

    class _BatchLLM:
        def complete_planner_turn(self, **kw: Any):
            if "agent_filter_" in kw.get("step", ""):
                return FilterFillPlan(steps=[
                    FilterStep(tool="choose", name="building", option="North"),
                    FilterStep(tool="type", name="Date", text="2027-05-12"),
                    FilterStep(tool="type", name="Seats", text="50"),
                    FilterStep(tool="click", name="Apply Filter"),
                ]), {"role": "assistant", "content": "{}"}
            return PlannerCall(tool="finish", args={"answer": "done", "evidence": []}, reason="done"), {"role": "assistant", "content": "{}"}

    def _run_case(approve_second: bool):
        from secretary.agent_loop.runner import _run_loop

        browser = _FakeBrowser()
        ctx = _ctx(tmp_path / ("ok" if approve_second else "deny"), llm=_BatchLLM(), multi=True)
        ctx.browser_steps = browser  # type: ignore[assignment]
        session = ctx.session
        assert session is not None
        session.last_browser_obs = obs
        session.record_hash(obs.snapshot_hash)
        state = AgentTaskState(
            task_id=f"t_{approve_second}",
            owner_request="Filter North 2027-05-12 50 seats",
            session=session,
            computer_use=True,
            mode="live",
        )
        res = _run_loop(state, ctx, max_steps=10, max_seconds=30.0)
        assert res.status == "waiting_approval" and res.pending_approval is not None
        assert res.pending_approval["tool"] == "type" and res.pending_approval["args"]["n"] == 2
        assert res.state is not None and len(res.state.planned) == 2  # type Seats + click Apply Filter kept
        res = resume_agent_loop(res.state, ctx, approval_granted=True, max_steps=10, max_seconds=30.0)
        assert res.status == "waiting_approval" and res.pending_approval is not None
        assert res.pending_approval["tool"] == "type" and res.pending_approval["args"]["n"] == 3
        assert res.state is not None and len(res.state.planned) == 1  # click Apply Filter kept
        res = resume_agent_loop(res.state, ctx, approval_granted=approve_second, max_steps=10, max_seconds=30.0)
        return res, browser

    res_ok, browser_ok = _run_case(approve_second=True)
    assert browser_ok.actions == [("choose", 1, "North"), ("type", 2, "2027-05-12"), ("type", 3, "50"), ("click", 4, "")]
    assert res_ok.state is not None and res_ok.state.plans_written == 1

    res_deny, browser_deny = _run_case(approve_second=False)
    assert res_deny.status == "cancelled"
    assert res_deny.state is not None and res_deny.state.planned == []
    assert res_deny.state.plan_stops.get("needs_approval") == 1
    assert browser_deny.actions == [("choose", 1, "North"), ("type", 2, "2027-05-12")]
