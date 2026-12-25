"""Silent daily follow-up check for connected friends (code only, no model).

At most once a day per friend: returns one short message if there is an unanswered question
older than 24h, a confirmed meeting tomorrow, or a shared task due within 2 days.
Otherwise returns None (silent).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from secretary.friends import store as fstore


def daily_check_message(conn: sqlite3.Connection, friend_id: int, *, now: datetime) -> str | None:
    friend = fstore.get_friend(conn, friend_id)
    if friend is None or friend["status"] != "active":
        return None
    name = str(friend["name"])

    # 1. Unanswered incoming question older than 24h
    cutoff = (now - timedelta(hours=24)).isoformat()
    unanswered = conn.execute(
        "SELECT id FROM friend_message WHERE friend_id = ? AND direction = 'in' AND flagged = 0 "
        "AND created_at <= ? AND NOT EXISTS ("
        "  SELECT 1 FROM friend_message o WHERE o.friend_id = friend_message.friend_id "
        "  AND o.direction = 'out' AND o.created_at > friend_message.created_at"
        ") ORDER BY created_at ASC LIMIT 1",
        (int(friend_id), cutoff),
    ).fetchone()
    if unanswered:
        return f"Follow-up: you have a question from {name} waiting for more than 24 hours."

    # 2. Confirmed meeting tomorrow or shared task due within 2 days
    tomorrow = (now + timedelta(days=1)).date().isoformat()
    in_two_days = (now + timedelta(days=2)).date().isoformat()
    for p in fstore.list_plans(conn, friend_id):
        when = str(p.get("when_at") or "")[:10]
        if p.get("status") == "confirmed" and when == tomorrow:
            return f"Reminder: confirmed plan '{p['title']}' with {name} is tomorrow ({tomorrow})."
        if p.get("status") in ("proposed", "confirmed") and when and now.date().isoformat() <= when <= in_two_days:
            return f"Reminder: shared plan '{p['title']}' with {name} is coming up on {when}."
    return None
