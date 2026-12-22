"""Tests for NOCA checks (§9.3b), Freefall modes/pause/double-Esc (§9.7), and dashboard pause/resume guards."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from secretary.agent_loop import (
    BrowserStepController,
    CancellationToken,
    ComputerUseSession,
    EvidenceItem,
    LedgerEntry,
    PauseController,
    PlannerCall,
    TaskLedger,
    UserActivityMonitor,
    assess_completion,
    resume_agent_loop,
    run_agent_loop,
)
from secretary.agent_loop.schemas import FinishArgs
from secretary.agent_loop.tools import ToolContext
from secretary.collectors import sites as site_mod
from secretary.collectors.portal.agent_actions import InteractiveControl, PageObservation
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.store import repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=HKT)


class _TimeoutBrowser:
    def __init__(self) -> None:
        self.clicks = 0
        self.loaded = False

    def goto(self, url: str) -> None:
        pass

    def observe(self) -> PageObservation:
        return PageObservation(
            url="https://canvas.polyu.edu.hk/",
            title="Canvas",
            text="Loaded!" if self.loaded else "Not loaded",
            controls=[
                InteractiveControl(n=1, kind="button", label="Load", tier="T0"),
                InteractiveControl(n=2, kind="button", label="Register", tier="T2", block_reason="changes site"),
                InteractiveControl(n=3, kind="button", label="Submit Final", type_attr="submit", tier="T3", block_reason="final submit"),
            ],
        )

    def click(self, ctrl: InteractiveControl, *, approved: bool = False) -> None:
        self.clicks += 1
        self.loaded = True
        if self.clicks == 1:
            raise TimeoutError("tab stalled mid-click")

    def fill(self, ctrl, text, *, approved: bool = False):
        pass

    def choose(self, ctrl, option, *, approved: bool = False):
        pass

    def press_key(self, key, *, approved: bool = False, in_form: bool = False):
        pass

    def scroll(self, direction):
        pass

    def back(self):
        pass

    def switch_tab(self, direction="next"):
        return None


def _ctx(tmp_path: Path, browser: _TimeoutBrowser, **kw):
    db = tmp_path / "nf.db"
    settings = Settings(_env_file=None, db_path=db, finance_db_path=tmp_path / "f.db", data_label="simulated")
    conn = connect(db)
    try:
        repo.add_site(
            conn,
            site_mod.new_site(name="Canvas", start_url="https://canvas.polyu.edu.hk/", kind="canvas",
                              allowed_hosts=["canvas.polyu.edu.hk"]),
            now=NOW,
        )
    finally:
        conn.close()
    return ToolContext(
        db_path=db, settings=settings, llm=None, now_fn=lambda: NOW, owner_request="test",
        session=ComputerUseSession(), browser_steps=BrowserStepController(browser, allowed_hosts=("canvas.polyu.edu.hk",)),
        computer_use=True, **kw,
    )


def test_evidence_gated_completion_rejects_missing_fabricated_error_and_assessor_no():
    ledger = TaskLedger()
    ledger.append(LedgerEntry(step=1, tool="look", args_summary={}, tier="T0", status="ok", observation="Page open"))
    ledger.append(LedgerEntry(step=2, tool="click", args_summary={}, tier="T0", status="error", observation="failed"))

    # Empty evidence when required -> not_checked
    a1 = assess_completion("do x", FinishArgs(answer="Done"), ledger, require_evidence=True)
    assert not a1.all_verified

    # Fabricated step number -> not_checked
    a2 = assess_completion("do x", FinishArgs(answer="Done", evidence=[EvidenceItem(requirement="saved", step=99)]), ledger)
    assert not a2.all_verified and "99" in a2.summary

    # Error step -> not_checked
    a3 = assess_completion("do x", FinishArgs(answer="Done", evidence=[EvidenceItem(requirement="clicked", step=2)]), ledger)
    assert not a3.all_verified and "error" in a3.summary

    # Small assessor says False -> not_checked
    a4 = assess_completion(
        "do x",
        FinishArgs(answer="Done", evidence=[EvidenceItem(requirement="slides saved", step=1)]),
        ledger,
        assessor_fn=lambda req, e: (False, "observation only showed home page"),
    )
    assert not a4.all_verified and "home page" in a4.summary

    # Valid ok step verified
    a5 = assess_completion(
        "do x",
        FinishArgs(answer="Done", evidence=[EvidenceItem(requirement="page open", step=1)]),
        ledger,
        assessor_fn=lambda req, e: (True, "confirmed"),
    )
    assert a5.all_verified


def test_reconciliation_instead_of_replay_after_timeout(tmp_path: Path):
    br = _TimeoutBrowser()
    ctx = _ctx(tmp_path, br)
    hashes: list[str] = []

    def planner(msgs, step):
        txt = str(msgs[-1]["content"])
        if "hash=" in txt:
            hashes.append(txt.split("hash=", 1)[1].split()[0].strip())
        if step == 1:
            return PlannerCall(tool="look", args={"target": "browser"}), None
        if step == 2:
            return PlannerCall(tool="click", args={"target": "browser", "n": 1, "snapshot_hash": hashes[-1]}), None
        if step == 3:
            # Attempt a mutating step before reconciling with look -> refused as stale
            return PlannerCall(tool="click", args={"target": "browser", "n": 2, "snapshot_hash": hashes[-1]}), None
        if step == 4:
            return PlannerCall(tool="look", args={"target": "browser"}), None
        return PlannerCall(tool="finish", args={
            "answer": "Loaded after reconciliation.",
            "evidence": [{"requirement": "page shows Loaded!", "step": 4}],
        }), None

    res = run_agent_loop("load", ctx, planner=planner, computer_use=True)
    assert res.status == "done" and br.clicks == 1
    assert any(e.status == "uncertain" for e in res.ledger.entries)


def test_replaying_exact_uncertain_call_stops_loop(tmp_path: Path):
    br = _TimeoutBrowser()
    ctx = _ctx(tmp_path, br)
    hashes: list[str] = []

    def planner(msgs, step):
        txt = str(msgs[-1]["content"])
        if "hash=" in txt:
            hashes.append(txt.split("hash=", 1)[1].split()[0].strip())
        if step == 1:
            return PlannerCall(tool="look", args={"target": "browser"}), None
        # Keep trying the exact same timed-out click
        return PlannerCall(tool="click", args={"target": "browser", "n": 1, "snapshot_hash": hashes[0]}), None

    res = run_agent_loop("load", ctx, planner=planner, computer_use=True)
    assert res.status == "stopped_uncertain" and br.clicks == 1


def test_dry_run_guide_modes_and_t3_guide_hints(tmp_path: Path):
    br = _TimeoutBrowser()
    ctx = _ctx(tmp_path, br)
    h: list[str] = []

    def plan_dry(msgs, step):
        txt = str(msgs[-1]["content"])
        if "hash=" in txt:
            h.append(txt.split("hash=", 1)[1].split()[0].strip())
        if step == 1:
            return PlannerCall(tool="look", args={"target": "browser"}), None
        if step == 2:
            # T2 Register does NOT pause or click in dry_run mode
            return PlannerCall(tool="click", args={"target": "browser", "n": 2, "snapshot_hash": h[-1]}), None
        return PlannerCall(tool="finish", args={
            "answer": "Dry run complete.",
            "evidence": [{"requirement": "looked at page", "step": 1}],
        }), None

    dry_res = run_agent_loop("register", ctx, planner=plan_dry, computer_use=True, mode="dry_run")
    assert dry_res.status == "done" and br.clicks == 0 and len(dry_res.dry_run_plan) == 1

    # Guide mode on T3 button gives owner instruction
    t3_dir = tmp_path / "t3"
    t3_dir.mkdir()
    ctx2 = _ctx(t3_dir, br)
    obs = ctx2.browser_steps.look()
    ctx2.session.last_browser_obs = obs
    t3_res = run_agent_loop(
        "submit",
        ctx2,
        planner=lambda m, n: (PlannerCall(tool="click", args={"target": "browser", "n": 3, "snapshot_hash": obs.snapshot_hash}), None),
        computer_use=True,
    )
    assert t3_res.status == "blocked" and t3_res.guide_steps
    assert "Submit Final" in t3_res.guide_steps[0]["instruction"]


def test_user_activity_pause_double_esc_and_resume(tmp_path: Path):
    br = _TimeoutBrowser()
    ctx = _ctx(tmp_path, br)
    tok = CancellationToken()
    pc = PauseController()
    t = [0.0]

    # Double-Esc within 0.6s cancels
    esc_mon = UserActivityMonitor(tok, pc, esc_probe=lambda: True, clock=lambda: t[0])
    assert esc_mon.poll() == "ok"
    t[0] = 0.3
    assert esc_mon.poll() == "cancelled_esc" and tok.is_cancelled()

    # Physical mouse/keyboard input pauses and preserves state for resume
    tok2 = CancellationToken()
    pc2 = PauseController()
    moved = [True]
    act_mon = UserActivityMonitor(tok2, pc2, activity_probe=lambda: moved[0], esc_probe=lambda: False)
    r1 = run_agent_loop(
        "look", ctx, pause_controller=pc2, activity_monitor=act_mon,
        planner=lambda m, n: (PlannerCall(tool="look", args={"target": "browser"}), None),
        computer_use=True,
    )
    assert r1.status == "paused_user_input" and r1.state is not None

    moved[0] = False
    seq = iter([
        PlannerCall(tool="look", args={"target": "browser"}),
        PlannerCall(tool="finish", args={"answer": "Resumed ok.", "evidence": [{"requirement": "read", "step": 1}]}),
    ])
    r2 = resume_agent_loop(
        r1.state, ctx, resume_from_pause=True, pause_controller=pc2, activity_monitor=act_mon,
        planner=lambda m, n: (next(seq), None),
    )
    assert r2.status == "done"


def test_pause_resume_endpoints_and_double_esc_ui(tmp_path: Path):
    db = tmp_path / "ui.db"
    connect(db).close()
    s = Settings(_env_file=None, db_path=db, finance_db_path=tmp_path / "f.db", data_label="simulated")
    app = create_dashboard_app(db, settings=s, llm=None)
    client = TestClient(app)
    r_pause = client.post("/api/agent-loop/pause", json={"run_id": "missing"})
    r_resume = client.post("/api/agent-loop/resume", json={"run_id": "missing"})
    assert r_pause.status_code == 200 and r_pause.json() == {"ok": True, "paused": False}
    assert r_resume.status_code == 200 and r_resume.json() == {"ok": True, "resumed": False}

    html = (Path(__file__).resolve().parents[1] / "secretary" / "dashboard" / "static" / "index.html").read_text(encoding="utf-8")
    assert "e.key !== 'Escape'" in html and "Stopped (Esc" in html
    assert "Evidence checks:" in html and "Your steps:" in html
