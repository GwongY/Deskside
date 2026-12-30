"""Offline tests for desktop multi-box batch filling (`agent_loop/fast_filter.py`)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from secretary.agent_loop import fast_filter
from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.agent_loop.fast_filter import FilterFillPlan, FilterStep
from secretary.agent_loop.runner import AgentTaskState, _next_planned_call
from secretary.agent_loop.tools import ToolContext
from secretary.collectors.desktop.policy import DesktopControl, DesktopObservation
from secretary.config import Settings


def _d_obs(
    controls: tuple[DesktopControl, ...] | None = None,
    *,
    title: str = "Flash Deck - New card",
    has_password: bool = False,
    source_backend: str = "uia",
    snap: str = "dh1",
) -> DesktopObservation:
    ctrls = controls if controls is not None else (
        DesktopControl(n=1, control_type="edit", label="Front", tier="T0"),
        DesktopControl(n=2, control_type="edit", label="Back", tier="T0"),
        DesktopControl(n=3, control_type="combobox", label="Deck", tier="T0", options=("Bones", "Skull")),
        DesktopControl(n=4, control_type="button", label="Save card", tier="T0"),
        DesktopControl(n=5, control_type="button", label="Delete deck", tier="T2"),
    )
    return DesktopObservation(
        window_id="w1",
        app_id="flash deck",
        process_name="flashdeck.exe",
        title=title,
        text="New card form",
        controls=ctrls,
        has_password=has_password,
        source_backend=source_backend,
        snapshot_hash=snap,
        front_ok=True,
    )


def _ctx(tmp_path: Path, llm: Any, obs: DesktopObservation, *, req: str = "Add card Front: Wrist, Back: Scaphoid in Bones") -> ToolContext:
    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db",
                        agent_multi_step=True, agent_fast_filter=False, computer_use_enabled=True)
    return ToolContext(
        db_path=settings.db_path,
        settings=settings,
        llm=llm,
        now_fn=lambda: datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc),
        owner_request=req,
        computer_use=True,
        mode="live",
        session=ComputerUseSession(last_desktop_obs=obs),
    )


def test_desktop_eligible_guards_password_picture_and_repeated_form(tmp_path: Path) -> None:
    obs = _d_obs()
    ctx = _ctx(tmp_path, None, obs)
    assert fast_filter.eligible(ctx, obs, set()) is True
    assert fast_filter.eligible(ctx, obs, {fast_filter.page_key(obs)}) is False

    # Same window/form with updated snapshot hash after typing is not re-proposed
    updated = _d_obs(snap="dh2")
    assert fast_filter.eligible(ctx, updated, {fast_filter.page_key(obs)}) is False

    # Password window or picture backend is rejected
    assert fast_filter.eligible(ctx, _d_obs(has_password=True), set()) is False
    assert fast_filter.eligible(ctx, _d_obs(source_backend="picture"), set()) is False


def test_desktop_propose_and_next_planned_call_binds_desktop_steps(tmp_path: Path) -> None:
    seen_calls: list[dict[str, Any]] = []

    class _FakeLLM:
        def complete_planner_turn(self, **kw: Any):
            seen_calls.append(kw)
            return FilterFillPlan(steps=[
                FilterStep(tool="type", name="Front", text="Wrist"),
                FilterStep(tool="type", name="Back", text="Scaphoid"),
                FilterStep(tool="choose", name="Deck", option="Bones"),
                FilterStep(tool="click", name="Save card"),
            ]), {"role": "assistant", "content": "{}"}

    obs = _d_obs(controls=(
        DesktopControl(n=1, control_type="edit", label="Front", tier="T0"),
        DesktopControl(n=2, control_type="edit", label="Back", tier="T0"),
        DesktopControl(n=3, control_type="combobox", label="Deck", tier="T0", options=("Bones", "Skull")),
        DesktopControl(n=4, control_type="edit", label="Master PIN", tier="T3", is_password=True),
        DesktopControl(n=5, control_type="button", label="Save card", tier="T0"),
        DesktopControl(n=6, control_type="button", label="Delete deck", tier="T2"),
    ))
    ctx = _ctx(tmp_path, _FakeLLM(), obs)
    state = AgentTaskState(
        task_id="t1",
        owner_request=ctx.owner_request,
        computer_use=True,
        mode="live",
        app="flash deck",
        session=ctx.session,
    )

    first = _next_planned_call(state, ctx, step_num=2, has_custom_planner=False)
    assert first is not None
    assert first.tool == "type"
    assert first.args == {"target": "desktop", "n": 1, "snapshot_hash": "dh1", "text": "Wrist"}
    assert len(state.planned) == 3
    assert len(seen_calls) == 1
    assert seen_calls[0]["thinking"] is False
    user_text = seen_calls[0]["messages"][-1]["content"]
    assert "Master PIN" not in user_text
    assert "Delete deck" not in user_text

    # Second step binds to updated desktop snapshot hash
    state.session.last_desktop_obs = _d_obs(controls=obs.controls, snap="dh2")
    second = _next_planned_call(state, ctx, step_num=3, has_custom_planner=False)
    assert second is not None
    assert second.tool == "type"
    assert second.args == {"target": "desktop", "n": 2, "snapshot_hash": "dh2", "text": "Scaphoid"}


def test_desktop_vault_step_stops_if_window_title_changes() -> None:
    obs1 = _d_obs(title="Form A", snap="dh1")
    obs2 = _d_obs(title="Form B", snap="dh2")
    step = FilterStep(tool="type", name="Front", text="vault:student_id")

    call, code, _ = fast_filter.bind_step(step, obs2, fast_filter.seen_key(obs1))
    assert call is None
    assert code == "vault_page_changed"


def test_desktop_propose_drops_unlisted_click_target(tmp_path: Path) -> None:
    class _HallucinatingLLM:
        def complete_planner_turn(self, **kwargs):
            return FilterFillPlan(steps=[
                FilterStep(tool="type", name="To", text="Ben"),
                FilterStep(tool="type", name="Subject", text="Hi"),
                FilterStep(tool="click", name="Compose"),  # window title, not a listed T0 button
            ]), ""

    obs = _d_obs(
        title="Compose",
        controls=(
            DesktopControl(n=1, control_type="edit", label="To", tier="T0"),
            DesktopControl(n=2, control_type="edit", label="Subject", tier="T0"),
            DesktopControl(n=3, control_type="button", label="Send", tier="T2"),
        ),
    )
    ctx = _ctx(tmp_path, _HallucinatingLLM(), obs)
    steps = fast_filter.propose(_HallucinatingLLM(), ctx, obs, step="t_drop")
    assert [(s.tool, s.name) for s in steps] == [("type", "To"), ("type", "Subject")]
