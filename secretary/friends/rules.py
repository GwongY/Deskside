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
    "other",
)

DEFAULT_RULES: dict[TopicKey, RuleDecision] = {
    "free_times": "share",
    "relay": "share",
    "plans": "share",
    "competitions": "ask",
    "interests": "ask",
    "course_deadlines": "ask",
    "other": "ask",
}

FIXED_TOPICS: frozenset[str] = frozenset({"other"})
DECISIONS: tuple[RuleDecision, ...] = ("share", "ask", "never")

TOPIC_LABELS: dict[str, str] = {
    "free_times": "Free times (09:00-21:00 ranges only)",
    "relay": "Messages I ask to pass on",
    "plans": "Shared plans with this friend",
    "competitions": "Competitions (name & status)",
    "interests": "Interests (keep list)",
    "course_deadlines": "Course deadlines",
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
