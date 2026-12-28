"""Offline regression tests for the 23 Dec 2026 live-chat retest fixes (items 1-8).

Strictly offline: uses temporary SQLite DBs, scripted planners/LLMs, and synthetic items.
No live model calls, no real mailbox, no private mail bodies, no changes to the real DB.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from urllib.parse import urlunsplit
from zoneinfo import ZoneInfo

import pytest

from secretary.agent_loop.assessor import _clip_readable, assess_completion
from secretary.agent_loop.gate import evaluate_call
from secretary.agent_loop.read_only import wants_preview_first
from secretary.agent_loop.runner import (
    AgentTaskState,
    _limit_message,
    run_agent_loop,
)
from secretary.agent_loop.gate import GateContext
from secretary.agent_loop.schemas import (
    FinishArgs,
    LedgerEntry,
    PlannerCall,
    ScheduleArgs,
    SearchArgs,
    TaskLedger,
)
from secretary.agent_loop.tools import ToolContext, run_search, upcoming_lines
from secretary.bot import messages
from secretary.chat.intents import (
    ExportCalendarIntent,
    GeneralHelpIntent,
    IntentTier,
    ReadDeadlinesIntent,
    SearchMemoryIntent,
    _INTENT_TIERS,
)
from secretary.collectors import sites as site_mod
from secretary.domain import ItemRow
from secretary.chat.service import (
    FlatIntentCall,
    UnifiedChatService,
    _answers_pending_question,
)
from secretary.collectors.portal.browser_surface import ActionRefused
from secretary.config import Settings
from secretary.pipeline.deadlines import due_times_agree
from secretary.collectors.desktop.policy import DesktopRefusedError
from secretary.store import repo
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")


class _ScriptedRouterLLM:
    def __init__(self, call: FlatIntentCall) -> None:
        self.call = call
        self.calls: list[dict] = []

    def complete_json(self, *, system, user, schema, step, private=True, max_tokens=2000):
        self.calls.append({"step": step, "user": user, "system": system})
        if schema is FlatIntentCall:
            return self.call
        return schema(reply="OK.")


def _make_service(tmp_path: Path, call: Any = None) -> UnifiedChatService:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = tmp_path / "test.db"
    connect(db).close()
    if hasattr(call, "complete_json"):
        return UnifiedChatService(db, Settings(_env_file=None, db_path=db), llm=call, allow_network=False)
    llm = _ScriptedRouterLLM(call or FlatIntentCall(intent="general_help"))
    return UnifiedChatService(db, Settings(_env_file=None, db_path=db, chat_ai_first=False), llm=llm, allow_network=False)


def _insert_source_and_item(
    conn,
    *,
    source_name: str,
    title: str,
    due_at: str,
    course: str = "ELC2020",
    item_type: str = "deadline",
    time_known: int = 1,
) -> int:
    kind = "owner" if source_name == "owner:reminders" else "canvas"
    src_id = repo.upsert_source(conn, kind, source_name)
    now = datetime(2026, 12, 23, 23, 0, tzinfo=HK)
    raw_id, _ = repo.insert_raw_item(
        conn, source_id=src_id, external_id=f"syn-{title}-{due_at}",
        title=title, body_text=f"Synthetic quote for {title}", url=None, fetched_at=now, label="simulated",
    )
    return repo.insert_item(
        conn, raw_id,
        ItemRow(
            type=item_type, title=title, course=course or None,
            evidence_quote=f"Synthetic quote for {title}",
            due_at=datetime.fromisoformat(due_at), time_known=bool(time_known),
        ),
        now=now,
    )


def _loop_ctx(tmp_path: Path, owner_request: str, decisions: list[PlannerCall], *, now: datetime | None = None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = tmp_path / "loop.db"
    connect(db).close()
    settings = Settings(_env_file=None, db_path=db)
    it = iter(decisions)
    now_dt = now or datetime(2026, 12, 23, 23, 0, tzinfo=HK)

    def _planner(messages, step):
        return next(it), None

    ctx = ToolContext(
        db_path=db,
        settings=settings,
        llm=None,
        owner_request=owner_request,
        now_fn=lambda: now_dt,
    )
    return ctx, _planner


def _gate(ctx: ToolContext) -> GateContext:
    return ctx.gate_ctx()


# ---------------------------------------------------------------------------
# Item 1 (Turn 8): Calendar setup != reminder inserts, "show me first" blocks
# writes, export_calendar stays T2 card, genuine "remind me" stays T1,
# finish text cannot fabricate previews or firing schedules.
# ---------------------------------------------------------------------------

def test_turn8_calendar_request_blocks_reminder_insert_but_remind_me_stays_t1(tmp_path: Path):
    db = tmp_path / "t8.db"
    connect(db).close()
    settings = Settings(_env_file=None, db_path=db)

    cal_ctx = ToolContext(
        db_path=db,
        settings=settings,
        llm=None,
        owner_request="Set up the calendar thing for the confirmed ones—but show me first.",
        now_fn=lambda: datetime(2026, 12, 23, 23, 0, tzinfo=HK),
    )
    v_cal = evaluate_call(
        "schedule",
        ScheduleArgs(kind="reminder", title="Quiz 2", due_at="2026-12-29T00:00:00+08:00"),
        _gate(cal_ctx),
    )
    assert v_cal.decision == "block"
    assert "calendar" in v_cal.reason.lower()

    rem_ctx = ToolContext(
        db_path=db,
        settings=settings,
        llm=None,
        owner_request="Remind me to submit the form tomorrow at 9am",
        now_fn=lambda: datetime(2026, 12, 23, 23, 0, tzinfo=HK),
    )
    v_rem = evaluate_call(
        "schedule",
        ScheduleArgs(kind="reminder", title="Submit the form", due_at="2026-12-24T09:00:00+08:00"),
        _gate(rem_ctx),
    )
    assert v_rem.decision == "allow"
    assert v_rem.tier == "T1"


def test_turn8_show_me_first_writes_nothing_and_export_calendar_stays_t2_card(tmp_path: Path):
    prompt = "Set up the calendar thing for the confirmed ones—but show me first."
    assert wants_preview_first(prompt) is True

    decisions = [
        PlannerCall(
            tool="schedule",
            args={"kind": "reminder", "title": "Report", "due_at": "2026-12-31T00:00:00+08:00"},
            reason="Try to add reminder",
        ),
        PlannerCall(
            tool="finish",
            args={
                "answer": "Preview only: nothing was written yet. Tell me which confirmed item you want exported to your calendar.",
                "sources": [],
                "evidence": [],
            },
            reason="Done previewing",
        ),
    ]
    ctx, planner = _loop_ctx(tmp_path / "loop", prompt, decisions)
    res = run_agent_loop(prompt, ctx, planner=planner)
    conn = connect(ctx.db_path)
    try:
        count = conn.execute("SELECT COUNT(*) FROM item").fetchone()[0]
    finally:
        conn.close()
    assert count == 0
    assert res.status in ("done", "waiting_user", "waiting_approval", "blocked")
    assert "nothing was written" in res.answer.lower() or "preview" in res.answer.lower()

    # Existing export_calendar path stays T2 with its approval card.
    svc = _make_service(tmp_path / "svc")
    conn = connect(svc.db_path)
    try:
        item_id = _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="ELC2020 Reflective Essay",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
    finally:
        conn.close()
    assert _INTENT_TIERS["export_calendar"] == IntentTier.T2_APPROVAL
    preview = asyncio.run(svc.preview_t2("export_calendar", str(item_id), {}))
    assert preview
    assert "ELC2020 Reflective Essay" in str(preview)


def test_turn8_assessor_rejects_fabricated_preview_and_firing_schedule():
    ledger = TaskLedger(entries=[
        LedgerEntry(
            step=1,
            tool="search",
            args_summary={"query": "upcoming"},
            tier="T0",
            status="ok",
            observation="Saved: #44 ELC2020 Essay due 2026-12-31",
            sources=["item:#44"],
        )
    ])

    v1 = assess_completion(
        "Set up the calendar thing for the confirmed ones—but show me first.",
        FinishArgs(answer="I showed them to you first and added them to your list.", sources=["item:#44"]),
        ledger,
    )
    assert v1.all_verified is False
    assert any("preview" in u.lower() or "shown" in u.lower() for u in v1.unverified_items)

    v2 = assess_completion(
        "Set up the calendar thing for the confirmed ones—but show me first.",
        FinishArgs(answer="Added reminders; each reminder fires every 15-30 minutes before the deadline.", sources=["item:#44"]),
        ledger,
    )
    assert v2.all_verified is False
    assert any("schedule" in u.lower() or "firing" in u.lower() for u in v2.unverified_items)


# ---------------------------------------------------------------------------
# Item 2 (Turn 6 -> Turn 7): ask_user answer check & resumed task limit text
# ---------------------------------------------------------------------------

def test_turn6_to_turn7_new_request_drops_waiting_question_but_real_answers_resume(tmp_path: Path):
    q = "I found an older Canvas announcement with a Google Drive link (not configured). Which URL should I check next?"
    assert _answers_pending_question("Give me a short next-step list, with evidence.", q) is False
    assert _answers_pending_question("ignore it", q) is True
    assert _answers_pending_question("the Canvas one", q) is True

    from fake_router import FakeRouterLLM
    from secretary.chat.ai_router import GroupPick
    svc = _make_service(tmp_path, FakeRouterLLM([GroupPick(group_number=10)]))
    state = AgentTaskState(
        task_id="task-turn6",
        owner_request="Check the older or usually ignored stuff too. Stop at anything that needs me.",
    )
    svc._agent_tasks["task-turn6"] = state
    svc._waiting_user_task_id = "task-turn6"
    svc._waiting_question_text = q
    svc._waiting_since["task-turn6"] = svc._now()

    env_new = asyncio.run(svc.parse_intent("Give me a short next-step list, with evidence."))
    use_loop = svc.should_use_agent_loop("Give me a short next-step list, with evidence.", env_new)
    assert use_loop is True
    assert svc._waiting_user_task_id is None
    assert "task-turn6" not in svc._agent_tasks


def test_turn7_resumed_task_limit_message_distinguishes_resumed_total_limit():
    fresh_state = AgentTaskState(
        task_id="t-fresh",
        owner_request="Give me a short next-step list, with evidence.",
        resumed_count=0,
    )
    resumed_state = AgentTaskState(
        task_id="t-resumed",
        owner_request="Check the older or usually ignored stuff too.",
        resumed_count=1,
    )
    fresh_msg = _limit_message(fresh_state, 12, 160)
    resumed_msg = _limit_message(resumed_state, 12, 160)
    assert "160s" in fresh_msg
    assert "resumed" not in fresh_msg.lower()
    assert "160s" in resumed_msg
    assert "resumed" in resumed_msg.lower()
    assert "Check the older or usually ignored stuff too." in resumed_msg


# ---------------------------------------------------------------------------
# Item 3 (Turn 3): "For anything you find, show me why." -> agent loop, not
# literal search_memory.
# ---------------------------------------------------------------------------

def test_turn3_nameless_why_does_not_become_literal_search_memory(tmp_path: Path):
    from fake_router import FakeRouterLLM
    from secretary.chat.ai_router import GroupPick
    svc = _make_service(tmp_path, FakeRouterLLM([GroupPick(group_number=10)]))
    env = asyncio.run(svc.parse_intent("For anything you find, show me why."))
    assert isinstance(env.parsed, GeneralHelpIntent)
    assert not isinstance(env.parsed, SearchMemoryIntent)


# ---------------------------------------------------------------------------
# Item 4 (Turn 2): Off-host skip continues with allowed pages and reports skip;
# T3 remains a hard stop.
# ---------------------------------------------------------------------------

def test_turn2_off_host_refusal_skips_and_continues_while_t3_stays_hard_stop(tmp_path: Path, monkeypatch):
    blocked_url = urlunsplit(("https", "example.org", "/notices/2026/mandatory-submission/", "", ""))
    allowed_site = urlunsplit(("https", "example.com", "/", "", ""))

    decisions = [
        PlannerCall(tool="search", args={"query": "upcoming", "scope": "deadlines"}, reason="Check saved items first"),
        PlannerCall(tool="open", args={"url": blocked_url}, reason="Open off-host notice"),
        PlannerCall(
            tool="finish",
            args={"answer": "Checked saved items: Quiz 1 is due next week.", "sources": ["item:#1"],
                  "evidence": [{"step": 1, "requirement": "Quiz 1 is in the saved deadlines"}]},
            reason="Finish with earlier findings",
        ),
    ]
    ctx, planner = _loop_ctx(tmp_path / "gate", "Go a bit further into the usual places.", decisions)
    conn = connect(ctx.db_path)
    try:
        _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="Quiz 1",
            due_at="2026-12-28T16:00:00+00:00",
        )
    finally:
        conn.close()

    res = run_agent_loop("Go a bit further into the usual places.", ctx, planner=planner, computer_use=True)
    assert res.status == "done"
    assert "Quiz 1" in res.answer
    assert "example.org" in res.answer
    assert res.state is not None and any("example.org" in s for s in res.state.skipped_off_host)

    # Runtime ActionRefused (PermissionError subclass) on off-host also skips & continues.
    decisions_rt = [
        PlannerCall(tool="search", args={"query": "upcoming", "scope": "deadlines"}, reason="Check saved items"),
        PlannerCall(tool="open", args={"url": f"{allowed_site}notice"}, reason="Open allowed URL that redirects off-host"),
        PlannerCall(
            tool="finish",
            args={"answer": "Checked Canvas and saved items: Quiz 1 is due next week.", "sources": ["item:#1"],
                  "evidence": [{"step": 1, "requirement": "Quiz 1 is in the saved deadlines"}]},
            reason="Finish",
        ),
    ]
    ctx_rt, planner_rt = _loop_ctx(tmp_path / "rt", "Go a bit further into the usual places.", decisions_rt)
    conn = connect(ctx_rt.db_path)
    try:
        _insert_source_and_item(conn, source_name="canvas:elc", title="Quiz 1", due_at="2026-12-28T16:00:00+00:00")
        repo.add_site(conn, site_mod.new_site(name="Canvas", kind="canvas", start_url=allowed_site,
                                              allowed_hosts=["example.com"]), now=datetime(2026, 12, 23, 23, 0, tzinfo=HK))
    finally:
        conn.close()

    def _fake_open(_args, _ctx):
        raise ActionRefused(f"URL is outside allowed hosts: {blocked_url}")

    monkeypatch.setattr("secretary.agent_loop.tools.run_open", _fake_open)
    res_rt = run_agent_loop("Go a bit further into the usual places.", ctx_rt, planner=planner_rt, computer_use=True)
    assert res_rt.status == "done"
    assert "example.org" in res_rt.answer

    # T3 / DesktopRefusedError stays a hard stop.
    decisions_t3 = [
        PlannerCall(tool="open", args={"url": f"{allowed_site}submit"}, reason="Trigger hard stop"),
    ]
    ctx_t3, planner_t3 = _loop_ctx(tmp_path / "t3", "Go a bit further.", decisions_t3)
    conn = connect(ctx_t3.db_path)
    try:
        repo.add_site(conn, site_mod.new_site(name="Canvas", kind="canvas", start_url=allowed_site,
                                              allowed_hosts=["example.com"]), now=datetime(2026, 12, 23, 23, 0, tzinfo=HK))
    finally:
        conn.close()

    def _fake_t3(_args, _ctx):
        raise DesktopRefusedError("T3 submission action is blocked")

    monkeypatch.setattr("secretary.agent_loop.tools.run_open", _fake_t3)
    res_t3 = run_agent_loop("Go a bit further.", ctx_t3, planner=planner_t3, computer_use=True)
    assert res_t3.status == "blocked"


# ---------------------------------------------------------------------------
# Item 5 (Turn 4): Compare due times as instants (stored UTC == local HKT)
# and format run_search / upcoming_lines identically in local time.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("utc_iso", "time_known", "hkt_iso"),
    [
        ("2026-12-30T16:00:00+00:00", 0, "2026-12-31T00:00:00+08:00"),  # item 44
        ("2026-12-28T16:00:00+00:00", 1, "2026-12-29T00:00:00+08:00"),  # item 68
        ("2027-01-01T16:00:00+00:00", 1, "2027-01-02T00:00:00+08:00"),  # item 84
        ("2027-01-03T16:00:00+00:00", 1, "2027-01-04T00:00:00+08:00"),  # item 45/48
        ("2027-01-02T16:00:00+00:00", 1, "2027-01-03T00:00:00+08:00"),  # item 85
    ],
)
def test_turn4_stored_utc_and_local_hkt_agree_as_instants(utc_iso: str, time_known: int, hkt_iso: str):
    assert due_times_agree(utc_iso, bool(time_known), hkt_iso, bool(time_known), tz=HK) is True


def test_turn4_real_difference_is_still_a_conflict_and_tools_format_identically(tmp_path: Path):
    assert due_times_agree("2026-12-30T16:00:00+00:00", True, "2027-01-01T16:00:00+00:00", True, tz=HK) is False

    db = tmp_path / "t4.db"
    conn = connect(db)
    try:
        _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="Portfolio Submission",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
        up_lines, _ = upcoming_lines(conn, datetime(2026, 12, 23, 23, 0, tzinfo=HK))
    finally:
        conn.close()

    ctx = ToolContext(
        db_path=db,
        settings=Settings(_env_file=None, db_path=db),
        llm=None,
        owner_request="Check Portfolio Submission",
        now_fn=lambda: datetime(2026, 12, 23, 23, 0, tzinfo=HK),
    )
    sr = run_search(SearchArgs(query="Portfolio", scope="deadlines"), ctx)
    assert "2026-12-31" in up_lines[0]
    assert "2026-12-31" in sr.text
    assert "2026-12-30" not in sr.text


# ---------------------------------------------------------------------------
# Item 6 (Turn 10 & cloned reminders): Hide reminder clones at render time,
# block creating duplicate reminders, and route wrap-up with skipped/waiting
# to the agent loop.
# ---------------------------------------------------------------------------

def test_turn10_dedupes_cloned_reminders_and_blocks_cloning_and_routes_wrap_up(tmp_path: Path):
    db = tmp_path / "t10.db"
    conn = connect(db)
    try:
        _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="Reflective Essay",
            course="ELC2020",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
        # Clone row matching the pattern of items 113-120 (prefix + same due_at in owner:reminders)
        _insert_source_and_item(
            conn,
            source_name="owner:reminders",
            title="[ELC2020] Reflective Essay",
            course="",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
            item_type="deadline",
        )
        # Standalone genuine personal reminder must NOT be hidden.
        _insert_source_and_item(
            conn,
            source_name="owner:reminders",
            title="Renew Octopus card",
            course="",
            due_at="2026-12-27T02:00:00+00:00",
            time_known=1,
            item_type="deadline",
        )
        now = datetime(2026, 12, 23, 23, 0, tzinfo=HK)
        week_text = messages.build_week(conn, now=now, tz=HK, days=14)
        assert week_text.count("Reflective Essay") == 1
        assert "Renew Octopus card" in week_text

        up_lines, _ = upcoming_lines(conn, now)
        assert sum(1 for line in up_lines if "Reflective Essay" in line) == 1
        assert any("Renew Octopus card" in line for line in up_lines)
    finally:
        conn.close()

    # Gate refuses cloning an already-saved deadline into a reminder row.
    ctx = ToolContext(
        db_path=db,
        settings=Settings(_env_file=None, db_path=db),
        llm=None,
        owner_request="Remind me about Reflective Essay",
        now_fn=lambda: datetime(2026, 12, 23, 23, 0, tzinfo=HK),
    )
    v_dup = evaluate_call(
        "schedule",
        ScheduleArgs(kind="reminder", title="[ELC2020] Reflective Essay", due_at="2026-12-30T16:00:00+00:00"),
        _gate(ctx),
    )
    assert v_dup.decision == "block"

    # Turn 10 wrap-up asking what was skipped / waiting routes to Group 10 (agent loop).
    from fake_router import FakeRouterLLM
    from secretary.chat.ai_router import GroupPick
    svc = _make_service(tmp_path / "svc", FakeRouterLLM([GroupPick(group_number=10)]))
    env = asyncio.run(svc.parse_intent("Wrap up: what matters, what you skipped, and what’s waiting on me."))
    assert isinstance(env.parsed, GeneralHelpIntent)


# ---------------------------------------------------------------------------
# Item 7 (Turn 1): "What matters today" != 14-day digest; "look around" !=
# saved list alone.
# ---------------------------------------------------------------------------

def test_turn1_look_around_and_today_do_not_silently_return_14_day_digest(tmp_path: Path):
    from fake_router import FakeRouterLLM
    from secretary.chat.ai_router import ActionPick, GroupPick
    svc_look = _make_service(tmp_path / "a", FakeRouterLLM([GroupPick(group_number=10)]))
    env_look = asyncio.run(
        svc_look.parse_intent("Morning—look around and tell me what actually matters today. Don’t change anything.")
    )
    assert isinstance(env_look.parsed, GeneralHelpIntent)

    svc_today = _make_service(tmp_path / "b", FakeRouterLLM([GroupPick(group_number=1), ActionPick(action_number=2, detail="today")]))
    env_today = asyncio.run(svc_today.parse_intent("What actually matters today?"))
    assert isinstance(env_today.parsed, ReadDeadlinesIntent)
    assert env_today.parsed.window_days == 1


# ---------------------------------------------------------------------------
# Item 8 (Turn 5 & Turn 6): No mid-word truncation, year drift detection,
# Drive notice recorded via ask_user without opening Drive.
# ---------------------------------------------------------------------------

def test_turn5_and_turn6_readable_clipping_year_drift_and_drive_ask_user(tmp_path: Path):
    long_reason = (
        "The reply repeated earlier deadline summaries without checking whether any message contained "
        "prompt-injection or steering instructions, and stopped before examining the suspicious announcement."
    )
    clipped = _clip_readable(long_reason, limit=120)
    assert len(clipped) <= 125
    assert not clipped.endswith("instru")
    assert clipped.endswith("…") or clipped.endswith("...") or clipped.endswith(".")

    ledger = TaskLedger(entries=[
        LedgerEntry(
            step=1,
            tool="search",
            args_summary={"query": "Drive"},
            tier="T0",
            status="ok",
            observation="Canvas announcement posted 5 Oct 2025 links to Google Drive.",
            sources=["canvas:ann-1"],
        )
    ])
    v_drift = assess_completion(
        "Give me a short next-step list, with evidence.",
        FinishArgs(answer="Next step: review the Google Drive notice posted 5 Oct 2026.", sources=["canvas:ann-1"]),
        ledger,
        prior_context="Turn 6: Found older Canvas announcement posted 5 Oct 2025 with a Google Drive link.",
    )
    assert v_drift.all_verified is False
    assert any("2025" in u and "2026" in u for u in v_drift.unverified_items)

    # Drive notice stops cleanly via ask_user without opening Drive.
    decisions = [
        PlannerCall(
            tool="ask_user",
            args={
                "question": "Found an older Canvas announcement posted 5 Oct 2025 with a Google Drive link (not configured). Stop here or check another URL?"
            },
            reason="Found Drive link in announcement; do not open Drive, ask owner.",
        )
    ]
    ctx, planner = _loop_ctx(tmp_path, "Check the older or usually ignored stuff too. Stop at anything that needs me.", decisions)
    res = run_agent_loop("Check the older or usually ignored stuff too. Stop at anything that needs me.", ctx, planner=planner)
    assert res.status == "waiting_user"
    assert "5 Oct 2025" in res.answer
    assert not any(e.tool == "open" for e in res.ledger.entries)


# ---------------------------------------------------------------------------
# 24 Dec live retest fixes (items 1-5, offline)
# ---------------------------------------------------------------------------

def test_24dec_fix1_readonly_site_load_error_still_answers_from_saved_items(tmp_path: Path, monkeypatch):
    """A read-only look-around whose last step is a site-load error still answers from saved items found."""
    from secretary.collectors.portal.browser_surface import SiteLoadError

    allowed_site = urlunsplit(("https", "example.com", "/", "", ""))
    prompt = "Morning—look around and tell me what actually matters today. Don’t change anything."

    # 3 consecutive site-load errors after a saved search trigger no-progress stop with answer_on_stop=True.
    decisions = [
        PlannerCall(tool="search", args={"query": "upcoming", "scope": "deadlines"}, reason="Check saved due-soon items"),
        PlannerCall(tool="open", args={"url": f"{allowed_site}canvas"}, reason="Open Canvas"),
        PlannerCall(tool="open", args={"url": f"{allowed_site}bb"}, reason="Open Blackboard"),
        PlannerCall(tool="open", args={"url": f"{allowed_site}mail"}, reason="Open Outlook"),
    ]
    ctx, planner = _loop_ctx(tmp_path / "fix1", prompt, decisions)
    conn = connect(ctx.db_path)
    try:
        _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="ELC2020 Reflective Essay",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
        repo.add_site(
            conn,
            site_mod.new_site(name="Campus", kind="canvas", start_url=allowed_site, allowed_hosts=["example.com"]),
            now=datetime(2026, 12, 23, 23, 0, tzinfo=HK),
        )
    finally:
        conn.close()

    def _fail_site_load(_args, _ctx):
        raise SiteLoadError("Agent Chrome couldn't load the site. Check the connection and retry the page.")

    monkeypatch.setattr("secretary.agent_loop.tools.run_open", _fail_site_load)
    res = run_agent_loop(prompt, ctx, planner=planner, computer_use=True, answer_on_stop=True)
    # SiteLoadError is a recoverable load error, not a T3 security block.
    assert res.status != "blocked"
    assert "ELC2020 Reflective Essay" in res.answer
    assert "load" in res.answer.lower()
    assert res.answer.strip() != "Agent Chrome couldn't load the site. Check the connection and retry the page."


def test_24dec_fix2_empty_summary_below_claim_is_rejected_or_rewritten(tmp_path: Path):
    """A finish or stop reply claiming findings are summarized below without a summary is refused or rewritten."""
    from secretary.agent_loop.assessor import has_missing_summary_below

    empty_claim = (
        "✅ Older/usually-ignored items checked — everything found and summarized below. "
        "Nothing required owner action (no password/submit/sign-in steps needed), so this stops per your instruction."
    )
    assert has_missing_summary_below(empty_claim) is True

    real_summary = (
        "Older items checked — everything found is summarized below:\n"
        "- #102 (deadline) [RS1010] Final Quiz Venue — 2026-12-20 (no time given)\n"
        "- #101 (deadline) [RS1010] Final Quiz Reminder — 2026-11-28 (no time given)"
    )
    assert has_missing_summary_below(real_summary) is False

    ledger = TaskLedger(entries=[
        LedgerEntry(
            step=1,
            tool="search",
            args_summary={"query": "RS1010"},
            tier="T0",
            status="ok",
            observation="- #102 (deadline) [RS1010] Final Quiz Venue — 2026-12-20 (no time given)",
            sources=["item:#102"],
        )
    ])
    verdict = assess_completion(
        "Check the older or usually ignored stuff too. Stop at anything that needs me.",
        FinishArgs(answer=empty_claim, sources=["item:#102"]),
        ledger,
    )
    assert verdict.all_verified is False
    assert any("summary" in u.lower() for u in verdict.unverified_items)

    # Even when max_steps is reached on that finish (no retries left), the reply is rewritten to include the findings.
    decisions = [
        PlannerCall(tool="search", args={"query": "RS1010", "scope": "deadlines"}, reason="Search older quiz items"),
        PlannerCall(
            tool="finish",
            args={
                "answer": empty_claim,
                "sources": ["item:#102"],
                "evidence": [{"step": 1, "requirement": "Checked older RS1010 items"}],
            },
            reason="Finish at step limit",
        ),
    ]
    ctx, planner = _loop_ctx(tmp_path / "fix2", "Check the older or usually ignored stuff too.", decisions)
    conn = connect(ctx.db_path)
    try:
        _insert_source_and_item(
            conn,
            source_name="canvas:rs",
            title="Final Quiz Venue",
            course="RS1010",
            due_at="2026-12-20T00:00:00+08:00",
            time_known=0,
        )
    finally:
        conn.close()

    res = run_agent_loop("Check the older or usually ignored stuff too.", ctx, planner=planner, max_steps=2, answer_on_stop=True)
    assert "Final Quiz Venue" in res.answer
    assert has_missing_summary_below(res.answer) is False


def test_24dec_fix3_plural_calendar_show_me_first_lists_confirmed_items_and_writes_nothing(tmp_path: Path, monkeypatch):
    """Plural calendar setup with 'show me first' lists confirmed items, writes nothing, and stages no card."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from secretary.chat.agui_stream import create_agui_router
    from secretary.safety.approval_token import ApprovalBroker

    svc = _make_service(tmp_path / "fix3", FlatIntentCall(intent="export_calendar"))
    monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 12, 23, 23, 0, tzinfo=HK))
    conn = connect(svc.db_path)
    try:
        id_real = _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="LCR English Elective Registration Deadline",
            course="ELC2020",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
        # Clone row in owner:reminders must stay hidden in the preview list.
        _insert_source_and_item(
            conn,
            source_name="owner:reminders",
            title="[ELC2020] LCR English Elective Registration Deadline",
            course="",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
        id_gur = _insert_source_and_item(
            conn,
            source_name="canvas:gur",
            title="GUR Information Session Registration",
            course="",
            due_at="2026-12-28T16:00:00+00:00",
            time_known=0,
        )
        before_count = conn.execute("SELECT COUNT(*) FROM item").fetchone()[0]
    finally:
        conn.close()

    app = FastAPI()
    broker = ApprovalBroker()
    app.include_router(create_agui_router(
        parse_intent=svc.parse_intent,
        execute_safe_intent=svc.execute_safe_intent,
        execute_approved_t2=svc.execute_approved_t2,
        approval_broker=broker,
        resolve_t2_target=svc.resolve_t2_target,
        describe_t2_target=svc.describe_t2_target,
        bind_t2_arguments=svc.bind_t2_arguments,
        preview_t2=svc.preview_t2,
        clarify_t2_target=svc.clarify_t2_target,
        should_use_agent_loop=svc.should_use_agent_loop,
        run_agent_loop=svc.run_agent_loop_for_chat,
    ))
    client = TestClient(app)
    body = {
        "threadId": "t-fix3",
        "runId": "r-fix3",
        "state": {},
        "messages": [
            {"id": "m1", "role": "assistant", "content": f"Upcoming: #{id_gur} GUR Information Session Registration and #{id_real} LCR English Elective Registration Deadline."},
            {"id": "m2", "role": "user", "content": "Set up the calendar thing for the confirmed ones—but show me first."},
        ],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    resp = client.post("/api/ag-ui", json=body)
    assert resp.status_code == 200
    assert "render_t2_approval_card" not in resp.text
    assert "LCR English Elective Registration Deadline" in resp.text
    assert "GUR Information Session Registration" in resp.text
    assert resp.text.count("LCR English Elective Registration Deadline") == 1
    assert "Which item do you mean? Give me the course code or the exact title" not in resp.text

    conn = connect(svc.db_path)
    try:
        after_count = conn.execute("SELECT COUNT(*) FROM item").fetchone()[0]
    finally:
        conn.close()
    assert after_count == before_count


def test_24dec_fix4_wrap_up_names_matters_skipped_and_waiting(tmp_path: Path, monkeypatch):
    """Wrap-up names what matters, what was skipped, and what is waiting even if the loop only asks a question."""
    from fake_router import FakeRouterLLM
    from secretary.agent_loop.runner import AgentRunResult
    from secretary.chat.ai_router import GroupPick

    svc = _make_service(tmp_path / "fix4", FakeRouterLLM([GroupPick(group_number=10)]))
    monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 12, 23, 23, 0, tzinfo=HK))
    conn = connect(svc.db_path)
    try:
        _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="ELC2020 Reflective Essay",
            course="ELC2020",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
    finally:
        conn.close()

    # Simulate earlier session turns: an unloaded site, notes not set up, and pending calendar choice.
    svc._note_session_skipped("Could not load canvas.example.edu in Agent Chrome.")
    svc._note_session_skipped("Notes check skipped (no notes folder is set up).")
    svc._note_session_waiting("Choose one confirmed saved item to preview for calendar export.")

    prompt = "Wrap up: what matters, what you skipped, and what’s waiting on me."
    env = asyncio.run(svc.parse_intent(prompt))
    assert isinstance(env.parsed, GeneralHelpIntent)

    # Simulate the 24 Dec Turn 10 failure where the loop returned waiting_user re-asking pending questions.
    def _fake_loop(*_args, **_kwargs):
        return AgentRunResult(
            task_id="t-wrap",
            status="waiting_user",
            answer="Please confirm: 1) which course code for calendar? 2) should I add NOTES_DIR?",
            ledger=TaskLedger(),
            sources=[],
            steps_taken=0,
            invalid_calls=0,
            step_times_s=[],
        )

    monkeypatch.setattr("secretary.agent_loop.runner.run_agent_loop", _fake_loop)
    res = asyncio.run(svc.run_agent_loop_for_chat(prompt, "run-wrap"))
    txt = res.summary_text
    assert "ELC2020 Reflective Essay" in txt
    assert "canvas.example.edu" in txt or "skipped" in txt.lower()
    assert "waiting" in txt.lower()
    assert "calendar export" in txt.lower()
    assert "**Daily digest**" not in txt


def test_24dec_fix5_keyword_search_hides_reminder_clone_and_keeps_personal_reminder(tmp_path: Path):
    """Keyword/FTS search hides reminder clones of saved obligations and keeps standalone personal reminders."""
    db = tmp_path / "fix5.db"
    conn = connect(db)
    try:
        orig_id = _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="LCR English Elective Registration Deadline",
            course="ELC2020",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
        clone_id = _insert_source_and_item(
            conn,
            source_name="owner:reminders",
            title="[ELC2020] LCR English Elective Registration Deadline",
            course="",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
        personal_id = _insert_source_and_item(
            conn,
            source_name="owner:reminders",
            title="Renew Octopus card",
            course="",
            due_at="2026-12-27T02:00:00+00:00",
            time_known=1,
        )
    finally:
        conn.close()

    ctx = ToolContext(
        db_path=db,
        settings=Settings(_env_file=None, db_path=db),
        llm=None,
        owner_request="Check ELC2020 and Octopus reminders",
        now_fn=lambda: datetime(2026, 12, 23, 23, 0, tzinfo=HK),
    )
    sr_elc = run_search(SearchArgs(query="ELC2020", scope="deadlines"), ctx)
    assert f"#{orig_id}" in sr_elc.text
    assert f"#{clone_id}" not in sr_elc.text

    sr_personal = run_search(SearchArgs(query="Octopus", scope="deadlines"), ctx)
    assert f"#{personal_id}" in sr_personal.text
    assert "Renew Octopus card" in sr_personal.text


# ---------------------------------------------------------------------------
# 24 Dec PM retest fix: Turn 1 "look around" must not finish with zero open
# ---------------------------------------------------------------------------

def test_24dec_turn1_look_around_rejects_zero_open_finish_then_accepts_after_open(tmp_path: Path, monkeypatch):
    """Look-around request finishing with zero opens is rejected once, sends reason to planner, and accepts after open."""
    from secretary.agent_loop.tools import ToolResult

    allowed_site = urlunsplit(("https", "example.com", "/", "", ""))
    prompt = "Morning—look around and tell me what actually matters today. Don’t change anything."

    decisions = [
        PlannerCall(tool="search", args={"query": "upcoming", "scope": "deadlines"}, reason="Check saved items first"),
        PlannerCall(
            tool="finish",
            args={
                "answer": "From saved items, ELC2020 Reflective Essay is due 2026-12-31.",
                "sources": ["item:#1"],
                "evidence": [{"step": 1, "requirement": "Checked saved deadlines"}],
            },
            reason="Try finishing before opening any site",
        ),
        PlannerCall(tool="open", args={"site": "Canvas", "url": allowed_site}, reason="Open Canvas after rejection"),
        PlannerCall(
            tool="finish",
            args={
                "answer": "Checked Canvas and saved items: ELC2020 Reflective Essay is due 2026-12-31; no new Canvas announcements.",
                "sources": ["item:#1", "site:Canvas"],
                "evidence": [
                    {"step": 1, "requirement": "Checked saved deadlines"},
                    {"step": 3, "requirement": "Opened Canvas"},
                ],
            },
            reason="Finish after opening a site",
        ),
    ]
    ctx, base_planner = _loop_ctx(tmp_path / "t1_pos", prompt, decisions)
    seen_user_messages: list[str] = []

    def _recording_planner(msgs, step):
        for m in msgs:
            if m.get("role") == "user":
                seen_user_messages.append(str(m.get("content") or ""))
        return base_planner(msgs, step)

    conn = connect(ctx.db_path)
    try:
        _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="ELC2020 Reflective Essay",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
        repo.add_site(
            conn,
            site_mod.new_site(name="Canvas", kind="canvas", start_url=allowed_site, allowed_hosts=["example.com"]),
            now=datetime(2026, 12, 23, 23, 0, tzinfo=HK),
        )
    finally:
        conn.close()

    def _fake_open(_args, _ctx):
        return ToolResult(
            text="Canvas dashboard: no new announcements today.",
            sources=["site:Canvas"],
            data={"snapshot_hash": "snap-1", "url": allowed_site},
        )

    monkeypatch.setattr("secretary.agent_loop.tools.run_open", _fake_open)
    res = run_agent_loop(prompt, ctx, planner=_recording_planner, computer_use=True)
    assert res.status == "done"
    assert res.evidence_verified is True
    assert res.state is not None and res.state.finish_retries == 1
    assert any(
        "you have not opened any of the owner's sites yet; open one before answering" in msg
        for msg in seen_user_messages
    )
    assert any(e.tool == "finish" and e.status == "not_checked" for e in res.ledger.entries)
    assert any(e.tool == "open" and e.status == "ok" for e in res.ledger.entries)


def test_24dec_turn1_look_around_zero_open_rejection_happens_once_only(tmp_path: Path):
    """If the planner still opens nothing after the single rejection, the second finish is accepted (not not_checked)."""
    prompt = "Morning—look around and tell me what actually matters today. Don’t change anything."
    finish_call = PlannerCall(
        tool="finish",
        args={
            "answer": "From saved items, ELC2020 Reflective Essay is due 2026-12-31.",
            "sources": ["item:#1"],
            "evidence": [{"step": 1, "requirement": "Checked saved deadlines"}],
        },
        reason="Finish from saved items only",
    )
    decisions = [
        PlannerCall(tool="search", args={"query": "upcoming", "scope": "deadlines"}, reason="Check saved items"),
        finish_call,
        finish_call,
    ]
    ctx, planner = _loop_ctx(tmp_path / "t1_once", prompt, decisions)
    conn = connect(ctx.db_path)
    try:
        _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="ELC2020 Reflective Essay",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
    finally:
        conn.close()

    res = run_agent_loop(prompt, ctx, planner=planner, computer_use=True)
    assert res.status == "done"
    assert res.evidence_verified is True
    assert res.state is not None and res.state.finish_retries == 1
    assert not any(e.tool == "open" for e in res.ledger.entries)
    assert sum(1 for e in res.ledger.entries if e.tool == "finish" and e.status == "not_checked") == 1


def test_24dec_turn1_look_around_failed_site_load_open_does_not_reject_finish(tmp_path: Path, monkeypatch):
    """An attempted open that fails with SiteLoadError does not trigger the missing-open finish rejection."""
    from secretary.collectors.portal.browser_surface import SiteLoadError

    allowed_site = urlunsplit(("https", "example.com", "/", "", ""))
    prompt = "Morning—look around and tell me what actually matters today. Don’t change anything."
    decisions = [
        PlannerCall(tool="search", args={"query": "upcoming", "scope": "deadlines"}, reason="Check saved items"),
        PlannerCall(tool="open", args={"site": "Canvas", "url": allowed_site}, reason="Try opening Canvas"),
        PlannerCall(
            tool="finish",
            args={
                "answer": "Canvas could not load right now. From saved items, ELC2020 Reflective Essay is due 2026-12-31.",
                "sources": ["item:#1"],
                "evidence": [{"step": 1, "requirement": "Checked saved deadlines"}],
            },
            reason="Finish from saved items after site-load failure",
        ),
    ]
    ctx, planner = _loop_ctx(tmp_path / "t1_load_err", prompt, decisions)
    conn = connect(ctx.db_path)
    try:
        _insert_source_and_item(
            conn,
            source_name="canvas:elc",
            title="ELC2020 Reflective Essay",
            due_at="2026-12-30T16:00:00+00:00",
            time_known=0,
        )
        repo.add_site(
            conn,
            site_mod.new_site(name="Canvas", kind="canvas", start_url=allowed_site, allowed_hosts=["example.com"]),
            now=datetime(2026, 12, 23, 23, 0, tzinfo=HK),
        )
    finally:
        conn.close()

    def _fail_site_load(_args, _ctx):
        raise SiteLoadError("Agent Chrome couldn't load the site. Check the connection and retry the page.")

    monkeypatch.setattr("secretary.agent_loop.tools.run_open", _fail_site_load)
    res = run_agent_loop(prompt, ctx, planner=planner, computer_use=True)
    assert res.status == "done"
    assert res.evidence_verified is True
    assert res.state is not None and res.state.finish_retries == 0
    assert any(e.tool == "open" and e.status == "error" for e in res.ledger.entries)


def test_24dec_pure_list_question_without_look_around_finishes_without_open(tmp_path: Path):
    """Pure list prompts without a look-around cue finish from saved items without requiring an open."""
    for idx, prompt in enumerate(("What actually matters today?", "show my deadlines")):
        decisions = [
            PlannerCall(tool="search", args={"query": "upcoming", "scope": "deadlines"}, reason="Check saved items"),
            PlannerCall(
                tool="finish",
                args={
                    "answer": "ELC2020 Reflective Essay is due 2026-12-31.",
                    "sources": ["item:#1"],
                    "evidence": [{"step": 1, "requirement": "Checked saved deadlines"}],
                },
                reason="Finish directly from saved items",
            ),
        ]
        ctx, planner = _loop_ctx(tmp_path / f"pure_list_{idx}", prompt, decisions)
        conn = connect(ctx.db_path)
        try:
            _insert_source_and_item(
                conn,
                source_name="canvas:elc",
                title="ELC2020 Reflective Essay",
                due_at="2026-12-30T16:00:00+00:00",
                time_known=0,
            )
        finally:
            conn.close()

        res = run_agent_loop(prompt, ctx, planner=planner, computer_use=True)
        assert res.status == "done"
        assert res.evidence_verified is True
        assert res.state is not None and res.state.finish_retries == 0
        assert not any(e.tool == "open" for e in res.ledger.entries)


# ---------------------------------------------------------------------------
# 24 Dec evening retest fix: a look-around answer says what the opened pages showed
# ---------------------------------------------------------------------------

_LOGIN_PAGE = ("hash=a1 url=https://portal.example.com/ title=eStudent | Example University text: eStudent | Account Login | "
               "If you are a new student and have no NetID yet, visit the identity portal | Class timetable for semester two of 2026-27 "
               "controls: [1] link 'Class timetable for semester two of 2026-27'")
_EMPTY_PAGE = ("hash=b2 url=https://planner.example.com/filter title=EasyPlanner | Example University "
               "text: - | | | Mon | Tue | Wed | Thu | Fri | Sat | Sun | | | | 08:30 | | | | | | | | 08:30")
# names a site in passing and quotes an address that is also a link on the page: neither says what a page showed
_SAVED_ONLY = ("**What matters today:**\n1. ELC2020 Reflective Essay is due 2026-12-31.\n\n**Link note:** two links were not opened, such as "
               "https://www.example.org/class-timetable-for-semester-two-of-2026-27. Please open that notice through an approved site "
               "(Canvas/eStudent/Outlook) and I will check it then.")


def _run_look_around(tmp_path: Path, monkeypatch, page: str, answers: list[str]):
    """Replays the evening run: a finish before any open, the open, then one finish for each answer."""
    from secretary.agent_loop.tools import ToolResult

    prompt = "Morning—look around and tell me what actually matters today. Don’t change anything."

    def finish(answer: str, step: int) -> PlannerCall:
        return PlannerCall(tool="finish", args={"answer": answer, "sources": ["item:#1"],
                                                "evidence": [{"step": step, "requirement": "Checked saved deadlines"}]}, reason="Finish")

    decisions = [
        PlannerCall(tool="search", args={"query": "upcoming", "scope": "deadlines"}, reason="Check saved items"),
        finish(_SAVED_ONLY, 1),
        PlannerCall(tool="open", args={"site": "Portal", "url": "https://portal.example.com/"}, reason="Open a site"),
        *(finish(a, 1) for a in answers),
    ]
    ctx, base = _loop_ctx(tmp_path / "pages", prompt, decisions)
    told: list[str] = []

    def planner(msgs, step):
        told[:] = [str(m.get("content") or "") for m in msgs if m.get("role") == "user"]
        return base(msgs, step)

    conn = connect(ctx.db_path)
    try:
        _insert_source_and_item(conn, source_name="canvas:elc", title="ELC2020 Reflective Essay",
                                due_at="2026-12-30T16:00:00+00:00", time_known=0)
        repo.add_site(conn, site_mod.new_site(name="Portal", kind="generic", start_url="https://portal.example.com/",
                                              allowed_hosts=["portal.example.com"]), now=datetime(2026, 12, 23, 23, 0, tzinfo=HK))
    finally:
        conn.close()
    monkeypatch.setattr("secretary.agent_loop.tools.run_open", lambda _a, _c: ToolResult(
        text=page, sources=["site:Portal"], data={"snapshot_hash": "s1", "url": "https://portal.example.com/"}))
    return run_agent_loop(prompt, ctx, planner=planner, computer_use=True), told


@pytest.mark.parametrize(("page", "name", "said"), [
    (_LOGIN_PAGE, "eStudent", "eStudent only showed its sign-in page, so I could not look inside."),
    (_EMPTY_PAGE, "EasyPlanner", "EasyPlanner is empty: no entries this week."),
])
def test_24dec_eve_open_page_must_be_reported(tmp_path: Path, monkeypatch, page: str, name: str, said: str):
    """The earlier "open a site first" rejection does not use up this one, and the reply that says it is accepted."""
    res, told = _run_look_around(tmp_path, monkeypatch, page, [_SAVED_ONLY, f"ELC2020 Reflective Essay is due 2026-12-31. {said}"])
    assert res.status == "done" and res.state is not None and res.state.finish_retries == 2
    assert said in res.answer
    assert any("does not say what the pages you opened showed" in m and name in m for m in told)
    assert sum("Opened pages reported" in e.observation for e in res.ledger.entries) == 1


def _look_ledger(*entries: tuple[str, str, str]) -> TaskLedger:
    ledger = TaskLedger()
    for n, (tool, status, obs) in enumerate(entries, 1):
        ledger.append(LedgerEntry(step=n, tool=tool, args_summary={}, tier="T0", status=status, observation=obs))
    return ledger


def _pages_missing(answer: str, ledger: TaskLedger, *, request: str = "look around", can_retry: bool = True) -> bool:
    done = assess_completion(request, FinishArgs(answer=answer, evidence=[]), ledger, can_retry=can_retry)
    return any(c.requirement == "Opened pages reported" for c in done.checks)


def test_24dec_eve_page_report_check_fires_only_when_it_helps():
    opened = _look_ledger(("search", "ok", "- #1 Essay"), ("open", "ok", _LOGIN_PAGE))
    assert _pages_missing(_SAVED_ONLY, opened)
    assert not _pages_missing(_SAVED_ONLY, opened, request="show my deadlines")
    assert not _pages_missing(_SAVED_ONLY, opened, can_retry=False)  # nothing can be sent back any more
    # its own words count, but a sign-in page has to be called one
    assert _pages_missing("The page says: if you are a new student, visit the identity portal.", opened)
    assert not _pages_missing("If you are a new student, visit the identity portal. It asks me to log in first.", opened)
    planner = _look_ledger(("open", "ok", _EMPTY_PAGE))
    assert _pages_missing("I opened the EasyPlanner filter view to organise these tasks; no changes were made.", planner)
    assert not _pages_missing("EasyPlanner has no entries this week.", planner)
    later = _look_ledger(("open", "ok", _LOGIN_PAGE), ("look", "ok", "hash=d url=https://portal.example.com/ title=Home text: Timetable: no classes"))
    assert not _pages_missing("Home shows no classes today.", later)  # signed in since then
    assert not _pages_missing(_SAVED_ONLY, _look_ledger(("open", "error", "Agent Chrome couldn't load the site.")))
    asked = _look_ledger(("open", "ok", _LOGIN_PAGE), ("finish", "not_checked", "Finish not accepted. Missing: Opened pages reported."))
    assert not _pages_missing(_SAVED_ONLY, asked)  # once only


def test_24dec_eve_words_already_saved_do_not_count_as_a_page_report():
    line = "Reflective Essay for English is due on the last day of December"
    ledger = _look_ledger(("search", "ok", f"- #1 {line}"), ("open", "ok", f"hash=c url=https://x.example/ title=Notices text: {line}"))
    assert _pages_missing(f"{line}.", ledger)


@pytest.mark.parametrize(("page", "line"), [
    (_LOGIN_PAGE, "eStudent only showed a sign-in page, so I could not look inside."),
    (_EMPTY_PAGE, "EasyPlanner opened, but nothing in this answer comes from it."),
])
def test_24dec_eve_code_says_it_when_the_model_does_not(tmp_path: Path, monkeypatch, page: str, line: str):
    """A small model may ignore the correction; the owner is still told, once, without another round."""
    res, _told = _run_look_around(tmp_path, monkeypatch, page, [_SAVED_ONLY, _SAVED_ONLY])
    assert res.answer.count("Pages I opened:") == 1 and line in res.answer
    assert sum("Opened pages reported" in e.observation for e in res.ledger.entries) == 1


# ---------------------------------------------------------------------------
# 24 Dec night retest fixes: which items agree (turn 4), and no late extra rounds (turn 3)
# ---------------------------------------------------------------------------

_REPEATED = ('- #44 (deadline) [ELC2020] LCR English Elective Registration Deadline — 2026-12-31 (no time given) | from: Email from "Notice" '
             '- #45 (deadline) [ELC2020] Complete LCR English Subject Registration — 2027-01-04 (no time given) | from: Email from "Notice" '
             '- #68 (deadline) GUR Information Session Registration for Sem 2 2026/27 — 2026-12-29 (no time given) | from: Email '
             '- #69 (event) GUR Information Session for 4-year Undergraduate Students — 2026-12-29 14:30 | from: Email')
_ASK_AGREE = "If it appears more than once, check whether they agree."
_BARE_VERDICT = "Checked every notice that appeared more than once and compared the dates. **Verdict: two repeats agree; two repeats disagree.**"


def test_24dec_night_repeats_are_compared_by_code_and_named():
    from secretary.agent_loop.repeats import compare_repeats

    text = compare_repeats(_look_ledger(("search", "ok", _REPEATED), ("search", "ok", _REPEATED)))
    differ, agree = text.splitlines()[1:]
    assert differ.startswith("- **Dates differ:** #44 ") and "2026-12-31" in differ and "#45 " in differ and "2027-01-04" in differ
    assert agree.startswith("- **Dates agree:** #68 ") and "#69 " in agree and "from:" not in text
    assert compare_repeats(_look_ledger(("search", "ok", "No matches found for 'x' in all."))) == ""


@pytest.mark.parametrize(("first", "second"), [
    ("[COMP1011] Quiz 1 graph theory", "[COMP1011] Quiz 2 graph theory"),
    ("[COMP1011] Lab report graph theory", "[ELC1000] Lab report graph theory"),
    ("Fitness Training Course December 2026", "Fitness Training Course January 2027"),
    ("Library Closure Notice", "Sports Skill Training Registration"),
])
def test_24dec_night_different_tasks_are_not_called_repeats(first: str, second: str):
    from secretary.agent_loop.repeats import compare_repeats

    text = compare_repeats(_look_ledger(("search", "ok", f"- #1 (deadline) {first} — 2026-12-30 - #2 (deadline) {second} — 2026-12-31")))
    assert "nothing to compare" in text


def _run_with_clock(tmp_path: Path, request: str, monkeypatch, answers: list[str], *, step_s: float, observation: str = _REPEATED):
    """A search, then one finish for each answer. No item of evidence is ever accepted, and every planner turn takes `step_s`."""
    from secretary.agent_loop.tools import ToolResult

    ctx, base = _loop_ctx(tmp_path / "clock", request, [
        PlannerCall(tool="search", args={"query": "registration", "scope": "deadlines"}, reason="Look"),
        *(PlannerCall(tool="finish", args={"answer": a, "evidence": [{"step": 1, "requirement": "Checked"}]}, reason="Done") for a in answers)])
    ctx.assessor_fn = lambda _req, _entry: (False, "not shown")
    monkeypatch.setattr("secretary.agent_loop.tools.run_search", lambda _a, _c: ToolResult(text=observation, sources=["item:#44"]))
    now = [0.0]

    def planner(msgs, step):
        now[0] += step_s
        return base(msgs, step)

    return run_agent_loop(request, ctx, planner=planner, computer_use=True, answer_on_stop=True, max_seconds=200.0, clock=lambda: now[0])


def test_24dec_night_a_verdict_without_names_is_replaced_by_the_comparison(tmp_path: Path, monkeypatch):
    res = _run_with_clock(tmp_path, _ASK_AGREE, monkeypatch, [_BARE_VERDICT] * 3, step_s=5)
    assert res.status == "not_checked" and "two repeats agree" not in res.answer
    assert "**Dates differ:** #44" in res.answer and "**Dates agree:** #68" in res.answer
    assert "says:" not in res.answer and "from: Email" not in res.answer  # no pasted search lines


@pytest.mark.parametrize(("step_s", "retries"), [(10, 2), (55, 0)])
def test_24dec_night_a_late_finish_is_given_instead_of_running_into_the_limit(tmp_path: Path, monkeypatch, step_s: float, retries: int):
    named = "#44 is due 2026-12-31 because the ELC notice says so."
    res = _run_with_clock(tmp_path, "For anything you find, show me why.", monkeypatch, [named] * 3, step_s=step_s)
    assert res.status == "not_checked" and res.state.finish_retries == retries
    assert named in res.answer and "I could not confirm all of this" in res.answer and "time limit" not in res.answer


def test_24dec_night_what_code_found_wrong_still_goes_back_late(tmp_path: Path, monkeypatch):
    good = "#44 is due 2026-12-31."
    res = _run_with_clock(tmp_path, "What is due?", monkeypatch, ["I added it to your calendar.", good], step_s=50)
    assert res.state.finish_retries == 1 and good in res.answer and "calendar" not in res.answer


def test_24dec_night_a_pointing_helper_that_is_off_gives_plain_words():
    from types import SimpleNamespace
    from urllib.error import URLError

    from secretary.agent_loop.tools import ToolExecutionError, _call_point_helper

    def off(*_a):
        raise URLError("refused")

    with pytest.raises(ToolExecutionError, match="not available right now"):
        _call_point_helper(SimpleNamespace(point_fn=off, settings=SimpleNamespace(vision_base_url="http://127.0.0.1:1")), "x", b"", "")


# ---------------------------------------------------------------------------
# 24 Dec late retest fixes: "today (29 December)", and repeats the task never searched for
# ---------------------------------------------------------------------------

_DAY = datetime(2026, 12, 24, 22, 47, tzinfo=HK)


@pytest.mark.parametrize(("said", "wrong"), [
    ("Registration has a deadline today (29 December), and there is a session today at 14:30.", ["2026-12-29"]),
    ("**Today, Tuesday 29 December 2026** is the deadline.", ["2026-12-29"]),
    ("Due 2026-12-29 (today).", ["2026-12-29"]),
    ("\u4eca\u65e5\uff0812\u670829\u65e5\uff09\u622a\u6b62", ["2026-12-29"]),
    ("Today (24 December) nothing is due.", []),
    ("From what I looked at today, the next deadline is 29 December.", []),
    ("Register by 29 December, today I found no other deadline.", []),
])
def test_24dec_late_another_day_is_not_called_today(said: str, wrong: list[str]):
    from secretary.agent_loop.facts import right_today, wrong_today

    assert [d.isoformat() for d in wrong_today(said, _DAY.date())] == wrong
    assert bool(right_today(said, _DAY.date())) is bool(wrong)


def test_24dec_late_dates_and_numbers_no_step_showed():
    from secretary.agent_loop.facts import never_seen

    seen = "- #44 (deadline) Registration \u2014 2026-12-31 says: from 31 December 2026 to 4 January 2027. Trip 2\u20133 January, quiz Dec 5"
    ok = "#44: 31 Dec to 4 January 2027. Trip on 2 and 3 January. Quiz 2026-12-05. Step 3 may take 10 minutes; #1 priority."
    assert never_seen(ok, seen) == []
    assert never_seen("Essay #91 is due 28 January.", seen) == ["28 Jan", "#91"]
    assert never_seen("Nothing is due today, 24 December.", seen, _DAY.date()) == []


def _run_late(tmp_path: Path, monkeypatch, request: str, answers: list[str], items=(), observation: str = "- #68 (deadline) GUR registration \u2014 2026-12-29"):
    from secretary.agent_loop.tools import ToolResult

    ctx, base = _loop_ctx(tmp_path / "late", request, [
        PlannerCall(tool="search", args={"query": "GUR", "scope": "deadlines"}, reason="Look"),
        *(PlannerCall(tool="finish", args={"answer": a, "evidence": [{"step": 1, "requirement": "Checked"}]}, reason="Done") for a in answers)], now=_DAY)
    conn = connect(ctx.db_path)
    try:
        for source, title, due in items:
            _insert_source_and_item(conn, source_name=source, title=title, due_at=due, time_known=0)
    finally:
        conn.close()
    monkeypatch.setattr("secretary.agent_loop.tools.run_search", lambda _a, _c: ToolResult(text=observation, sources=["item:#68"]))
    return run_agent_loop(request, ctx, planner=base, computer_use=True, answer_on_stop=True)


def test_24dec_late_a_wrong_today_goes_back_and_is_put_right_by_code(tmp_path: Path, monkeypatch):
    bad, good = "GUR registration closes today (29 December).", "GUR registration closes on 29 December."
    res = _run_late(tmp_path, monkeypatch, "What matters?", [bad, good])
    assert res.status == "done" and res.state.finish_retries == 1 and res.answer == good
    res = _run_late(tmp_path / "again", monkeypatch, "What matters?", [bad] * 3)
    assert res.status == "not_checked" and "Correction: today is 24 December. 29 December is in 5 days." in res.answer


def test_24dec_late_every_repeat_is_compared_whatever_was_searched(tmp_path: Path, monkeypatch):
    items = [("a", "Shenzhen Horizons Trip Day", "2027-01-01T16:00:00+00:00"), ("b", "Shenzhen Horizons Trip", "2027-01-02T16:00:00+00:00")]
    res = _run_late(tmp_path, monkeypatch, _ASK_AGREE, ["GUR appears once and they agree overall."], items)
    assert res.answer.startswith("Saved items that appear more than once") and "**Dates differ:**" in res.answer
    assert "2027-01-02" in res.answer and "2027-01-03" in res.answer and "agree overall" not in res.answer
    # a question that is not about repeats keeps its own answer
    res = _run_late(tmp_path / "other", monkeypatch, "Does the mail agree with Canvas about GUR?", ["Both say 29 December."], items)
    assert res.answer == "Both say 29 December."


def test_24dec_late_the_model_is_told_which_day_it_is(tmp_path: Path):
    from secretary.agent_loop.schemas import SearchArgs
    from secretary.agent_loop.tools import run_search

    ctx, _ = _loop_ctx(tmp_path / "day", "What is due?", [], now=_DAY)
    conn = connect(ctx.db_path)
    try:
        _insert_source_and_item(conn, source_name="a", title="Essay", due_at="2026-12-28T16:00:00+00:00", time_known=0)
    finally:
        conn.close()
    assert "(today is Thursday, 24 December 2026)" in run_search(SearchArgs(query="upcoming", scope="deadlines"), ctx).text


# ---------------------------------------------------------------------------
# 25 Dec retest fixes: reasons promised and not given (turn 3), and what counts as a repeat (turn 4)
# ---------------------------------------------------------------------------

_WHY = "For anything you find, show me why."
_NO_REASONS = "Found and explained \u2014 nothing changed. Here is why each item matters, grounded in the notices and pages read."


@pytest.mark.parametrize("reply", [
    _NO_REASONS, "Here are the reasons for each item.", "I explained every item I found. Nothing was changed."])
def test_25dec_promised_reasons_must_be_there(reply: str):
    from secretary.agent_loop.assessor import has_missing_summary_below

    assert has_missing_summary_below(reply, _WHY)


@pytest.mark.parametrize("reply", [
    "Here is why each item matters:\n- #44 LCR registration, 31 December: the notice says so.",
    "Here is why it matters. The office removes your record because you did not register.",
    "Here is what I found \u2014 the library is closed on Friday.",
    "I found nothing to explain, so there are no reasons to give.",
    "The library closes early on Friday."])
def test_25dec_replies_with_content_are_kept(reply: str):
    from secretary.agent_loop.assessor import has_missing_summary_below

    assert not has_missing_summary_below(reply, _WHY)


def test_25dec_promised_reasons_go_back_and_code_adds_what_was_found(tmp_path: Path, monkeypatch):
    seen = '- #44 (deadline) LCR registration \u2014 2026-12-31 | from: Email | says: "Register by 31 December or lose your place"'
    good = "#44 LCR registration, 31 December: you lose your place otherwise."
    res = _run_late(tmp_path, monkeypatch, _WHY, [_NO_REASONS, good], observation=seen)
    assert res.status == "done" and res.state.finish_retries == 1 and res.answer == good
    res = _run_late(tmp_path / "again", monkeypatch, _WHY, [_NO_REASONS] * 3, observation=seen)
    assert res.status == "not_checked" and "lose your place" in res.answer


_PERIOD = "Online registration for Semester Two is from 31 December 2026 to 4 January 2027 on eStudent"
_ELC = [(44, "[ELC2020] LCR English Elective Registration Deadline", "2026-12-31", _PERIOD),
        (45, "[ELC2020] Complete LCR English Subject Registration", "2027-01-04", "Please complete your registration during this period."),
        (48, "[ELC2020] Registration Period for Semester Two", "2027-01-04", _PERIOD),
        (49, "LCR Elective Subject Registration Period", "2027-01-04",
         "The \u201cSubject Registration Period\u201d will commence on 31 December 2026 and end on 4 January 2027."),
        (51, "Select One English and One Chinese LCR Elective Subject", "2027-01-04", "Please take one English and one Chinese LCR elective.")]


def _compared(rows) -> str:
    from secretary.agent_loop.repeats import compare_repeats

    return compare_repeats(_look_ledger(("search", "ok", " ".join(
        f'- #{n} (deadline) {title} \u2014 {day} (no time given) | from: Email | says: "{quote}"' for n, title, day, quote in rows))))


def test_25dec_one_registration_is_a_repeat_and_choosing_subjects_is_not():
    text = _compared(_ELC)
    assert "#51" not in text and text.count("**Dates differ:**") == 1 and "says:" not in text
    assert "#45, #48 and #49 agree on 2027-01-04." in text
    assert "2026-12-31 is its first day and 2027-01-04 its last" in text


def test_25dec_the_same_course_or_period_alone_is_no_repeat():
    assert "nothing to compare" in _compared([_ELC[0], _ELC[4]])
    assert "nothing to compare" in _compared([
        (1, "Fitness Course Registration", "2026-12-31", _PERIOD), (2, "Yoga Class Registration", "2027-01-04", _PERIOD)])
    assert "nothing to compare" in _compared([
        (1, "[COMP1011] Quiz 1", "2026-12-31", _PERIOD), (2, "[COMP1011] Quiz 2", "2027-01-04", _PERIOD)])


def test_25dec_the_period_in_a_notice():
    from secretary.agent_loop.facts import period

    assert period(_PERIOD) == ((31, 12), (4, 1)) == period(_ELC[3][3])
    assert period("Trip on 23 \u2013 24 January 2027") == ((23, 1), (24, 1))
    assert period("Quiz on 5 December, report on 9 December") is None and period("Due 5 December") is None


# ---------------------------------------------------------------------------
# 25 Dec after-commit retest fixes: saved-data shortcut, repeat dates, second look, duplicate search, wrap-up nudge
# ---------------------------------------------------------------------------

def test_25dec_after_commit_with_comparison_requires_date_on_each_agreeing_item():
    from secretary.agent_loop.repeats import with_comparison

    rows = (
        '- #44 (deadline) [ELC2020] LCR Registration Deadline \u2014 2027-01-04 (no time given) | from: Email | says: "from 31 December 2026 to 4 January 2027"\n'
        '- #45 (deadline) [ELC2020] Complete LCR Registration \u2014 2027-01-04 (no time given) | from: Email | says: "Complete during this period."\n'
        '- #48 (deadline) [ELC2020] Registration Period \u2014 2027-01-04 (no time given) | from: Email | says: "from 31 December 2026 to 4 January 2027"\n'
        '- #49 (deadline) LCR Elective Registration Period \u2014 2027-01-04 (no time given) | from: Email | says: "commence on 31 December 2026 and end on 4 January 2027"'
    )
    ledger = _look_ledger(("search", "ok", rows))
    undated = (
        "All repeated notices agree: #44 and #48 state 4 January 2027; "
        "#45 requires registration during that period, and #49 confirms the same period."
    )
    out_undated = with_comparison(undated, ledger)
    assert out_undated.startswith("Saved items that appear more than once, compared by date:")
    assert "#45" in out_undated and "#49" in out_undated and undated in out_undated

    dated = "#44, #45, #48, and #49 all agree on 2027-01-04."
    assert with_comparison(dated, ledger) == dated


def test_25dec_after_commit_run_search_includes_repeat_comparison(tmp_path: Path):
    now = datetime(2026, 12, 25, 10, 0, tzinfo=HK)
    ctx_repeat, _ = _loop_ctx(tmp_path / "r1", _ASK_AGREE, [], now=now)
    conn = connect(ctx_repeat.db_path)
    try:
        _insert_source_and_item(conn, source_name="a", title="LCR Registration Deadline", due_at="2027-01-03T16:00:00+00:00", time_known=0)
        _insert_source_and_item(conn, source_name="b", title="LCR Registration Deadline Notice", due_at="2027-01-03T16:00:00+00:00", time_known=0)
    finally:
        conn.close()

    res_up = run_search(SearchArgs(query="upcoming", scope="deadlines"), ctx_repeat)
    assert "Saved, due in the next 14 days" in res_up.text
    assert "Saved items that appear more than once, compared by date:" in res_up.text
    assert "**Dates agree:**" in res_up.text

    ctx_dup, _ = _loop_ctx(tmp_path / "r2", "Check my items.", [], now=now)
    conn = connect(ctx_dup.db_path)
    try:
        _insert_source_and_item(conn, source_name="a", title="LCR Registration Deadline", due_at="2027-01-03T16:00:00+00:00", time_known=0)
        _insert_source_and_item(conn, source_name="b", title="LCR Registration Deadline Notice", due_at="2027-01-03T16:00:00+00:00", time_known=0)
    finally:
        conn.close()

    res_dup = run_search(SearchArgs(query="duplicates", scope="all"), ctx_dup)
    assert "Saved, due in the next 14 days" in res_dup.text
    assert "Saved items that appear more than once, compared by date:" in res_dup.text


def test_25dec_after_commit_second_look_allows_list_markers_today_and_prior_context():
    from datetime import date
    from secretary.agent_loop.assessor import AnswerVerdict, EvidenceVerdict
    from secretary.agent_loop.schemas import EvidenceItem

    class _Judge:
        def __init__(self) -> None:
            self.asked = 0
            self.users: list[str] = []

        def complete_planner_turn(self, *, schema, messages, **_k):
            if schema is AnswerVerdict:
                self.asked += 1
                self.users.append(messages[-1]["content"])
                return AnswerVerdict(supported=True, reason="ok"), {}
            return EvidenceVerdict(proved=False, reason="worded oddly"), {}

    ledger = _look_ledger(("search", "ok", "Saved #46 due 2026-12-31."))
    judge = _Judge()
    ans = "1. Today is 25 December 2026.\n(2) Item #46 is due 2026-12-31.\n3. Prior note mentioned item #44."
    out = assess_completion(
        "Show me why.",
        FinishArgs(answer=ans, evidence=[EvidenceItem(requirement="reasons", step=1)]),
        ledger,
        require_evidence=True,
        llm=judge,
        prior_context="Earlier turn mentioned #44 on 2027-01-04.",
        today=date(2026, 12, 25),
    )
    assert out.all_verified and judge.asked == 1
    assert "Earlier session context:" in judge.users[0]

    # Hallucinated unseen date/number must still be rejected before calling the judge.
    bad_judge = _Judge()
    bad = assess_completion(
        "Show me why.",
        FinishArgs(answer="1. Item #46 is due 2026-12-28.", evidence=[EvidenceItem(requirement="reasons", step=1)]),
        ledger,
        require_evidence=True,
        llm=bad_judge,
        today=date(2026, 12, 25),
    )
    assert not bad.all_verified and bad_judge.asked == 0


def test_25dec_after_commit_empty_search_hint_respects_prior_saved_results(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace
    from secretary.agent_loop.tools import ToolResult

    seen_prompts: list[str] = []
    calls = iter([
        PlannerCall(tool="search", args={"query": "upcoming", "scope": "deadlines"}, reason="saved"),
        PlannerCall(tool="search", args={"query": "missing detail", "scope": "notes"}, reason="notes"),
        PlannerCall(tool="finish", args={"answer": "Found #46 due 2026-12-31.", "evidence": [{"step": 1, "requirement": "found"}]}, reason="done"),
    ])

    def _planner(msgs, _step):
        seen_prompts.append(msgs[-1]["content"])
        return next(calls), None

    def _fake_search(args, _ctx):
        if args.scope == "deadlines":
            return ToolResult(text="- #46 (deadline) ELC notice \u2014 2026-12-31", sources=["item:#46"])
        return ToolResult(text="No matches found for 'missing detail' in notes.", sources=[])

    ctx, _ = _loop_ctx(tmp_path / "has_saved", "For anything you find, show me why.", [])
    ctx.browser_steps = SimpleNamespace(last_obs=None)
    monkeypatch.setattr("secretary.agent_loop.tools.run_search", _fake_search)
    res = run_agent_loop("For anything you find, show me why.", ctx, planner=_planner, computer_use=True)
    assert res.status == "done"
    assert "Open the owner's Site now" not in seen_prompts[2]
    assert "use the saved results already found above" in seen_prompts[2]

    # When the first search itself found nothing, still tell the planner to open the Site.
    seen_empty: list[str] = []
    empty_calls = iter([
        PlannerCall(tool="search", args={"query": "missing", "scope": "all"}, reason="search"),
        PlannerCall(tool="finish", args={"answer": "Nothing found.", "evidence": []}, reason="done"),
    ])

    def _empty_planner(msgs, _step):
        seen_empty.append(msgs[-1]["content"])
        return next(empty_calls), None

    ctx2, _ = _loop_ctx(tmp_path / "no_saved", "Check my quiz.", [])
    ctx2.browser_steps = SimpleNamespace(last_obs=None)
    monkeypatch.setattr("secretary.agent_loop.tools.run_search", lambda _a, _c: ToolResult(text="No matches found.", sources=[]))
    run_agent_loop("Check my quiz.", ctx2, planner=_empty_planner, computer_use=True, require_evidence=False)
    assert "Open the owner's Site now and look there." in seen_empty[1]


def test_25dec_after_commit_non_consecutive_duplicate_search_is_caught(tmp_path: Path, monkeypatch):
    from secretary.agent_loop.tools import ToolResult

    calls_ran: list[str] = []

    def _fake_search(args, _ctx):
        calls_ran.append(args.query)
        return ToolResult(text=f"Found for {args.query}", sources=[])

    monkeypatch.setattr("secretary.agent_loop.tools.run_search", _fake_search)
    seq = iter([
        PlannerCall(tool="search", args={"query": "alpha", "scope": "deadlines"}, reason="1"),
        PlannerCall(tool="search", args={"query": "beta", "scope": "deadlines"}, reason="2"),
        PlannerCall(tool="search", args={"query": "alpha", "scope": "deadlines"}, reason="dup"),
        PlannerCall(tool="remember", args={"kind": "note", "key": "k", "value": "prefer concise"}, reason="write"),
        PlannerCall(tool="search", args={"query": "alpha", "scope": "deadlines"}, reason="after_write"),
        PlannerCall(tool="finish", args={"answer": "Done.", "evidence": []}, reason="done"),
    ])
    seen_msgs: list[str] = []

    def _planner(msgs, _step):
        seen_msgs.append(msgs[-1]["content"])
        return next(seq), None

    ctx, _ = _loop_ctx(tmp_path / "dup", "Prefer concise notes.", [])
    res = run_agent_loop("Prefer concise notes.", ctx, planner=_planner)
    assert res.status == "done"
    assert calls_ran == ["alpha", "beta", "alpha"]
    assert any("already ran that exact search in step 1" in m for m in seen_msgs)


def test_25dec_after_commit_saved_data_shortcut_hint_targeting():
    from secretary.agent_loop.runner import _saved_data_hint

    why_hint = _saved_data_hint("For anything you find, show me why.", "Already saved on this PC and due soon:")
    assert "Saved-data shortcut" in why_hint and "upcoming" in why_hint

    rep_hint = _saved_data_hint("If it appears more than once, check whether they agree.", "")
    assert "Saved-data shortcut" in rep_hint and "compares repeated notices" in rep_hint

    assert _saved_data_hint("Morning—look around and tell me what actually matters today.", "Already saved on this PC") == ""
    assert _saved_data_hint("Go a bit further into the usual places.", "Recent conversation:") == ""
    assert _saved_data_hint("Check Canvas and tell me why it changed.", "Already saved on this PC") == ""


def test_25dec_after_commit_soft_wrap_up_nudge_fires_once(tmp_path: Path, monkeypatch):
    from secretary.agent_loop.tools import ToolResult

    monkeypatch.setattr("secretary.agent_loop.tools.run_search", lambda a, _c: ToolResult(text=f"Found {a.query}", sources=["item:#46"]))
    seen_msgs: list[str] = []
    now = [0.0]
    seq = iter([
        PlannerCall(tool="search", args={"query": "first", "scope": "deadlines"}, reason="1"),
        PlannerCall(tool="search", args={"query": "second", "scope": "deadlines"}, reason="2"),
        PlannerCall(tool="finish", args={"answer": "Found first and second.", "evidence": [{"step": 1, "requirement": "found"}]}, reason="done"),
    ])

    def _planner(msgs, _step):
        seen_msgs.append(msgs[-1]["content"])
        now[0] += 70.0
        return next(seq), None

    ctx, _ = _loop_ctx(tmp_path / "wrap", "Check upcoming.", [])
    res = run_agent_loop("Check upcoming.", ctx, planner=_planner, answer_on_stop=True, max_seconds=200.0, clock=lambda: now[0])
    assert res.status == "done"
    nudges = [m for m in seen_msgs if "Time is nearly up for this task." in m]
    assert len(nudges) == 1
