"""Tests for Layer 1 computer-use browser step tools (docs/AGENT_LOOP_DESIGN.md §9.1–9.2)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from secretary.agent_loop import (
    COMPUTER_USE_MAX_STEPS,
    BrowserStepController,
    ComputerUseSession,
    PlannerCall,
    parse_simple_computer_command,
    run_agent_loop,
)
from secretary.agent_loop.gate import GateContext, evaluate_call
from secretary.agent_loop.schemas import ClickArgs, PressKeyArgs, TypeArgs
from secretary.agent_loop.tools import ToolContext
from secretary.collectors import sites as site_mod
from secretary.collectors.portal.agent_actions import InteractiveControl, PageObservation, WriteNeedsApproval
from secretary.config import Settings
from secretary.store import finance_db, repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=HKT)
DECOY_HKID = "Z987654(6)"


class _StubBrowser:
    def __init__(self, pages: dict[str, PageObservation] | None = None, *, raise_write: bool = False) -> None:
        self.url = "https://canvas.polyu.edu.hk/"
        self.pages = pages or {
            "https://canvas.polyu.edu.hk/": PageObservation(
                url="https://canvas.polyu.edu.hk/",
                title="Canvas Home",
                text="Welcome",
                controls=[
                    InteractiveControl(n=1, kind="link", label="Notices", url="https://canvas.polyu.edu.hk/notices", tier="T0"),
                    InteractiveControl(n=2, kind="input", label="HKID", name="hkid", tier="T2", block_reason="form input"),
                    InteractiveControl(n=3, kind="input", label="Password", type_attr="password", tier="T3", block_reason="password"),
                    InteractiveControl(n=4, kind="button", label="Register", tier="T2", block_reason="changes site"),
                    InteractiveControl(n=5, kind="select", label="Term", options=("Sem 1", "Sem 2"), tier="T0"),
                ],
            ),
            "https://canvas.polyu.edu.hk/notices": PageObservation(
                url="https://canvas.polyu.edu.hk/notices",
                title="Notices",
                text="Exam is 18 Jan 2027.",
                controls=[],
            ),
        }
        self.raise_write = raise_write
        self.enter_pressed = False
        self.typed: list[tuple[str, str]] = []
        self.keys: list[str] = []
        self.clicks: list[str] = []
        self.chosen: list[tuple[str, str]] = []

    def goto(self, url: str) -> None:
        self.url = url

    def observe(self) -> PageObservation:
        return self.pages[self.url]

    def click(self, ctrl: InteractiveControl, *, approved: bool = False) -> None:
        if self.raise_write and not approved:
            raise WriteNeedsApproval("form post blocked")
        self.clicks.append(ctrl.label)
        if ctrl.url and ctrl.url in self.pages:
            self.url = ctrl.url

    def fill(self, ctrl: InteractiveControl, text: str, *, approved: bool = False) -> None:
        self.typed.append((ctrl.label, text))

    def choose(self, ctrl: InteractiveControl, option: str, *, approved: bool = False) -> None:
        self.chosen.append((ctrl.label, option))

    def press_key(self, key: str, *, approved: bool = False, in_form: bool = False) -> None:
        self.keys.append(key)

    def scroll(self, direction: str) -> None:
        pass

    def back(self) -> None:
        self.url = "https://canvas.polyu.edu.hk/"

    def switch_tab(self, direction: str = "next") -> PageObservation | None:
        return self.pages["https://canvas.polyu.edu.hk/notices"]


def _env(tmp_path: Path, stub: _StubBrowser | None = None, **settings_kw):
    db = tmp_path / "cu.db"
    fdb = tmp_path / "fin.db"
    settings = Settings(
        _env_file=None,
        db_path=db,
        finance_db_path=fdb,
        data_label="simulated",
        computer_use_enabled=True,
        **settings_kw,
    )
    conn = connect(db)
    try:
        repo.add_site(
            conn,
            site_mod.new_site(
                name="Canvas",
                start_url="https://canvas.polyu.edu.hk/",
                kind="canvas",
                allowed_hosts=["canvas.polyu.edu.hk"],
            ),
            now=NOW,
        )
    finally:
        conn.close()
    fconn = finance_db.connect(fdb)
    try:
        finance_db.set_personal_detail(fconn, "hkid", DECOY_HKID, now=NOW)
    finally:
        fconn.close()
    br = stub or _StubBrowser()
    bsteps = BrowserStepController(br, allowed_hosts=("canvas.polyu.edu.hk",))
    sess = ComputerUseSession()
    ctx = ToolContext(
        db_path=db, settings=settings, llm=None, now_fn=lambda: NOW, owner_request="test",
        session=sess, browser_steps=bsteps, computer_use=True,
    )
    return ctx, br, sess


def test_step_tools_open_look_click_and_evidence(tmp_path: Path):
    ctx, br, sess = _env(tmp_path)
    seen_hashes: list[str] = []

    def planner(msgs, step):
        txt = str(msgs[-1]["content"])
        if "hash=" in txt:
            seen_hashes.append(txt.split("hash=", 1)[1].split()[0].strip())
        if step == 1:
            return PlannerCall(tool="open", args={"site": "Canvas", "url": "https://canvas.polyu.edu.hk/"}), None
        if step == 2:
            return PlannerCall(tool="click", args={"target": "browser", "n": 1, "snapshot_hash": seen_hashes[-1]}), None
        return PlannerCall(tool="finish", args={
            "answer": "Exam is 18 Jan 2027.",
            "evidence": [{"requirement": "notices read", "step": 2}],
        }), None

    res = run_agent_loop("check notices", ctx, planner=planner, computer_use=True)
    assert res.status == "done" and res.evidence_verified is True
    assert br.clicks == ["Notices"]
    assert res.step_timings and "total_ms" in res.step_timings[0]
    assert "plan_ms" in res.step_timings[0] and "gate_ms" in res.step_timings[0]


def test_stale_snapshot_is_recoverable_and_relooks(tmp_path: Path):
    ctx, br, sess = _env(tmp_path)
    hashes: list[str] = []

    def planner(msgs, step):
        txt = str(msgs[-1]["content"])
        if "hash=" in txt:
            hashes.append(txt.split("hash=", 1)[1].split()[0].strip())
        if step == 1:
            return PlannerCall(tool="look", args={"target": "browser"}), None
        if step == 2:
            return PlannerCall(tool="click", args={"target": "browser", "n": 1, "snapshot_hash": "deadbeef00000000"}), None
        if step == 3:
            return PlannerCall(tool="look", args={"target": "browser"}), None
        if step == 4:
            return PlannerCall(tool="click", args={"target": "browser", "n": 1, "snapshot_hash": hashes[-1]}), None
        return PlannerCall(tool="finish", args={
            "answer": "Done after re-look.",
            "evidence": [{"requirement": "opened notices", "step": 4}],
        }), None

    res = run_agent_loop("open notices", ctx, planner=planner, computer_use=True)
    assert res.status == "done"
    assert res.ledger.entries[1].status == "stale"
    assert br.clicks == ["Notices"]


def test_typing_resolves_vault_code_side_without_enter_or_leak(tmp_path: Path):
    ctx, br, sess = _env(tmp_path)
    obs = ctx.browser_steps.look()
    sess.last_browser_obs = obs

    # T2 box pauses on approval card first
    gctx = ctx.gate_ctx()
    v = evaluate_call("type", TypeArgs(target="browser", n=2, text="vault:hkid", snapshot_hash=obs.snapshot_hash), gctx)
    assert v.decision == "needs_approval" and v.tier == "T2"
    assert DECOY_HKID not in v.diff_summary

    # When executed with approval, fills real value with NO Enter and never returns secret
    from secretary.agent_loop.tools import run_type

    out = run_type(TypeArgs(target="browser", n=2, text="vault:hkid", snapshot_hash=obs.snapshot_hash), ctx, approved=True)
    assert br.typed == [("HKID", DECOY_HKID)]
    assert br.enter_pressed is False
    assert DECOY_HKID not in out.text
    assert "vault:hkid" in out.text

    # Raw HKID in planner args is T3-blocked
    v_raw = evaluate_call("type", TypeArgs(target="browser", n=2, text=DECOY_HKID, snapshot_hash=obs.snapshot_hash), gctx)
    assert v_raw.decision == "block" and v_raw.tier == "T3"


def test_write_needs_approval_pauses_on_t2_card(tmp_path: Path):
    stub = _StubBrowser(raise_write=True)
    ctx, _br, sess = _env(tmp_path, stub=stub)
    obs = ctx.browser_steps.look()
    sess.last_browser_obs = obs

    seq = iter([
        PlannerCall(tool="click", args={"target": "browser", "n": 1, "snapshot_hash": obs.snapshot_hash}),
    ])
    res = run_agent_loop("click notices", ctx, planner=lambda m, n: (next(seq), None), computer_use=True)
    assert res.status == "waiting_approval" and res.pending_approval is not None
    assert res.pending_approval["tool"] == "click"


def test_shortcut_tiers_and_unattended_blocking(tmp_path: Path):
    ctx, _br, sess = _env(tmp_path)
    obs = ctx.browser_steps.look()
    sess.last_browser_obs = obs
    gctx = ctx.gate_ctx()

    # T0 navigation
    assert evaluate_call("press_key", PressKeyArgs(key="PageDown", snapshot_hash=obs.snapshot_hash), gctx).decision == "allow"
    # T2 send/submit shortcuts
    assert evaluate_call("press_key", PressKeyArgs(key="Ctrl+Enter", snapshot_hash=obs.snapshot_hash), gctx).decision == "needs_approval"
    assert evaluate_call("press_key", PressKeyArgs(key="Alt+S", snapshot_hash=obs.snapshot_hash), gctx).decision == "needs_approval"
    assert evaluate_call("press_key", PressKeyArgs(key="Enter", snapshot_hash=obs.snapshot_hash, in_form=True), gctx).decision == "needs_approval"
    # T3 destructive shortcut includes guide hint
    v_del = evaluate_call("press_key", PressKeyArgs(key="Shift+Delete", snapshot_hash=obs.snapshot_hash), gctx)
    assert v_del.decision == "block" and v_del.tier == "T3" and v_del.guide_hint

    # Unattended blocks clicking/typing/shortcuts/desktop
    ugctx = GateContext(db_path=ctx.db_path, settings=ctx.settings, owner_request="x", unattended=True, session=sess)
    vc = evaluate_call("click", ClickArgs(target="browser", n=1, snapshot_hash=obs.snapshot_hash), ugctx)
    assert vc.decision == "block" and vc.unattended_stop is True


def test_computer_use_max_steps_is_30_and_simple_commands_run_without_llm(tmp_path: Path):
    assert COMPUTER_USE_MAX_STEPS == 30
    assert parse_simple_computer_command("scroll down").tool == "scroll"
    assert parse_simple_computer_command("向下捲").args["direction"] == "down"
    assert parse_simple_computer_command("next tab").tool == "switch_tab"
    assert parse_simple_computer_command("go back").tool == "back"
    assert parse_simple_computer_command("email my tutor about essay") is None

    ctx, _br, _sess = _env(tmp_path)
    # No planner passed -> simple command runs with 0 LLM calls through the gate
    res = run_agent_loop("scroll down", ctx, planner=None, computer_use=True)
    assert res.status == "done" and res.steps_taken == 1
    assert res.step_timings[0]["plan_ms"] == 0.0
    assert res.ledger.entries[0].tool == "scroll"
