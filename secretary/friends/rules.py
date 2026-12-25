"""Sharing rules per friend and per topic. Read by code before any fact is fetched.

Topics that can never be shared have no entry here and no fetcher in `facts.py`:
mail text/senders, calendar event names, private chat, grades, finance, personal details,
notes, files, and other friends' chats.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from secretary.friends.models import RuleDecision, TopicKey
from secretary.store.repo import utc_iso

TOPICS: tuple[TopicKey, ...] = (
    "free_times",
    "relay",
    "plans",
    "competitions",
    "interests",
    "course_deadlines",
    "courses",
    "grades",
    "study_plan",
    "profile",
    "notes",
    "other",
)

DEFAULT_RULES: dict[TopicKey, RuleDecision] = {
    "free_times": "share",
    "relay": "share",
    "plans": "share",
    "competitions": "ask",
    "interests": "ask",
    "course_deadlines": "ask",
    "courses": "never",
    "grades": "never",
    "study_plan": "never",
    "profile": "never",
    "notes": "never",
    "other": "ask",
}

FIXED_TOPICS: frozenset[str] = frozenset({"other"})
DECISIONS: tuple[RuleDecision, ...] = ("share", "ask", "never")
SHARING_NOTE_MAX_CHARS = 400
_NOTE_KEY_PREFIX = "friend_sharing_note."

TOPIC_LABELS: dict[str, str] = {
    "free_times": "Free times (09:00-21:00 ranges only)",
    "relay": "Messages I ask to pass on",
    "plans": "Shared plans with this friend",
    "competitions": "Competitions (name & status)",
    "interests": "Interests (keep list)",
    "course_deadlines": "Course deadlines",
    "courses": "Courses I am taking",
    "grades": "Grades (opt-in)",
    "study_plan": "Study plan blocks (opt-in)",
    "profile": "Basic profile (major, year, school — no IDs)",
    "notes": "Study notes snippets (opt-in)",
    "other": "Other questions (always ask me)",
}


def seed_default_rules(conn: sqlite3.Connection, friend_id: int, *, now: datetime) -> None:
    ts = utc_iso(now)
    for topic, decision in DEFAULT_RULES.items():
        conn.execute(
            "INSERT OR IGNORE INTO friend_rule(friend_id, topic, decision, updated_at) VALUES (?, ?, ?, ?)",
            (int(friend_id), topic, decision, ts),
        )


def get_rules(conn: sqlite3.Connection, friend_id: int) -> dict[str, str]:
    out = dict(DEFAULT_RULES)
    for r in conn.execute(
        "SELECT topic, decision FROM friend_rule WHERE friend_id = ?", (int(friend_id),)
    ):
        t = str(r["topic"])
        if t in TOPICS and t not in FIXED_TOPICS:
            out[t] = str(r["decision"])
    out["other"] = "ask"
    return out


def _clean_note(note: str) -> str:
    cleaned = "".join(ch if ch == "\n" or (ord(ch) >= 32 and ord(ch) != 127) else " " for ch in (note or ""))
    cleaned = " ".join(cleaned.split())
    return cleaned[:SHARING_NOTE_MAX_CHARS]


def get_sharing_note(conn: sqlite3.Connection, friend_id: int) -> str:
    row = conn.execute(
        "SELECT value FROM setting WHERE key = ?",
        (f"{_NOTE_KEY_PREFIX}{int(friend_id)}",),
    ).fetchone()
    return _clean_note(str(row["value"])) if row and row["value"] is not None else ""


def set_sharing_note(
    conn: sqlite3.Connection,
    friend_id: int,
    note: str,
    *,
    now: datetime,
) -> tuple[bool, str]:
    del now
    key = f"{_NOTE_KEY_PREFIX}{int(friend_id)}"
    cleaned = _clean_note(note)
    if not cleaned:
        conn.execute("DELETE FROM setting WHERE key = ?", (key,))
        conn.commit()
        return True, "Cleared custom sharing note."
    conn.execute(
        "INSERT INTO setting(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, cleaned),
    )
    conn.commit()
    return True, "Saved custom sharing note."


def set_rule(
    conn: sqlite3.Connection,
    friend_id: int,
    topic: str,
    decision: str,
    *,
    now: datetime,
) -> tuple[bool, str]:
    if topic not in TOPICS:
        return False, f"Unknown topic: {topic}."
    if topic in FIXED_TOPICS:
        return False, "The 'other' topic is fixed to 'ask' and cannot be changed."
    if decision not in DECISIONS:
        return False, f"Invalid decision: {decision}."
    conn.execute(
        "INSERT INTO friend_rule(friend_id, topic, decision, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(friend_id, topic) DO UPDATE SET decision = excluded.decision, updated_at = excluded.updated_at",
        (int(friend_id), topic, decision, utc_iso(now)),
    )
    return True, f"Set {topic} to {decision}."


def partition_topics(rules: dict[str, str], requested: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Split requested topics into (share, ask, never) using code-owned rules only."""
    share: list[str] = []
    ask: list[str] = []
    never: list[str] = []
    seen: set[str] = set()
    for t in requested:
        if t not in TOPICS or t in seen:
            continue
        seen.add(t)
        dec = "ask" if t in FIXED_TOPICS else rules.get(t, DEFAULT_RULES[t])  # type: ignore[index]
        if dec == "share":
            share.append(t)
        elif dec == "never":
            never.append(t)
        else:
            ask.append(t)
    return share, ask, never


_RULE_RANK: dict[str, int] = {"share": 0, "ask": 1, "never": 2}


def intersect_group_rules(conn: sqlite3.Connection, friend_ids: list[int]) -> dict[str, str]:
    """Return strictest-rule intersection across all group members: never > ask > share.

    - If any member has 'never' for a topic, the group rule is 'never'.
    - Else if any member has 'ask' (or no members exist), the group rule is 'ask'.
    - Only if every member has 'share' is the group rule 'share'.
    - Fixed topics ('other') stay 'ask' (or 'never' if ever set).
    """
    unique_ids = sorted({int(fid) for fid in friend_ids})
    if not unique_ids:
        return {t: "ask" for t in TOPICS}
    member_rules = [get_rules(conn, fid) for fid in unique_ids]
    out: dict[str, str] = {}
    for t in TOPICS:
        if t in FIXED_TOPICS:
            out[t] = "ask"
            continue
        strictest = "share"
        for mr in member_rules:
            dec = mr.get(t, DEFAULT_RULES[t])
            if _RULE_RANK.get(dec, 1) > _RULE_RANK[strictest]:
                strictest = dec
        out[t] = strictest
    out["other"] = "ask"
    return out


def _clean_note(note: str) -> str:
    cleaned = "".join(ch if ch == "\n" or (ord(ch) >= 32 and ord(ch) != 127) else " " for ch in (note or ""))
    cleaned = " ".join(cleaned.split())
    return cleaned[:SHARING_NOTE_MAX_CHARS]


def get_sharing_note(conn: sqlite3.Connection, friend_id: int) -> str:
    row = conn.execute(
        "SELECT value FROM setting WHERE key = ?",
        (f"{_NOTE_KEY_PREFIX}{int(friend_id)}",),
    ).fetchone()
    return _clean_note(str(row["value"])) if row and row["value"] is not None else ""


def set_sharing_note(
    conn: sqlite3.Connection,
    friend_id: int,
    note: str,
    *,
    now: datetime,
) -> tuple[bool, str]:
    del now
    key = f"{_NOTE_KEY_PREFIX}{int(friend_id)}"
    cleaned = _clean_note(note)
    if not cleaned:
        conn.execute("DELETE FROM setting WHERE key = ?", (key,))
        conn.commit()
        return True, "Cleared custom sharing note."
    conn.execute(
        "INSERT INTO setting(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, cleaned),
    )
    conn.commit()
    return True, "Saved custom sharing note."
