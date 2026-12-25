"""SQLite storage helpers for friend-to-friend AI chat.

API keys are NEVER stored in SQLite; they live sealed in `secret_store`.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from secretary.friends.models import MAX_CONTEXT_MESSAGES
from secretary.friends.rules import seed_default_rules
from secretary.store.repo import utc_iso

OUTBOX_BACKOFF_MIN = (1, 5, 15, 30)
OUTBOX_MAX_AGE_DAYS = 3


def create_friend(
    conn: sqlite3.Connection,
    *,
    name: str,
    address: str,
    now: datetime,
    status: str = "waiting",
    local_confirmed: bool = False,
    peer_confirmed: bool = False,
    invite_hash: str | None = None,
    invite_expires: str | None = None,
) -> int:
    ts = utc_iso(now)
    cur = conn.execute(
        "INSERT INTO friend(name, address, status, local_confirmed, peer_confirmed, "
        "invite_hash, invite_expires, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (name, address, status, 1 if local_confirmed else 0, 1 if peer_confirmed else 0,
         invite_hash, invite_expires, ts, ts),
    )
    fid = int(cur.lastrowid)
    seed_default_rules(conn, fid, now=now)
    conn.commit()
    return fid


def list_friends(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM friend ORDER BY id ASC").fetchall()]


def get_friend(conn: sqlite3.Connection, friend_id: int) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM friend WHERE id = ?", (int(friend_id),)).fetchone()
    return dict(r) if r else None


def find_friend_by_name(conn: sqlite3.Connection, name: str) -> dict[str, Any] | None:
    q = (name or "").strip().casefold()
    if not q:
        return None
    for f in list_friends(conn):
        if str(f["name"]).strip().casefold() == q:
            return f
    return None


def update_friend_status(
    conn: sqlite3.Connection,
    friend_id: int,
    *,
    status: str,
    now: datetime,
    paused_reason: str | None = None,
) -> None:
    conn.execute(
        "UPDATE friend SET status = ?, paused_reason = ?, updated_at = ? WHERE id = ?",
        (status, paused_reason, utc_iso(now), int(friend_id)),
    )
    conn.commit()


def confirm_friend(conn: sqlite3.Connection, friend_id: int, *, side: str, now: datetime) -> dict[str, Any] | None:
    col = "local_confirmed" if side == "local" else "peer_confirmed"
    conn.execute(f"UPDATE friend SET {col} = 1, updated_at = ? WHERE id = ?", (utc_iso(now), int(friend_id)))
    row = get_friend(conn, friend_id)
    if row and row["local_confirmed"] and row["peer_confirmed"] and row["status"] == "waiting":
        conn.execute("UPDATE friend SET status = 'active', updated_at = ? WHERE id = ?", (utc_iso(now), int(friend_id)))
        row = get_friend(conn, friend_id)
    conn.commit()
    return row


def message_exists(conn: sqlite3.Connection, msg_id: str) -> bool:
    return conn.execute("SELECT 1 FROM friend_message WHERE id = ?", (msg_id,)).fetchone() is not None


def insert_message(
    conn: sqlite3.Connection,
    *,
    msg_id: str,
    friend_id: int,
    direction: str,
    author: str,
    text: str,
    now: datetime,
    kind: str = "chat",
    task: str = "",
    facts: list[str] | None = None,
    flagged: bool = False,
    flag_reason: str | None = None,
    reply_to: str | None = None,
    status: str = "sent",
    next_try_at: str | None = None,
    sent_at: str | None = None,
) -> bool:
    """Insert a message; returns False if `msg_id` already exists (idempotent)."""
    try:
        conn.execute(
            "INSERT INTO friend_message(id, friend_id, direction, author, kind, text, task, facts_json, "
            "flagged, flag_reason, reply_to, status, attempts, next_try_at, created_at, sent_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (
                msg_id, int(friend_id), direction, author, kind, text, task,
                json.dumps(list(facts or []), ensure_ascii=False),
                1 if flagged else 0, flag_reason, reply_to, status, next_try_at, utc_iso(now), sent_at,
            ),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False


def list_messages(conn: sqlite3.Connection, friend_id: int, *, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM friend_message WHERE friend_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (int(friend_id), int(limit)),
    ).fetchall()
    out = [dict(r) for r in reversed(rows)]
    for m in out:
        try:
            m["facts"] = json.loads(m.get("facts_json") or "[]")
        except ValueError:
            m["facts"] = []
    return out


def recent_shared_messages(conn: sqlite3.Connection, friend_id: int, *, limit: int = MAX_CONTEXT_MESSAGES) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM friend_message WHERE friend_id = ? AND direction IN ('in','out') "
        "AND status IN ('received','sent','queued') AND flagged = 0 "
        "ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (int(friend_id), int(limit)),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


def held_drafts(conn: sqlite3.Connection, friend_id: int | None = None) -> list[dict[str, Any]]:
    if friend_id is not None:
        rows = conn.execute(
            "SELECT * FROM friend_message WHERE friend_id = ? AND direction = 'held' AND status = 'held' ORDER BY created_at DESC",
            (int(friend_id),),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM friend_message WHERE direction = 'held' AND status = 'held' ORDER BY created_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def update_message_status(
    conn: sqlite3.Connection,
    msg_id: str,
    *,
    status: str,
    sent_at: str | None = None,
    next_try_at: str | None = None,
    inc_attempt: bool = False,
) -> None:
    if inc_attempt:
        conn.execute(
            "UPDATE friend_message SET status = ?, sent_at = COALESCE(?, sent_at), next_try_at = ?, attempts = attempts + 1 WHERE id = ?",
            (status, sent_at, next_try_at, msg_id),
        )
    else:
        conn.execute(
            "UPDATE friend_message SET status = ?, sent_at = COALESCE(?, sent_at), next_try_at = ? WHERE id = ?",
            (status, sent_at, next_try_at, msg_id),
        )
    conn.commit()


def ai_streak_count(conn: sqlite3.Connection, friend_id: int) -> int:
    """Count consecutive outgoing AI messages since the last human message."""
    rows = conn.execute(
        "SELECT author, direction FROM friend_message WHERE friend_id = ? AND direction IN ('in','out') "
        "ORDER BY created_at DESC, rowid DESC LIMIT 20",
        (int(friend_id),),
    ).fetchall()
    count = 0
    for r in rows:
        if r["author"] == "human":
            break
        if r["author"] == "ai" and r["direction"] == "out":
            count += 1
    return count


def ai_sent_today(conn: sqlite3.Connection, friend_id: int, *, day_start: datetime) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM friend_message WHERE friend_id = ? AND direction = 'out' AND author = 'ai' "
        "AND status IN ('sent','queued') AND created_at >= ?",
        (int(friend_id), utc_iso(day_start)),
    ).fetchone()
    return int(row[0]) if row else 0


def next_retry_time(attempts: int, *, now: datetime) -> str:
    idx = min(max(attempts, 0), len(OUTBOX_BACKOFF_MIN) - 1)
    return utc_iso(now + timedelta(minutes=OUTBOX_BACKOFF_MIN[idx]))


def due_outbox(conn: sqlite3.Connection, *, now: datetime) -> list[dict[str, Any]]:
    cutoff = utc_iso(now - timedelta(days=OUTBOX_MAX_AGE_DAYS))
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM friend_message WHERE direction = 'out' AND status = 'queued' "
            "AND created_at >= ? AND (next_try_at IS NULL OR next_try_at <= ?) ORDER BY created_at ASC",
            (cutoff, utc_iso(now)),
        ).fetchall()
    ]


# ---------------------------------------------------------------- shared plans

def create_plan(
    conn: sqlite3.Connection,
    *,
    friend_id: int,
    title: str,
    when_at: str | None,
    notes: str,
    now: datetime,
    local_confirmed: bool = False,
    peer_confirmed: bool = False,
) -> int:
    ts = utc_iso(now)
    status = "confirmed" if (local_confirmed and peer_confirmed) else "proposed"
    cur = conn.execute(
        "INSERT INTO friend_plan(friend_id, title, when_at, notes, status, local_confirmed, peer_confirmed, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (int(friend_id), title, when_at, notes, status, 1 if local_confirmed else 0, 1 if peer_confirmed else 0, ts, ts),
    )
    conn.commit()
    return int(cur.lastrowid)


def list_plans(conn: sqlite3.Connection, friend_id: int) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM friend_plan WHERE friend_id = ? ORDER BY id DESC", (int(friend_id),)
        ).fetchall()
    ]


def confirm_plan(conn: sqlite3.Connection, plan_id: int, *, side: str, now: datetime) -> dict[str, Any] | None:
    col = "local_confirmed" if side == "local" else "peer_confirmed"
    conn.execute(f"UPDATE friend_plan SET {col} = 1, updated_at = ? WHERE id = ?", (utc_iso(now), int(plan_id)))
    r = conn.execute("SELECT * FROM friend_plan WHERE id = ?", (int(plan_id),)).fetchone()
    if r and r["local_confirmed"] and r["peer_confirmed"] and r["status"] == "proposed":
        conn.execute("UPDATE friend_plan SET status = 'confirmed', updated_at = ? WHERE id = ?", (utc_iso(now), int(plan_id)))
        r = conn.execute("SELECT * FROM friend_plan WHERE id = ?", (int(plan_id),)).fetchone()
    conn.commit()
    return dict(r) if r else None
