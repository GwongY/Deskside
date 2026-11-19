"""Tests for Action repository, T2 approval workflow, and ICS/email generators."""
from datetime import datetime, timezone
import pytest
from secretary.pipeline.actions import generate_ics_export, generate_draft_email, execute_approved_action
from secretary.safety.tiers import PermissionTierError
from secretary.store import repo
from secretary.store.db import connect


def test_action_lifecycle_and_audit(tmp_path):
    conn = connect(tmp_path / "test_actions.db")
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)

    try:
        # Create pending action
        payload = {"title": "AI Agents Challenge", "deadline": "2027-01-03"}
        act_id = repo.create_action(conn, kind="calendar_export", payload=payload, proposed_at=now)
        assert act_id > 0

        action = repo.get_action(conn, act_id)
        assert action["decision"] == "pending"
        assert action["payload"] == payload

        # Decide: approve
        decided_now = datetime(2026, 11, 20, 12, 5, tzinfo=timezone.utc)
        ok = repo.decide_action(conn, act_id, decision="approved", decided_at=decided_now, result="ics_generated")
        assert ok is True

        updated = repo.get_action(conn, act_id)
        assert updated["decision"] == "approved"
        assert updated["result"] == "ics_generated"

        # Check audit log
        audit_rows = conn.execute("SELECT * FROM audit WHERE event = 'action_decision'").fetchall()
        assert len(audit_rows) == 1
    finally:
        conn.close()


def test_t2_ics_generation():
    dt = datetime(2027, 1, 3, 23, 59, tzinfo=timezone.utc)
    ics_text = generate_ics_export(
        title="HK AI Agents Challenge Submission",
        start_dt=dt,
        description="Submit PPT and video before deadline",
        url="https://cyberport.hk/aiagents",
    )
    assert "BEGIN:VCALENDAR" in ics_text
    assert "BEGIN:VEVENT" in ics_text
    assert "SUMMARY:HK AI Agents Challenge Submission" in ics_text
    assert "END:VCALENDAR" in ics_text


def test_t2_draft_email_generation():
    draft = generate_draft_email(
        recipient="aiagent_contest@cyberport.hk",
        subject="AI Agent Challenge Proposal Submission - Bosco Leung",
        body_bullet_points=[
            "Please find attached our PPT proposal and demo video link.",
            "Candidate: Bosco Leung (Student Stream, PolyU).",
        ],
        sender_name="Bosco Leung",
    )
    assert draft["recipient"] == "aiagent_contest@cyberport.hk"
    assert "Proposal Submission" in draft["subject"]
    assert "Bosco Leung" in draft["body"]
    assert "attached our PPT proposal" in draft["body"]


def test_t2_action_execution_requires_approval():
    action = {"kind": "calendar_export", "payload": {}}

    # Unapproved -> raises PermissionTierError
    with pytest.raises(PermissionTierError):
        execute_approved_action(action, approved=False)

    # Approved -> succeeds
    res = execute_approved_action(action, approved=True)
    assert res["status"] == "ok"
