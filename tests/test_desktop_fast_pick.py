"""Tests for desktop T0 control fast-picking (`agent_loop/fast_pick.py`)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from secretary.agent_loop import fast_pick
from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.agent_loop.tools import ToolContext
from secretary.collectors.desktop.policy import DesktopControl, DesktopObservation
from secretary.config import Settings


def _obs(controls: tuple[DesktopControl, ...] | None = None, *, has_password: bool = False) -> DesktopObservation:
    ctrls = controls if controls is not None else (
        DesktopControl(n=1, control_type="tabitem", label="October", tier="T0"),
        DesktopControl(n=2, control_type="tabitem", label="November", tier="T0"),
        DesktopControl(n=3, control_type="tabitem", label="December", tier="T0"),
        DesktopControl(n=4, control_type="button", label="Delete all", tier="T2"),
        DesktopControl(n=5, control_type="button", label="Pay now", tier="T3"),
    )
    return DesktopObservation(
        window_id="w1",
        app_id="pocket ledger",
        process_name="pocketledger.exe",
        title="Pocket Ledger",
        text="Spending in December: Food HK$310",
        controls=ctrls,
        has_password=has_password,
        front_ok=True,
    )


def _ctx(tmp_path: Path, obs: DesktopObservation, *, req: str = "How much did I spend on Food in November?",
         desktop_steps: list[str] | None = None, desktop_typed: list[str] | None = None) -> ToolContext:
    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db",
                        agent_fast_pick=True, computer_use_enabled=True)
    sess = ComputerUseSession(
        last_desktop_obs=obs,
        desktop_steps=list(desktop_steps or ()),
        desktop_typed=list(desktop_typed or ()),
    )
    return ToolContext(
        db_path=settings.db_path,
        settings=settings,
        llm=None,
        now_fn=lambda: datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc),
        owner_request=req,
        computer_use=True,
        mode="live",
        session=sess,
    )


class _ScriptedLLM:
    def __init__(self, reply: str, sure: float, *, answered: tuple[str, float] = ("no", 0.99)) -> None:
        self.reply = reply
        self.sure = sure
        self.answered = answered
        self.asked: list[list[dict[str, Any]]] = []

    def short_reply(self, *, messages: list[dict[str, Any]], step: str, begin: str, **kw: Any) -> tuple[str, float]:
        if begin.startswith("Reply"):
            return self.answered
        self.asked.append(messages)
        return self.reply, self.sure


def _msgs(obs: DesktopObservation) -> list[dict[str, Any]]:
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "req"},
        {"role": "user", "content": f"Step 1 result (look, ok): hash={obs.snapshot_hash} app={obs.app_id} window=w1"},
    ]


def test_desktop_fast_pick_clicks_sure_t0_control_and_hides_t2_t3(tmp_path: Path) -> None:
    obs = _obs()
    ctx = _ctx(tmp_path, obs)
    llm = _ScriptedLLM("November", 0.96)

    choice = fast_pick.choose(llm, _msgs(obs), ctx, step="agent_pick_2")
    assert choice is not None and choice.call is not None
    assert choice.call.tool == "click"
    assert choice.call.args == {"target": "desktop", "n": 2, "snapshot_hash": obs.snapshot_hash}
    asked_text = llm.asked[0][-1]["content"]
    assert "November" in asked_text
    assert "Delete all" not in asked_text
    assert "Pay now" not in asked_text
    assert "<<<UNTRUSTED-" in asked_text


def test_desktop_fast_pick_skips_unsure_or_already_pressed_or_password_or_typed(tmp_path: Path) -> None:
    obs = _obs()
    # Low confidence -> None
    ctx = _ctx(tmp_path, obs)
    assert fast_pick.choose(_ScriptedLLM("November", 0.7), _msgs(obs), ctx, step="agent_pick_2") is None

    # Already pressed -> excluded from offer
    ctx_pressed = _ctx(tmp_path, obs, desktop_steps=["November"])
    assert fast_pick.choose(_ScriptedLLM("November", 0.99), _msgs(obs), ctx_pressed, step="agent_pick_2") is None

    # Password on screen -> never fast-pick
    pw_obs = _obs(has_password=True)
    ctx_pw = _ctx(tmp_path, pw_obs)
    assert fast_pick.choose(_ScriptedLLM("November", 0.99), _msgs(pw_obs), ctx_pw, step="agent_pick_2") is None

    # Typed text waiting in a box -> leave to _send_it_now / planner
    ctx_typed = _ctx(tmp_path, obs, desktop_typed=["hello"])
    assert fast_pick.choose(_ScriptedLLM("November", 0.99), _msgs(obs), ctx_typed, step="agent_pick_2") is None


def test_desktop_fast_pick_skips_multi_box_forms_and_respects_allow_answered(tmp_path: Path) -> None:
    form_obs = _obs(controls=(
        DesktopControl(n=1, control_type="edit", label="Front", tier="T0"),
        DesktopControl(n=2, control_type="edit", label="Back", tier="T0"),
        DesktopControl(n=3, control_type="button", label="Save card", tier="T0"),
    ))
    ctx_form = _ctx(tmp_path, form_obs, req="Add a flashcard")
    assert fast_pick.choose(_ScriptedLLM("Save card", 0.99), _msgs(form_obs), ctx_form, step="agent_pick_2", allow_answered=False) is None

    # allow_answered=False skips the answered_question check and clicks directly
    obs = _obs()
    ctx = _ctx(tmp_path, obs, req="Switch to November")
    llm = _ScriptedLLM("November", 0.95, answered=("yes", 0.99))
    choice = fast_pick.choose(llm, _msgs(obs), ctx, step="agent_pick_2", allow_answered=False)
    assert choice is not None and choice.call is not None
    assert choice.call.tool == "click" and choice.call.args["n"] == 2
