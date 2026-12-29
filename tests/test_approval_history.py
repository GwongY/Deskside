"""The approval history holds the owner's own yes and no, and nothing else (safety/approval_history.py)."""
from __future__ import annotations

from secretary.safety import approval_history
from secretary.safety.approval_token import ApprovalBroker, ApprovalExpiredError, ApprovalReplayError
from secretary.store.db import connect

import pytest


def _broker():
    seen, now = [], [1000.0]
    return ApprovalBroker(clock=lambda: now[0], on_decision=lambda d, p: seen.append((d, p.target))), seen, now


def _yes(b, p):
    return b.verify_and_consume(token_id=p.token_id, signature=p.signature, action_type=p.action_type, target=p.target, arguments=p.arguments)


def test_yes_no_and_too_late_are_told_apart():
    b, seen, now = _broker()
    a, c, e = (b.propose(action_type="x", target=t, arguments={}, diff_summary="d") for t in ("a", "c", "e"))
    now[0] += 10
    _yes(b, a)
    assert b.decline(c.token_id) and not b.decline(c.token_id)
    with pytest.raises(ApprovalReplayError):
        _yes(b, c)  # a declined card is closed for good
    now[0] += 1000
    with pytest.raises(ApprovalExpiredError):
        _yes(b, e)
    b.list_pending()
    assert seen == [("approved", "a"), ("declined", "c"), ("expired", "e")]


def test_an_edited_card_is_not_a_decision():
    b, seen, _ = _broker()
    b.revoke(b.propose(action_type="x", target="a", arguments={}, diff_summary="d").token_id)
    assert seen == []


def test_a_history_that_cannot_be_written_changes_nothing():
    b, _, now = _broker()
    b.on_decision = lambda *_: 1 / 0
    p = b.propose(action_type="x", target="a", arguments={}, diff_summary="d")
    now[0] += 10
    assert _yes(b, p).target == "a"


def test_rows_are_newest_first_and_forms_keep_no_values(tmp_path):
    from datetime import datetime, timezone

    conn = connect(tmp_path / "s.db")
    now = datetime(2026, 12, 29, tzinfo=timezone.utc)
    approval_history.record(conn, "approved", "send_email", "Send to a@example.com\nbody", now=now)
    approval_history.record(conn, "declined", "fill_form", "Phone: 9123 4567", now=now)
    got = approval_history.rows(conn)
    assert [(r["decision"], r["summary"]) for r in got] == [("declined", "Fill in a form"), ("approved", "Send to a@example.com")]
    assert approval_history.rows(conn, before=got[0]["id"])[0]["decision"] == "approved"
