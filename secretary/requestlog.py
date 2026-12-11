"""Which request caused it (docs/PRIVACY_PROOF_SPEC.md B1).

One `request_log` row per owner request: the owner's own words (cut to 120 characters), never mail text.
The id travels in a context variable, so `repo.audit` and `undo.record` can attach it to whatever the request
changed without every function passing it along. The variable is set where the request is routed (chat,
Discord command, dashboard endpoint, button) and is copied into worker threads by `asyncio.to_thread`.
"""
from __future__ import annotations

import contextvars
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from secretary.store import repo

VIA = ("chat", "discord_dm", "discord_command", "dashboard", "button")
MAX_TEXT = 120
KEEP_DAYS = 30
# Intents whose words may hold a secret or a personal value: the row says only that a request happened.
_REDACTED_INTENTS = {"save_personal_detail": "(a personal detail, not kept)",
                     "update_profile": "(a profile change)"}

CURRENT: contextvars.ContextVar[int | None] = contextvars.ContextVar("request_id", default=None)


def current() -> int | None:
    return CURRENT.get()


def write(conn: sqlite3.Connection, via: str, text: str = "", intent: str | None = None, *, now: datetime,
          redact: bool = False) -> int:
    """Write one row (no current-request side effect). `text` is the owner's own words, or '' for a button."""
    if via not in VIA:
        raise ValueError(f"unknown request channel {via!r}")
    clean = " ".join((text or "").split())
    if intent in _REDACTED_INTENTS:
        clean = _REDACTED_INTENTS[intent]
    elif redact:
        clean = "(not kept: it may hold a personal detail)"
    clean = clean[:MAX_TEXT]
    cur = conn.execute("INSERT INTO request_log(ts, via, text, intent) VALUES (?, ?, ?, ?)",
                       (repo.utc_iso(now), via, clean, intent))
    conn.commit()
    return int(cur.lastrowid)


def log(conn: sqlite3.Connection, via: str, text: str = "", intent: str | None = None, *, now: datetime,
        redact: bool = False) -> int:
    """`write`, and make the row the current request so audit rows and undo entries made next carry its id."""
    rid = write(conn, via, text, intent, now=now, redact=redact)
    CURRENT.set(rid)
    return rid


def get(conn: sqlite3.Connection, request_id: Any) -> dict[str, Any] | None:
    if not isinstance(request_id, int) or isinstance(request_id, bool):
        return None
    row = conn.execute("SELECT id, ts, via, text, intent FROM request_log WHERE id = ?", (request_id,)).fetchone()
    return dict(row) if row else None


def purge(conn: sqlite3.Connection, *, now: datetime, keep_days: int = KEEP_DAYS) -> int:
    cur = conn.execute("DELETE FROM request_log WHERE ts < ?", (repo.utc_iso(now - timedelta(days=keep_days)),))
    conn.commit()
    return int(cur.rowcount)
