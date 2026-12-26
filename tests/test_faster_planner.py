"""Offline tests for Part A (fast_filter parity & standalone switch) and Part B (short & quick planner modes)."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from secretary.agent_loop import fast_filter
from secretary.agent_loop.browser_steps import BrowserStepController, ComputerUseSession
from secretary.agent_loop.runner import THINKING_MAX_TOKENS, _default_planner, _quick_escalate, run_agent_loop
from secretary.agent_loop.schemas import PlannerCall
from secretary.agent_loop.tools import ToolContext
from secretary.collectors.portal.agent_actions import InteractiveControl, PageObservation
from secretary.config import Settings
from secretary.llm.client import LLMOutputError
from secretary.store import repo
from secretary.store.db import connect
from secretary.collectors import sites as site_mod

FIXED_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
HOST = "canvas.polyu.edu.hk"


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "sec.db",
        finance_db_path=tmp_path / "fin.db",
        notes_dir=tmp_path / "notes",
        data_label="simulated",
        computer_use_enabled=True,
        desktop_control_enabled=False,
        llm_planner_thinking=True,
        **overrides,
    )


def _seed_site(db_path: Path) -> None:
    conn = connect(db_path)
    try:
        repo.add_site(
            conn,
            site_mod.new_site(
                name="Canvas",
                start_url=f"https://{HOST}/",
                kind="canvas",
                allowed_hosts=[HOST],
            ),
            now=FIXED_NOW,
        )
    finally:
        conn.close()


class _FakeSimpleSurface:
    """Non-filter portal page (< 2 fillable controls) so fast_filter never triggers."""

    def __init__(self, obs: PageObservation) -> None:
        self._obs = obs

    def observe(self) -> PageObservation:
        return self._obs

    def goto(self, _url: str) -> PageObservation:
        return self._obs

    def click(self, _ctrl: InteractiveControl, **_kw: Any) -> PageObservation:
        return self._obs

    def back(self) -> PageObservation:
        return self._obs

    def scroll(self, _dir: str) -> PageObservation:
        return self._obs


class _RecordingLLM:
    def __init__(self, replies: list[PlannerCall | Exception]) -> None:
        self._replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def short_reply(self, **_kw: Any) -> tuple[str, float]:
        return "no", 0.2

    def complete_planner_turn(self, **kw: Any) -> tuple[PlannerCall, dict[str, Any]]:
        self.calls.append({
            "messages": copy.deepcopy(kw["messages"]),
            "max_tokens": kw["max_tokens"],
            "temperature": kw["temperature"],
            "thinking": kw["thinking"],
            "preserve_thinking": kw["preserve_thinking"],
        })
        nxt = self._replies.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt, {"role": "assistant", "content": nxt.model_dump_json()}


def _run_non_filter_trace(tmp_path: Path, **setting_overrides: Any) -> list[dict[str, Any]]:
    sub = tmp_path / ("_".join(f"{k}-{v}" for k, v in sorted(setting_overrides.items())) or "fast")
    sub.mkdir(parents=True, exist_ok=True)
    settings = _make_settings(sub, **setting_overrides)
    _seed_site(settings.db_path)

    obs = PageObservation(
        url=f"https://{HOST}/",
        title="Portal Home",
        text="COMP1011 lecture is on Monday 10:30 in PQ304.",
        tables=[],
        controls=[
            InteractiveControl(n=1, kind="link", label="Announcements", tier="T0", url=f"https://{HOST}/ann"),
            InteractiveControl(n=2, kind="input", label="Quick search", tier="T0"),
        ],
        snapshot_hash="snap-home-1",
    )
    llm = _RecordingLLM([
        PlannerCall(tool="open", args={"site": "Canvas", "url": f"https://{HOST}/"}, reason="open home"),
        PlannerCall(
            tool="finish",
            args={
                "answer": "COMP1011 lecture is on Monday 10:30 in PQ304.",
                "sources": [f"https://{HOST}/"],
                "evidence": [{"requirement": "lecture time", "step": 1, "note": "shown on home"}],
            },
            reason="done",
        ),
    ])
    ctx = ToolContext(
        db_path=settings.db_path,
        settings=settings,
        llm=llm,
        now_fn=lambda: FIXED_NOW,
        owner_request="When is COMP1011 lecture?",
        session=ComputerUseSession(mode="live"),
        browser_steps=BrowserStepController(_FakeSimpleSurface(obs), allowed_hosts=(HOST,)),
        assessor_fn=lambda _req, _entry: (True, "ok"),
        computer_use=True,
        mode="live",
    )
    res = run_agent_loop(ctx.owner_request, ctx, computer_use=True, mode="live")
    assert res.status == "done"
    return llm.calls


def _scrub_untrusted_tags(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    import re
    pat = re.compile(r"UNTRUSTED-[0-9a-f]+")
    out = []
    for c in calls:
        msgs = [{"role": m["role"], "content": pat.sub("UNTRUSTED-TAG", str(m["content"]))} for m in c["messages"]]
        out.append({**c, "messages": msgs})
    return out


def test_defaults_and_fast_filter_independent(tmp_path: Path):
    defaults = Settings(_env_file=None, db_path=tmp_path / "d.db", finance_db_path=tmp_path / "df.db")
    assert defaults.agent_fast_filter is True  # on since the 27 Dec check: same answers, faster filter pages
    assert defaults.agent_multi_step is False
    assert defaults.agent_planner_thinking_tokens == 1400
    assert defaults.agent_quick_planner is False

    filter_obs = PageObservation(
        url=f"https://{HOST}/timetable",
        title="Timetable",
        text="Pick filters",
        tables=[],
        controls=[
            InteractiveControl(n=1, kind="select", label="Semester", tier="T0", options=("Sem 1", "Sem 2")),
            InteractiveControl(n=2, kind="input", label="Course", tier="T0"),
        ],
        snapshot_hash="snap-flt-1",
    )
    s_on = _make_settings(tmp_path, agent_fast_filter=True, agent_multi_step=False)
    ctx = ToolContext(
        db_path=s_on.db_path, settings=s_on, llm=None, now_fn=lambda: FIXED_NOW,
        owner_request="Check Sem 2", computer_use=True, mode="live", session=ComputerUseSession(),
    )
    assert fast_filter.eligible(ctx, filter_obs, set()) is True


def test_part_a_prompt_and_params_identical_when_fast_filter_not_triggered(tmp_path: Path):
    fast_calls = _scrub_untrusted_tags(_run_non_filter_trace(tmp_path))
    ff_calls = _scrub_untrusted_tags(
        _run_non_filter_trace(tmp_path, agent_fast_filter=True, agent_multi_step=False)
    )
    multi_calls = _scrub_untrusted_tags(_run_non_filter_trace(tmp_path, agent_multi_step=True))

    assert len(fast_calls) == 2
    assert ff_calls == fast_calls
    assert multi_calls == fast_calls


def test_part_b_short_thinking_budget(tmp_path: Path):
    llm = _RecordingLLM([
        PlannerCall(tool="look", args={"target": "browser"}, reason="look"),
        PlannerCall(tool="look", args={"target": "browser"}, reason="look again"),
    ])
    s_default = _make_settings(tmp_path, agent_smart_planner=False)
    ctx_def = ToolContext(
        db_path=s_default.db_path, settings=s_default, llm=llm, now_fn=lambda: FIXED_NOW,
        owner_request="Check page", computer_use=True, mode="live", session=ComputerUseSession(),
    )
    planner_def = _default_planner(ctx_def)
    planner_def([{"role": "user", "content": "Owner request: Check page"}], 1)
    assert llm.calls[-1]["thinking"] is True
    assert llm.calls[-1]["max_tokens"] == THINKING_MAX_TOKENS == 1400

    s_short = _make_settings(tmp_path, agent_smart_planner=False, agent_planner_thinking_tokens=600)
    ctx_short = ToolContext(
        db_path=s_short.db_path, settings=s_short, llm=llm, now_fn=lambda: FIXED_NOW,
        owner_request="Check page", computer_use=True, mode="live", session=ComputerUseSession(),
    )
    planner_short = _default_planner(ctx_short)
    planner_short([{"role": "user", "content": "Owner request: Check page"}], 1)
    assert llm.calls[-1]["thinking"] is True
    assert llm.calls[-1]["max_tokens"] == 600


def test_part_b_quick_escalates_only_on_format_action_or_finish_failure(tmp_path: Path):
    assert _quick_escalate([{"role": "user", "content": "Owner request: Find midterm"}]) is False
    assert _quick_escalate([{"role": "user", "content": "Step 1 result (open, ok): welcome"}]) is False
    assert _quick_escalate([{"role": "user", "content": "Your last reply was not valid PlannerCall JSON (bad)."}]) is True
    assert _quick_escalate([{"role": "user", "content": "Your call to 'open' had invalid arguments (url: missing)."}]) is True
    assert _quick_escalate([{"role": "user", "content": "That tool does not exist. Use one of: open."}]) is True
    assert _quick_escalate([{"role": "user", "content": "Step 2 result (click, error): button missing"}]) is True
    assert _quick_escalate([{"role": "user", "content": "Step 2 stale (click): snapshot changed"}]) is True
    assert _quick_escalate([{"role": "user", "content": "Step 2 UNCERTAIN (click): timed out"}]) is True
    assert _quick_escalate([{"role": "user", "content": "Finish not accepted: evidence item(s) 1 not proved."}]) is True
    assert _quick_escalate([{"role": "user", "content": "You say it is not there, but these links were seen and never opened:\n- Exams"}]) is True

    llm = _RecordingLLM([
        PlannerCall(tool="look", args={"target": "browser"}, reason="step 1"),
        PlannerCall(tool="look", args={"target": "browser"}, reason="escalated after format error"),
        PlannerCall(tool="look", args={"target": "browser"}, reason="escalated after action error"),
        PlannerCall(tool="look", args={"target": "browser"}, reason="escalated after finish rejected"),
        PlannerCall(tool="look", args={"target": "browser"}, reason="back to non-thinking"),
        # Also verify malformed LLMOutputError fallback still works cleanly
        LLMOutputError("bad json"),
        PlannerCall(tool="look", args={"target": "browser"}, reason="recovered"),
    ])
    s_quick = _make_settings(tmp_path, agent_quick_planner=True)
    ctx_quick = ToolContext(
        db_path=s_quick.db_path, settings=s_quick, llm=llm, now_fn=lambda: FIXED_NOW,
        owner_request="Find exam", computer_use=True, mode="live", session=ComputerUseSession(),
    )
    planner = _default_planner(ctx_quick)
    planner([{"role": "user", "content": "Owner request: Find exam"}], 1)
    assert llm.calls[-1]["thinking"] is False and llm.calls[-1]["temperature"] == 0.0

    planner([{"role": "user", "content": "Your last reply was not valid PlannerCall JSON (bad)."}], 2)
    assert llm.calls[-1]["thinking"] is True and llm.calls[-1]["temperature"] == 1.0

    planner([{"role": "user", "content": "Step 2 result (click, error): failed"}], 3)
    assert llm.calls[-1]["thinking"] is True and llm.calls[-1]["temperature"] == 1.0

    planner([{"role": "user", "content": "Finish not accepted: evidence item(s) 1 not proved."}], 4)
    assert llm.calls[-1]["thinking"] is True and llm.calls[-1]["temperature"] == 1.0

    planner([{"role": "user", "content": "Step 4 result (open, ok): timetable loaded"}], 5)
    assert llm.calls[-1]["thinking"] is False and llm.calls[-1]["temperature"] == 0.0


def test_smart_thinks_when_stuck_and_before_giving_up(tmp_path: Path):
    look = PlannerCall(tool="look", args={"target": "browser"}, reason="look")
    ask = PlannerCall(tool="ask_user", args={"question": "Which course?"}, reason="ask")
    gone = PlannerCall(tool="finish", args={"answer": "The price is not shown on the page.", "evidence": []}, reason="done")
    found = PlannerCall(tool="finish", args={"answer": "It costs $5.", "evidence": []}, reason="done")
    llm = _RecordingLLM([look, look, look, look, ask, look, gone, look, found])
    s = _make_settings(tmp_path, agent_smart_planner=True, agent_fast_pick=False)
    ctx = ToolContext(
        db_path=s.db_path, settings=s, llm=llm, now_fn=lambda: FIXED_NOW,
        owner_request="Find the price", computer_use=True, mode="live", session=ComputerUseSession(),
    )
    planner = _default_planner(ctx)
    msgs = [{"role": "user", "content": "Step 1 result (look, ok): page"}]

    def page(snap: str) -> None:
        ctx.session.last_browser_obs = PageObservation(url=f"https://{HOST}/", title="", text="", tables=[], controls=[], snapshot_hash=snap)

    page("a")
    for n, thinks in ((1, False), (2, False), (3, True)):  # the third step on an unchanged page
        planner(msgs, n)
        assert llm.calls[-1]["thinking"] is thinks
    page("b")
    planner(msgs, 4)
    assert llm.calls[-1]["thinking"] is False
    page("c")
    call, _ = planner(msgs, 5)  # a question back to the owner is thought through once
    assert [c["thinking"] for c in llm.calls[-2:]] == [False, True] and call.tool == "look"
    page("d")
    call, _ = planner(msgs, 6)  # so is "it is not there"
    assert [c["thinking"] for c in llm.calls[-2:]] == [False, True] and call.tool == "look"
    page("e")
    call, _ = planner(msgs, 7)  # an answer goes straight to the evidence check
    assert llm.calls[-1]["thinking"] is False and call.tool == "finish"
