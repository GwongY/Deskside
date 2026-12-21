"""Comprehensive offline unit tests for all Phase 1-4 Qwen3.8-9B proactive modules."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from secretary.bot import commands
from secretary.collectors.session_guard import is_login_redirect, should_notify_session_expired
from secretary.domain import ItemRow
from secretary.pipeline.actions_t2 import build_ics_bytes, execute_approved_action, propose_ics_action
from secretary.pipeline.briefing import (
    ExecutiveBrief,
    detect_deadline_change,
    deterministic_summary,
    format_delta_digest,
    generate_executive_summary,
    partition_digest_items,
)
from secretary.pipeline.extract import ExtractResult, ExtractedItem, chunk_text, extract_from_text
from secretary.pipeline.opportunities import score_opportunity_fit, sync_opportunity_for_item
from secretary.pipeline.triage import TriageDecision, should_auto_mute_sender, triage_mail
from secretary.prefs import Interests, first_match, interest_verdict
from secretary.store import proactive_repo
from secretary.store.schema import MIGRATIONS, SCHEMA

HKT = ZoneInfo("Asia/Hong_Kong")


class _StubLLM:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def complete_json(self, *, system, user, schema, step, private=True):
        self.calls.append({"system": system, "user": user, "step": step, "private": private})
        resp = self._responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


def _mem_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    proactive_repo.apply_migrations(conn)
    return conn


def test_prefs_word_boundary_and_cjk():
    assert first_match("He said the form is ready", ("ai",)) is None
    assert first_match("Join the AI/ML workshop on Friday", ("ai",)) == "ai"
    assert first_match("Learn C++ basics", ("c++",)) == "c++"
    assert first_match("2026年度獎學金申請通知", ("獎學金",)) == "獎學金"
    assert interest_verdict("AI sports night", Interests(keep=("ai",), skip=("sports",))) == ("keep", "ai")


def test_schema_and_idempotent_migrations():
    conn = _mem_conn()
    proactive_repo.apply_migrations(conn)  # second run must be a no-op
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"raw_item", "item", "sender_feedback", "triage_example", "action", "run_log"}.issubset(tables)
    assert len(MIGRATIONS) == 4


def test_triage_mail_and_sender_auto_mute():
    conn = _mem_conn()
    now = datetime(2026, 11, 20, 15, 0, tzinfo=HKT)
    for i in range(3):
        d, k, muted = proactive_repo.record_sender_feedback(conn, "promo@polyu.edu.hk", kept=False, now=now)
        assert d == i + 1 and k == 0
    assert muted is True
    assert should_auto_mute_sender(3, 0) is True
    assert should_auto_mute_sender(3, 1) is False

    llm = _StubLLM([TriageDecision(bucket="promo_or_fyi", reason="General campus sports broadcast")])
    res = triage_mail(
        llm,
        sender="campus@polyu.edu.hk",
        title="Annual Sports Talk",
        body_text="Free snacks!",
        profile={"major": "Radiography", "year": "1"},
        examples=[{"sender": "club@polyu.edu.hk", "title": "Sports Day", "label": "promo_or_fyi", "reason": "Not relevant"}],
    )
    assert res.bucket == "promo_or_fyi"
    assert llm.calls[0]["private"] is True
    assert "major=Radiography" in llm.calls[0]["system"]


def test_chunk_text_and_cross_chunk_extract_dedupe():
    long_body = ("Line filler about campus updates.\n" * 60) + "RS1010 Lab 3 due 2026-11-25 23:59."
    chunks = chunk_text(long_body, max_chars=800, overlap_chars=200)
    assert len(chunks) >= 2
    assert "RS1010 Lab 3 due 2026-11-25 23:59." in chunks[-1]

    now = datetime(2026, 11, 20, 15, 0, tzinfo=HKT)
    item = ExtractedItem(
        type="deadline",
        title="RS1010 Lab 3",
        course="RS1010",
        due_at="2026-11-25T23:59",
        weight=None,
        evidence_quote="RS1010 Lab 3 due 2026-11-25 23:59",
        suspicious=False,
    )
    llm = _StubLLM([ExtractResult(items=[item]) for _ in chunks])
    kept, dropped = extract_from_text(
        llm, text=long_body, source="outlook:prof", received=now, now=now, tz=HKT, max_chunk_chars=800
    )
    assert len(kept) == 1 and kept[0].time_known is True and dropped == len(chunks) - 1


def test_deadline_move_delta_briefing_and_format():
    now = datetime(2026, 11, 20, 8, 0, tzinfo=HKT)
    old_due = datetime(2026, 11, 24, 23, 59, tzinfo=HKT)
    new_due = datetime(2026, 11, 27, 23, 59, tzinfo=HKT)

    move = detect_deadline_change(
        title="RS1010 Lab 3 Report",
        course="RS1010",
        due_at=new_due,
        existing_active=[
            {"id": 7, "type": "deadline", "status": "active", "course": "RS1010",
             "title": "Lab 3 Report", "due_at": old_due.isoformat()}
        ],
    )
    assert move is not None and move.old_item_id == 7

    last_digest = datetime(2026, 11, 19, 7, 30, tzinfo=HKT)
    sections = partition_digest_items(
        [
            {"id": 1, "type": "deadline", "status": "active", "title": "Quiz 2", "course": "RS1010",
             "due_at": datetime(2026, 11, 21, 18, 0, tzinfo=HKT).isoformat(), "time_known": 1,
             "created_at": datetime(2026, 11, 18, 9, 0, tzinfo=HKT).isoformat(), "suspicious": 0},
            {"id": 2, "type": "announcement", "status": "active", "title": "Room changed to Y302",
             "course": "HSS2011", "due_at": None, "time_known": 0,
             "created_at": datetime(2026, 11, 19, 14, 0, tzinfo=HKT).isoformat(), "suspicious": 0},
            {"id": 3, "type": "opportunity", "status": "active", "title": "Cyberport AI Challenge",
             "course": None, "due_at": None, "time_known": 0,
             "created_at": datetime(2026, 11, 19, 12, 0, tzinfo=HKT).isoformat(), "suspicious": 0},
        ],
        now=now,
        tz=HKT,
        last_digest_at=last_digest,
    )
    assert len(sections.attention) == 1 and len(sections.new_since_last) == 1 and len(sections.opportunities) == 1

    llm = _StubLLM([ExecutiveBrief(summary="RS1010 Quiz 2 is due tomorrow at 18:00. One room change and one AI challenge arrived.")])
    summary = generate_executive_summary(llm, sections, filtered_count=6, now=now, tz=HKT)
    msg = format_delta_digest(sections, summary, tz=HKT, filtered_count=6)
    assert "**Morning Brief**" in msg and "Needs Attention" in msg and len(msg) <= 1950

    fallback = generate_executive_summary(_StubLLM([RuntimeError("offline")]), sections, filtered_count=6, now=now, tz=HKT)
    assert fallback == deterministic_summary(sections, filtered_count=6)


def test_opportunity_sync_and_interested_portfolio():
    conn = _mem_conn()
    now = datetime(2026, 11, 20, 15, 0, tzinfo=HKT)
    conn.execute("INSERT INTO source (kind, name) VALUES ('outlook', 'outlook:cyberport@hk.org')")
    conn.execute(
        "INSERT INTO raw_item (source_id, external_id, fetched_at, title, body_text, hash, label) VALUES (1, 'm1', ?, 'AI Challenge', 'Apply at https://cyberport.hk/ai', 'h1', 'simulated')",
        (now.isoformat(),),
    )
    conn.execute(
        "INSERT INTO item (raw_item_id, type, title, evidence_quote, created_at) VALUES (1, 'opportunity', 'Cyberport AI Agents Challenge', 'Cyberport AI Agents Challenge', ?)",
        (now.isoformat(),),
    )
    conn.commit()

    item = ItemRow(type="opportunity", title="Cyberport AI Agents Challenge", evidence_quote="Cyberport AI Agents Challenge")
    opp_id = sync_opportunity_for_item(
        conn, item_id=1, item=item, raw_title="AI Challenge", raw_body="Apply at https://cyberport.hk/ai",
        raw_url=None, organiser="cyberport@hk.org",
        profile={"major": "Radiography", "interests": "AI"},
        interests=Interests(keep=("ai", "cyberport")),
        commit=True,
    )
    row = conn.execute("SELECT official_url, fit_score, status FROM opportunity WHERE id = ?", (opp_id,)).fetchone()
    assert row["official_url"] == "https://cyberport.hk/ai"
    assert row["fit_score"] >= 0.65 and row["status"] == "new"

    entry_id = proactive_repo.mark_opportunity_interested(conn, opp_id)
    assert entry_id is not None
    assert conn.execute("SELECT status FROM opportunity WHERE id = ?", (opp_id,)).fetchone()["status"] == "interested"


def test_t2_ics_export_approval_gate_and_no_invented_time():
    conn = _mem_conn()
    now = datetime(2026, 11, 20, 15, 0, tzinfo=HKT)
    item = ItemRow(
        type="deadline", title="RS1010 Essay", course="RS1010",
        due_at=datetime(2026, 11, 28, 0, 0, tzinfo=HKT), time_known=False,
        evidence_quote="RS1010 Essay due 28 Nov",
    )
    act_id = propose_ics_action(conn, item_id=10, item=item, now=now, commit=True)
    assert act_id is not None

    # Unapproved action MUST be refused
    try:
        execute_approved_action(conn, act_id, now=now)
        raise AssertionError("Unapproved T2 action should have raised PermissionError")
    except PermissionError:
        pass

    res = commands.cmd_approve_action(conn, act_id, now=now)
    assert res["ok"] is True and res["kind"] == "export_ics"
    ics_text = res["ics_bytes"].decode("utf-8")
    assert "DTSTART;VALUE=DATE:20261128" in ics_text  # never invents a clock time!
    assert "SUMMARY:[RS1010] RS1010 Essay" in ics_text


def test_session_guard_redirect_and_rate_limit():
    assert is_login_redirect("https://login.microsoftonline.com/common/oauth2") is True
    assert is_login_redirect("https://learn.polyu.edu.hk/ultra/course", "Courses") is False
    conn = _mem_conn()
    now = datetime(2026, 11, 20, 15, 0, tzinfo=HKT)
    assert should_notify_session_expired(conn, "blackboard", now=now) is True
    assert should_notify_session_expired(conn, "blackboard", now=now + timedelta(hours=2)) is False
    assert should_notify_session_expired(conn, "blackboard", now=now + timedelta(hours=13)) is True
