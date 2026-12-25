"""Discord notifications for ready lecture transcripts (Part 5).

Strict privacy & delivery rules:
- One Discord message per lecture (`lecture_recording.notified_at` dedup; marked only after send succeeds).
- Sent ONLY through `secretary.bot.send.send`.
- Respects `discord_detail`, paused state, quiet hours, and owner-chatting quiet flag.
- ONLY the count goes to Discord: never quotes, never transcript text, never recording title,
  never password, never secret URL.
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime
from typing import Any

from secretary import prefs
from secretary.bot import messages
from secretary.bot import send as bot_send
from secretary.lectures.store import RecordingRow, mark_recording_notified, unnotified_recordings
from secretary.store import repo
from secretary.store.db import connect


def build_lecture_ready_message(rec: RecordingRow, *, minimal: bool = False) -> str:
    """Build the count-only Discord message for one ready lecture transcript.

    Never includes quotes, transcript text, recording title, password, or any URL.
    """
    n = max(0, int(rec.tip_count or 0))
    tip_phrase = f"{n} exam tip" if n == 1 else f"{n} exam tips"
    partial = " (partial transcript)" if rec.status == "partial" else ""
    if minimal:
        return f"A lecture transcript is ready{partial} — {tip_phrase} found. Open the desktop app to view them."
    return f"Lecture transcript ready for {messages.esc(rec.course)}{partial} — {tip_phrase} found. Open the desktop app to view them."


def collect_pending_notifications(
    conn: sqlite3.Connection,
    settings: Any,
    *,
    now: datetime,
    owner_chatting: bool = False,
) -> list[tuple[int, str]]:
    """Return `[(recording_id, message_text), ...]` ready to send, respecting pause, quiet hours, and detail."""
    if owner_chatting:
        return []
    if repo.is_paused(conn):
        return []
    proactive_prefs = prefs.load_proactive_prefs(conn)
    if prefs.is_quiet_hours(now.astimezone(settings.tz).time(), proactive_prefs):
        return []
    minimal = messages.detail_level(conn, settings) == "minimal"
    pending = unnotified_recordings(conn)
    return [(rec.id, build_lecture_ready_message(rec, minimal=minimal)) for rec in pending]


async def send_ready_notifications(
    db_path: Any,
    settings: Any,
    target: Any,
    *,
    now: datetime,
    owner_chatting: bool = False,
    **send_kwargs: Any,
) -> list[int]:
    """Send count-only Discord DMs for ready lecture transcripts through `bot/send.py`.

    Marks each recording notified ONLY after `bot_send.send` returns without error.
    Returns the list of recording IDs successfully notified.
    """
    def _load() -> list[tuple[int, str]]:
        conn = connect(db_path)
        try:
            return collect_pending_notifications(conn, settings, now=now, owner_chatting=owner_chatting)
        finally:
            conn.close()

    def _mark(recording_id: int) -> None:
        conn = connect(db_path)
        try:
            mark_recording_notified(conn, recording_id, now=now)
        finally:
            conn.close()

    batch = await asyncio.to_thread(_load)
    sent_ids: list[int] = []
    for rec_id, text in batch:
        await bot_send.send(settings, target, text, **send_kwargs)
        await asyncio.to_thread(_mark, rec_id)
        sent_ids.append(rec_id)
    return sent_ids
