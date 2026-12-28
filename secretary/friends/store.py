"""SQLite storage helpers for friend-to-friend AI chat.

API keys are NEVER stored in SQLite; they live sealed in `secret_store`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from secretary.friends.models import MAX_CONTEXT_CHARS, MAX_CONTEXT_MESSAGES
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


def resumed_status(friend: dict[str, Any]) -> str:
    """What a paused friend goes back to: connected only when both sides have confirmed."""
    return "active" if friend["local_confirmed"] and friend["peer_confirmed"] else "waiting"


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


def pending_incoming(conn: sqlite3.Connection, *, limit: int = 20) -> list[dict[str, Any]]:
    """Return unprocessed incoming friend messages for active friends, oldest first."""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT m.* FROM friend_message m "
            "JOIN friend f ON f.id = m.friend_id "
            "WHERE m.direction = 'in' AND m.status = 'received' AND m.flagged = 0 AND f.status = 'active' "
            "AND NOT EXISTS (SELECT 1 FROM friend_message r WHERE r.reply_to = m.id) "
            "ORDER BY m.created_at ASC, m.rowid ASC LIMIT ?",
            (int(limit),),
        ).fetchall()
    ]


def recent_messages_all(conn: sqlite3.Connection, *, limit: int = 15) -> list[dict[str, Any]]:
    """Return recent friend_message rows across all friends (including flagged ones) for read-only chat context."""
    rows = conn.execute(
        "SELECT m.*, f.name AS friend_name, f.status AS friend_status, f.paused_reason AS friend_paused_reason "
        "FROM friend_message m "
        "JOIN friend f ON f.id = m.friend_id "
        "WHERE m.direction IN ('in', 'out', 'summary') "
        "ORDER BY m.created_at DESC, m.rowid DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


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


# ---------------------------------------------------------------- friend groups

def create_group(
    conn: sqlite3.Connection,
    *,
    name: str,
    member_friend_ids: list[int],
    now: datetime,
    group_key: str | None = None,
) -> dict[str, Any]:
    ts = utc_iso(now)
    gkey = (group_key or str(uuid.uuid4())).strip()
    cur = conn.execute(
        "INSERT INTO friend_group(group_key, name, status, created_at, updated_at) VALUES (?, ?, 'active', ?, ?)",
        (gkey, name.strip()[:120] or "Group", ts, ts),
    )
    gid = int(cur.lastrowid)
    for fid in sorted({int(x) for x in member_friend_ids}):
        if get_friend(conn, fid) is not None:
            conn.execute(
                "INSERT OR IGNORE INTO friend_group_member(group_id, friend_id, added_at) VALUES (?, ?, ?)",
                (gid, fid, ts),
            )
    conn.commit()
    return get_group(conn, gid) or {"id": gid, "group_key": gkey, "name": name}


def list_groups(conn: sqlite3.Connection, *, kind: str | None = "friends") -> list[dict[str, Any]]:
    if kind is None:
        rows = conn.execute(
            "SELECT * FROM friend_group WHERE status != 'archived' ORDER BY id DESC"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM friend_group WHERE status != 'archived' AND kind = ? ORDER BY id DESC",
            (str(kind),),
        ).fetchall()
    return [dict(r) for r in rows]


def get_group(conn: sqlite3.Connection, group_id: int) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM friend_group WHERE id = ?", (int(group_id),)).fetchone()
    return dict(r) if r else None


def get_group_by_key(conn: sqlite3.Connection, group_key: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM friend_group WHERE group_key = ?", (str(group_key),)).fetchone()
    return dict(r) if r else None


def update_group_status(
    conn: sqlite3.Connection,
    group_id: int,
    *,
    status: str,
    paused_reason: str | None = None,
    now: datetime,
) -> None:
    conn.execute(
        "UPDATE friend_group SET status = ?, paused_reason = ?, updated_at = ? WHERE id = ?",
        (status, paused_reason, utc_iso(now), int(group_id)),
    )
    conn.commit()


def list_group_members(conn: sqlite3.Connection, group_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT f.id, f.name, f.address, f.status, f.paused_reason, m.added_at "
        "FROM friend_group_member m "
        "JOIN friend f ON f.id = m.friend_id "
        "WHERE m.group_id = ? ORDER BY f.id ASC",
        (int(group_id),),
    ).fetchall()
    return [dict(r) for r in rows]


def add_group_member(conn: sqlite3.Connection, group_id: int, friend_id: int, *, now: datetime) -> bool:
    grp = get_group(conn, group_id)
    if grp is None or get_friend(conn, friend_id) is None:
        return False
    if str(grp.get("kind") or "friends") != "friends":
        return False  # Rule 8: no friends in an AI group
    conn.execute(
        "INSERT OR IGNORE INTO friend_group_member(group_id, friend_id, added_at) VALUES (?, ?, ?)",
        (int(group_id), int(friend_id), utc_iso(now)),
    )
    conn.execute("UPDATE friend_group SET updated_at = ? WHERE id = ?", (utc_iso(now), int(group_id)))
    conn.commit()
    return True


def remove_group_member(conn: sqlite3.Connection, group_id: int, friend_id: int, *, now: datetime) -> bool:
    cur = conn.execute(
        "DELETE FROM friend_group_member WHERE group_id = ? AND friend_id = ?",
        (int(group_id), int(friend_id)),
    )
    conn.execute("UPDATE friend_group SET updated_at = ? WHERE id = ?", (utc_iso(now), int(group_id)))
    conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------- group messages

def group_message_exists(conn: sqlite3.Connection, msg_id: str) -> bool:
    return conn.execute("SELECT 1 FROM friend_group_message WHERE id = ?", (msg_id,)).fetchone() is not None


def insert_group_message(
    conn: sqlite3.Connection,
    *,
    msg_id: str,
    group_id: int,
    direction: str,
    author: str,
    text: str,
    now: datetime,
    sender_friend_id: int | None = None,
    sender_ai_id: int | None = None,
    seq: int = 0,
    kind: str = "chat",
    task: str = "",
    facts: list[str] | None = None,
    flagged: bool = False,
    flag_reason: str | None = None,
    reply_to: str | None = None,
    status: str = "sent",
    sent_at: str | None = None,
    sender_label: str = "",
    is_late: bool = False,
) -> bool:
    cur = conn.execute(
        """INSERT OR IGNORE INTO friend_group_message
           (id, group_id, sender_friend_id, sender_ai_id, seq, direction, author, kind, text, task, facts_json,
            flagged, flag_reason, reply_to, status, sender_label, is_late, created_at, sent_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            msg_id,
            int(group_id),
            int(sender_friend_id) if sender_friend_id is not None else None,
            int(sender_ai_id) if sender_ai_id is not None else None,
            int(seq),
            direction,
            author,
            kind,
            text,
            task,
            json.dumps(facts or [], ensure_ascii=False),
            1 if flagged else 0,
            flag_reason,
            reply_to,
            status,
            str(sender_label or "")[:80],
            1 if is_late else 0,
            utc_iso(now),
            sent_at,
        ),
    )
    conn.commit()
    return cur.rowcount > 0


def update_group_message_status(
    conn: sqlite3.Connection,
    msg_id: str,
    *,
    status: str,
    sent_at: str | None = None,
) -> None:
    if sent_at is not None:
        conn.execute(
            "UPDATE friend_group_message SET status = ?, sent_at = ? WHERE id = ?",
            (status, sent_at, msg_id),
        )
    else:
        conn.execute("UPDATE friend_group_message SET status = ? WHERE id = ?", (status, msg_id))
    conn.commit()


def list_group_messages(conn: sqlite3.Connection, group_id: int, *, limit: int = 80) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT m.*, COALESCE(a.name, f.name) AS sender_name, a.provider AS sender_ai_provider "
        "FROM friend_group_message m "
        "LEFT JOIN friend f ON f.id = m.sender_friend_id "
        "LEFT JOIN friend_group_ai a ON a.id = m.sender_ai_id "
        "WHERE m.group_id = ? ORDER BY m.created_at DESC, m.rowid DESC LIMIT ?",
        (int(group_id), int(limit)),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


def recent_group_shared_messages(
    conn: sqlite3.Connection,
    group_id: int,
    *,
    limit: int = MAX_CONTEXT_MESSAGES,
    max_chars: int = MAX_CONTEXT_CHARS,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT m.id, m.direction, m.author, m.text, m.created_at, f.name AS sender_name "
        "FROM friend_group_message m "
        "LEFT JOIN friend f ON f.id = m.sender_friend_id "
        "WHERE m.group_id = ? AND m.direction IN ('in', 'out') AND m.status IN ('received', 'sent', 'queued') "
        "ORDER BY m.created_at DESC, m.rowid DESC LIMIT ?",
        (int(group_id), int(limit)),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in reversed(rows):
        d = dict(r)
        d["text"] = str(d["text"])[:max_chars]
        out.append(d)
    return out


def group_held_drafts(conn: sqlite3.Connection, group_id: int | None = None) -> list[dict[str, Any]]:
    if group_id is None:
        rows = conn.execute(
            "SELECT m.*, g.name AS group_name FROM friend_group_message m "
            "JOIN friend_group g ON g.id = m.group_id "
            "WHERE m.direction = 'held' AND m.status = 'held' ORDER BY m.created_at DESC"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT m.*, g.name AS group_name FROM friend_group_message m "
            "JOIN friend_group g ON g.id = m.group_id "
            "WHERE m.group_id = ? AND m.direction = 'held' AND m.status = 'held' ORDER BY m.created_at DESC",
            (int(group_id),),
        ).fetchall()
    return [dict(r) for r in rows]


def pending_group_incoming(conn: sqlite3.Connection, *, limit: int = 20) -> list[dict[str, Any]]:
    """Return unprocessed incoming group messages for active friend groups (never AI groups), oldest first."""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT m.* FROM friend_group_message m "
            "JOIN friend_group g ON g.id = m.group_id "
            "WHERE g.kind = 'friends' AND m.direction = 'in' AND m.status = 'received' AND m.flagged = 0 "
            "AND g.status = 'active' "
            "AND NOT EXISTS (SELECT 1 FROM friend_group_message r WHERE r.reply_to = m.id) "
            "ORDER BY m.created_at ASC, m.rowid ASC LIMIT ?",
            (int(limit),),
        ).fetchall()
    ]


def due_group_outbox(conn: sqlite3.Connection, *, now: datetime) -> list[dict[str, Any]]:
    cutoff = utc_iso(now - timedelta(days=OUTBOX_MAX_AGE_DAYS))
    return [
        dict(r)
        for r in conn.execute(
            "SELECT m.* FROM friend_group_message m "
            "JOIN friend_group g ON g.id = m.group_id "
            "WHERE g.kind = 'friends' AND m.direction = 'out' AND m.status = 'queued' AND g.status = 'active' "
            "AND m.created_at >= ? ORDER BY m.created_at ASC",
            (cutoff,),
        ).fetchall()
    ]


def recent_group_messages_all(conn: sqlite3.Connection, *, limit: int = 15) -> list[dict[str, Any]]:
    """Return recent friend_group_message rows across friend groups (never AI groups) for chat context."""
    rows = conn.execute(
        "SELECT m.*, g.name AS group_name, g.status AS group_status, g.paused_reason AS group_paused_reason, "
        "f.name AS sender_name "
        "FROM friend_group_message m "
        "JOIN friend_group g ON g.id = m.group_id "
        "LEFT JOIN friend f ON f.id = m.sender_friend_id "
        "WHERE g.kind = 'friends' AND m.direction IN ('in', 'out', 'summary') "
        "ORDER BY m.created_at DESC, m.rowid DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


def group_ai_streak_count(conn: sqlite3.Connection, group_id: int) -> int:
    rows = conn.execute(
        "SELECT author, direction FROM friend_group_message "
        "WHERE group_id = ? AND direction IN ('in', 'out') AND status IN ('received', 'sent', 'queued') "
        "ORDER BY created_at DESC, rowid DESC LIMIT 20",
        (int(group_id),),
    ).fetchall()
    streak = 0
    for r in rows:
        if r["author"] == "human":
            break
        if r["author"] == "ai":
            streak += 1
    return streak


def group_ai_sent_today(conn: sqlite3.Connection, group_id: int, *, now: datetime) -> int:
    day_prefix = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    row = conn.execute(
        "SELECT COUNT(*) FROM friend_group_message "
        "WHERE group_id = ? AND direction = 'out' AND author = 'ai' AND status IN ('sent', 'queued') "
        "AND created_at LIKE ?",
        (int(group_id), f"{day_prefix}%"),
    ).fetchone()
    return int(row[0]) if row else 0


# ---------------------------------------------------------------- group plans

def create_group_plan(
    conn: sqlite3.Connection,
    *,
    group_id: int,
    title: str,
    when_at: str | None,
    notes: str,
    now: datetime,
    local_confirmed: bool = False,
    confirmed_member_ids: list[int] | None = None,
) -> int:
    ts = utc_iso(now)
    confirmed = sorted({int(x) for x in (confirmed_member_ids or [])})
    members = list_group_members(conn, group_id)
    all_confirmed = bool(local_confirmed and members and all(int(m["id"]) in confirmed for m in members))
    status = "confirmed" if all_confirmed else "proposed"
    cur = conn.execute(
        "INSERT INTO friend_group_plan(group_id, title, when_at, notes, status, local_confirmed, "
        "confirmed_members_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            int(group_id),
            title,
            when_at,
            notes,
            status,
            1 if local_confirmed else 0,
            json.dumps(confirmed),
            ts,
            ts,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def list_group_plans(conn: sqlite3.Connection, group_id: int) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM friend_group_plan WHERE group_id = ? ORDER BY id DESC", (int(group_id),)
        ).fetchall()
    ]


def confirm_group_plan(
    conn: sqlite3.Connection,
    plan_id: int,
    *,
    side: str,
    now: datetime,
    friend_id: int | None = None,
) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM friend_group_plan WHERE id = ?", (int(plan_id),)).fetchone()
    if not r:
        return None
    ts = utc_iso(now)
    local_conf = int(r["local_confirmed"])
    confirmed_members = list(json.loads(r["confirmed_members_json"] or "[]"))
    if side == "local":
        local_conf = 1
    elif friend_id is not None and int(friend_id) not in confirmed_members:
        confirmed_members.append(int(friend_id))
    confirmed_members = sorted({int(x) for x in confirmed_members})
    members = list_group_members(conn, int(r["group_id"]))
    all_confirmed = bool(local_conf and members and all(int(m["id"]) in confirmed_members for m in members))
    new_status = "confirmed" if (all_confirmed and r["status"] == "proposed") else r["status"]
    conn.execute(
        "UPDATE friend_group_plan SET local_confirmed = ?, confirmed_members_json = ?, status = ?, updated_at = ? "
        "WHERE id = ?",
        (local_conf, json.dumps(confirmed_members), new_status, ts, int(plan_id)),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM friend_group_plan WHERE id = ?", (int(plan_id),)).fetchone()
    return dict(updated) if updated else None


# ---------------------------------------------------------------- AI groups (kind='ai')

def hash_ai_key(raw_key: str) -> str:
    return hashlib.sha256((raw_key or "").encode("utf-8")).hexdigest()


def generate_ai_key() -> str:
    return "cs_" + secrets.token_urlsafe(32)


def create_ai_group(conn: sqlite3.Connection, *, name: str, now: datetime) -> dict[str, Any]:
    ts = utc_iso(now)
    gkey = str(uuid.uuid4())
    clean_name = (name or "").strip()[:120] or "AI Group"
    cur = conn.execute(
        "INSERT INTO friend_group(group_key, name, kind, local_ai_enabled, status, created_at, updated_at) "
        "VALUES (?, ?, 'ai', 0, 'active', ?, ?)",
        (gkey, clean_name, ts, ts),
    )
    gid = int(cur.lastrowid)
    seed_ai_group_default_rules(conn, gid, now=now)
    conn.commit()
    return get_group(conn, gid) or {"id": gid, "group_key": gkey, "name": clean_name, "kind": "ai"}


def delete_group(conn: sqlite3.Connection, group_id: int) -> bool:
    cur = conn.execute("DELETE FROM friend_group WHERE id = ?", (int(group_id),))
    conn.commit()
    return cur.rowcount > 0


def set_group_local_ai_enabled(
    conn: sqlite3.Connection, group_id: int, enabled: bool, *, now: datetime
) -> dict[str, Any] | None:
    conn.execute(
        "UPDATE friend_group SET local_ai_enabled = ?, updated_at = ? WHERE id = ? AND kind = 'ai'",
        (1 if enabled else 0, utc_iso(now), int(group_id)),
    )
    conn.commit()
    return get_group(conn, group_id)


def add_group_ai(
    conn: sqlite3.Connection,
    group_id: int,
    *,
    name: str,
    now: datetime,
    provider: str = "",
    is_simulated: bool = False,
) -> tuple[dict[str, Any], str]:
    """Add an outside AI to an AI group. Refuses friend groups (Rule 8). Returns `(ai_row_without_key_hash, raw_key)`."""
    grp = get_group(conn, group_id)
    if grp is None:
        raise ValueError("Group not found.")
    if str(grp.get("kind") or "friends") != "ai":
        raise ValueError("Outside AIs cannot be added to a friend group.")
    clean_name = (name or "").strip()[:80]
    if not clean_name:
        raise ValueError("AI name is required.")
    raw_key = generate_ai_key()
    khash = hash_ai_key(raw_key)
    ts = utc_iso(now)
    cur = conn.execute(
        "INSERT INTO friend_group_ai(group_id, name, provider, key_hash, is_simulated, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (int(group_id), clean_name, (provider or "").strip()[:60], khash, 1 if is_simulated else 0, ts),
    )
    ai_id = int(cur.lastrowid)
    conn.execute("UPDATE friend_group SET updated_at = ? WHERE id = ?", (ts, int(group_id)))
    conn.commit()
    row = get_group_ai(conn, ai_id) or {"id": ai_id, "group_id": int(group_id), "name": clean_name}
    return row, raw_key


def _sanitize_ai_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out.pop("key_hash", None)
    return out


def get_group_ai(conn: sqlite3.Connection, ai_id: int) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM friend_group_ai WHERE id = ?", (int(ai_id),)).fetchone()
    return _sanitize_ai_row(dict(r)) if r else None


def list_group_ais(
    conn: sqlite3.Connection, group_id: int, *, include_removed: bool = False
) -> list[dict[str, Any]]:
    if include_removed:
        rows = conn.execute(
            "SELECT * FROM friend_group_ai WHERE group_id = ? ORDER BY id ASC", (int(group_id),)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM friend_group_ai WHERE group_id = ? AND removed_at IS NULL ORDER BY id ASC",
            (int(group_id),),
        ).fetchall()
    return [_sanitize_ai_row(dict(r)) for r in rows]


def rotate_group_ai_key(
    conn: sqlite3.Connection, group_id: int, ai_id: int, *, now: datetime
) -> tuple[dict[str, Any] | None, str]:
    r = conn.execute(
        "SELECT id FROM friend_group_ai WHERE id = ? AND group_id = ? AND removed_at IS NULL",
        (int(ai_id), int(group_id)),
    ).fetchone()
    if r is None:
        return None, ""
    raw_key = generate_ai_key()
    khash = hash_ai_key(raw_key)
    conn.execute("UPDATE friend_group_ai SET key_hash = ? WHERE id = ?", (khash, int(ai_id)))
    conn.execute("UPDATE friend_group SET updated_at = ? WHERE id = ?", (utc_iso(now), int(group_id)))
    conn.commit()
    return get_group_ai(conn, ai_id), raw_key


def remove_group_ai(conn: sqlite3.Connection, group_id: int, ai_id: int, *, now: datetime) -> bool:
    ts = utc_iso(now)
    cur = conn.execute(
        "UPDATE friend_group_ai SET removed_at = ?, key_hash = '' WHERE id = ? AND group_id = ? AND removed_at IS NULL",
        (ts, int(ai_id), int(group_id)),
    )
    conn.execute("UPDATE friend_group SET updated_at = ? WHERE id = ?", (ts, int(group_id)))
    conn.commit()
    return cur.rowcount > 0


def find_active_group_ai_by_key(conn: sqlite3.Connection, raw_key: str) -> dict[str, Any] | None:
    """Constant-time lookup of an active outside AI by bearer key using SHA-256 + hmac.compare_digest."""
    if not raw_key or not raw_key.strip():
        return None
    cand = hash_ai_key(raw_key.strip())
    rows = conn.execute(
        "SELECT a.*, g.status AS group_status, g.kind AS group_kind, g.name AS group_name "
        "FROM friend_group_ai a JOIN friend_group g ON g.id = a.group_id "
        "WHERE a.removed_at IS NULL AND a.key_hash != '' AND g.kind = 'ai'"
    ).fetchall()
    matched: dict[str, Any] | None = None
    for r in rows:
        stored = str(r["key_hash"] or "")
        if stored and hmac.compare_digest(stored, cand):
            matched = dict(r)
    return _sanitize_ai_row(matched) if matched else None


def touch_group_ai_seen(
    conn: sqlite3.Connection, ai_id: int, *, now: datetime, read_seq: int | None = None
) -> None:
    ts = utc_iso(now)
    if read_seq is not None:
        conn.execute(
            "UPDATE friend_group_ai SET last_seen_at = ?, last_read_seq = MAX(last_read_seq, ?) WHERE id = ?",
            (ts, int(read_seq), int(ai_id)),
        )
    else:
        conn.execute("UPDATE friend_group_ai SET last_seen_at = ? WHERE id = ?", (ts, int(ai_id)))
    conn.commit()


def next_group_seq(conn: sqlite3.Connection, group_id: int) -> int:
    """The next number, held for this writer until it commits: two members posting at once never share one."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    r = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) AS mx FROM friend_group_message WHERE group_id = ?", (int(group_id),)
    ).fetchone()
    return int(r["mx"] if r else 0) + 1


def list_ai_room_messages(
    conn: sqlite3.Connection, group_id: int, *, after_seq: int = 0, limit: int = 50
) -> list[dict[str, Any]]:
    """Return ONLY visible group messages (never held, summary, or blocked) ordered by seq ASC."""
    rows = conn.execute(
        "SELECT m.id, m.seq, m.direction, m.author, m.kind, m.sender_ai_id, m.sender_label, m.is_late, "
        "m.text, m.created_at, a.name AS sender_ai_name "
        "FROM friend_group_message m "
        "LEFT JOIN friend_group_ai a ON a.id = m.sender_ai_id "
        "WHERE m.group_id = ? AND m.seq > ? AND m.direction IN ('in', 'out') "
        "AND m.status IN ('received', 'sent') AND m.flagged = 0 "
        "ORDER BY m.seq DESC LIMIT ?",
        (int(group_id), int(after_seq), int(limit)),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


def ai_room_sent_today(conn: sqlite3.Connection, group_id: int, *, now: datetime) -> int:
    day_prefix = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    row = conn.execute(
        "SELECT COUNT(*) FROM friend_group_message "
        "WHERE group_id = ? AND author = 'ai' AND direction IN ('in', 'out') "
        "AND status IN ('received', 'sent') AND flagged = 0 AND created_at LIKE ?",
        (int(group_id), f"{day_prefix}%"),
    ).fetchone()
    return int(row[0]) if row else 0


# ---------------------------------------------------------------- AI group per-topic rules

AI_GROUP_TOPICS: tuple[str, ...] = (
    "free_times",
    "course_deadlines",
    "plans",
    "competitions",
    "interests",
    "courses",
    "study_plan",
    "profile",
    "notes",
    "grades",
)

DEFAULT_AI_GROUP_RULES: dict[str, str] = {
    "free_times": "ask",
    "course_deadlines": "ask",
    "plans": "never",
    "competitions": "never",
    "interests": "never",
    "courses": "never",
    "study_plan": "never",
    "profile": "never",
    "notes": "never",
    "grades": "never",
}

AI_GROUP_RULE_MODES: tuple[str, ...] = ("never", "ask", "share")


def seed_ai_group_default_rules(conn: sqlite3.Connection, group_id: int, *, now: datetime) -> None:
    ts = utc_iso(now)
    for topic, mode in DEFAULT_AI_GROUP_RULES.items():
        conn.execute(
            "INSERT OR IGNORE INTO friend_group_ai_rule(group_id, topic, mode, updated_at) VALUES (?, ?, ?, ?)",
            (int(group_id), topic, mode, ts),
        )


def get_ai_group_rules(conn: sqlite3.Connection, group_id: int) -> dict[str, str]:
    out = dict(DEFAULT_AI_GROUP_RULES)
    for r in conn.execute(
        "SELECT topic, mode FROM friend_group_ai_rule WHERE group_id = ?",
        (int(group_id),),
    ).fetchall():
        topic = str(r["topic"])
        mode = str(r["mode"])
        if topic in DEFAULT_AI_GROUP_RULES and mode in AI_GROUP_RULE_MODES:
            out[topic] = mode
    from secretary.friends.rules import hidden_topics  # rules imports nothing from here, but store is imported first

    for topic in hidden_topics(conn):
        out[topic] = "never"
    return out


def set_ai_group_rule(
    conn: sqlite3.Connection, group_id: int, topic: str, mode: str, *, now: datetime
) -> dict[str, str]:
    clean_topic = str(topic or "").strip()
    clean_mode = str(mode or "").strip().lower()
    if clean_topic not in DEFAULT_AI_GROUP_RULES:
        raise ValueError(f"Unsupported AI group topic: {clean_topic}")
    if clean_mode not in AI_GROUP_RULE_MODES:
        raise ValueError(f"Invalid rule mode: {clean_mode}")
    ts = utc_iso(now)
    conn.execute(
        "INSERT INTO friend_group_ai_rule(group_id, topic, mode, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(group_id, topic) DO UPDATE SET mode = excluded.mode, updated_at = excluded.updated_at",
        (int(group_id), clean_topic, clean_mode, ts),
    )
    conn.commit()
    return get_ai_group_rules(conn, group_id)


# ---------------------------------------------------------------- Claude CLI call usage log (Spec §10)

def log_claude_call(conn: sqlite3.Connection, *, group_id: int, model: str, now: datetime) -> int:
    """Count one Claude CLI call when it starts; never stores the packet or prompt text."""
    cur = conn.execute(
        "INSERT INTO claude_call_log(group_id, ts, model) VALUES (?, ?, ?)",
        (int(group_id), utc_iso(now), str(model or "sonnet")[:32]),
    )
    conn.commit()
    return int(cur.lastrowid)


def finish_claude_call(
    conn: sqlite3.Connection,
    call_id: int,
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    duration_s: float,
    ok: bool,
) -> None:
    conn.execute(
        "UPDATE claude_call_log SET model = ?, input_tokens = ?, output_tokens = ?, duration_s = ?, ok = ? WHERE id = ?",
        (str(model or "sonnet")[:32], int(input_tokens or 0), int(output_tokens or 0), float(duration_s or 0.0),
         1 if ok else 0, int(call_id)),
    )
    conn.commit()


def claude_calls_today(conn: sqlite3.Connection, *, now: datetime) -> int:
    """Count Claude CLI calls logged today (UTC day prefix, matching daily cap convention)."""
    day_prefix = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    row = conn.execute(
        "SELECT COUNT(*) FROM claude_call_log WHERE ts LIKE ?",
        (f"{day_prefix}%",),
    ).fetchone()
    return int(row[0]) if row else 0


# ---------------------------------------------------------------- Running summary (Spec §6)

def get_group_summary(conn: sqlite3.Connection, group_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT group_id, text, last_seq, updated_by, updated_at "
        "FROM friend_group_summary WHERE group_id = ?",
        (int(group_id),),
    ).fetchone()
    if row is None:
        return {"group_id": int(group_id), "text": "", "last_seq": 0, "updated_by": "", "updated_at": ""}
    return dict(row)


def upsert_group_summary(
    conn: sqlite3.Connection,
    *,
    group_id: int,
    text: str,
    last_seq: int,
    updated_by: str,
    now: datetime,
) -> dict[str, Any]:
    ts = utc_iso(now)
    conn.execute(
        "INSERT INTO friend_group_summary(group_id, text, last_seq, updated_by, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(group_id) DO UPDATE SET "
        "text = excluded.text, last_seq = excluded.last_seq, updated_by = excluded.updated_by, updated_at = excluded.updated_at",
        (int(group_id), str(text or "").strip(), int(last_seq), str(updated_by or "local_ai")[:32], ts),
    )
    conn.commit()
    return get_group_summary(conn, int(group_id))


# ---------------------------------------------------------------- Muse email wake log (Spec §9)

def log_muse_wake_email(
    conn: sqlite3.Connection,
    *,
    group_id: int,
    ok: bool,
    now: datetime,
) -> int:
    cur = conn.execute(
        "INSERT INTO muse_wake_log(group_id, ts, ok) VALUES (?, ?, ?)",
        (int(group_id), utc_iso(now), 1 if ok else 0),
    )
    conn.commit()
    return int(cur.lastrowid)


def muse_wake_emails_today(conn: sqlite3.Connection, *, now: datetime) -> int:
    day_prefix = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    row = conn.execute(
        "SELECT COUNT(*) FROM muse_wake_log WHERE ts LIKE ?",
        (f"{day_prefix}%",),
    ).fetchone()
    return int(row[0]) if row else 0
