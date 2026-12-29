"""What the owner said yes or no to on approval cards (Privacy page).

It starts with the first build that has it: older activity rows mix the owner's decisions with steps the app may do by
itself, so they are not guessed into it. Only the broker writes here, at the moment a card is approved, declined or runs out.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from secretary.store import repo

# Their cards can show personal values: only the kind of action is kept.
_NO_WORDS = {"fill_form": "Fill in a form", "save_personal_detail": "Save a personal detail"}


def record(conn: sqlite3.Connection, decision: str, action_type: str, summary: str, *, now: datetime, via: str = "app") -> None:
    first = next((ln.strip() for ln in (summary or "").splitlines() if ln.strip()), action_type.replace("_", " "))
    conn.execute("INSERT INTO approval_event(ts, action_type, summary, decision, via) VALUES (?, ?, ?, ?, ?)",
                 (repo.utc_iso(now), action_type, _NO_WORDS.get(action_type, first)[:240], decision, via))
    conn.commit()


def rows(conn: sqlite3.Connection, *, limit: int = 100, before: int | None = None) -> list[dict[str, Any]]:
    got = conn.execute("SELECT id, ts, action_type, summary, decision, via FROM approval_event WHERE id < ? ORDER BY id DESC LIMIT ?",
                       (before or 2**62, limit)).fetchall()
    return [dict(r) for r in got]
