"""Command logic as plain functions; no Discord import, so it is testable without a bot.

Each function takes an open connection (it never opens one) and returns reply text.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from secretary.bot import messages
from secretary.config import Settings
from secretary.store import repo

URGENT_WITHIN = timedelta(hours=48)


def is_owner(user_id: int, settings: Settings) -> bool:
    """Nobody is the owner until discord_owner_id is configured (0 = unset)."""
    return settings.discord_owner_id != 0 and user_id == settings.discord_owner_id


def cmd_today(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> str:
    return messages.build_today(conn, now=now, tz=settings.tz)


def cmd_week(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> str:
    return messages.build_week(conn, now=now, tz=settings.tz)


def digest_due(settings: Settings, *, now: datetime) -> bool:
    """Whether the scheduled digest should go out at `now` (weekday judged in local time)."""
    return not settings.digest_weekdays_only or now.astimezone(settings.tz).weekday() < 5


def cmd_digest(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> str:
    return messages.build_digest(conn, now=now, tz=settings.tz, paused=repo.is_paused(conn))


def cmd_done(conn: sqlite3.Connection, item_id: int, *, now: datetime) -> str:
    if not repo.mark_done(conn, item_id):
        return f"No active item #{item_id}."
    repo.audit(conn, "owner", "done", {"item_id": item_id}, now=now)
    return f"Marked #{item_id} as done."


def cmd_pause(conn: sqlite3.Connection, *, now: datetime) -> str:
    repo.set_paused(conn, True)
    repo.audit(conn, "owner", "pause", {}, now=now)
    return "⏸ Paused: collectors and alerts are stopped. Send /resume to restart."


def cmd_resume(conn: sqlite3.Connection, *, now: datetime) -> str:
    repo.set_paused(conn, False)
    repo.audit(conn, "owner", "resume", {}, now=now)
    return "▶️ Resumed: collectors and alerts are running."


def cmd_status(conn: sqlite3.Connection, settings: Settings) -> str:
    return messages.build_status(conn, tz=settings.tz, model=settings.llm_model,
                                 data_label=settings.data_label)


def urgent_alert_text(conn: sqlite3.Connection, *, now: datetime,
                      tz: ZoneInfo) -> list[tuple[str, list[int]]]:
    """Messages (text, item ids) for deadlines due within 48 h not yet alerted.

    Every urgent item appears in exactly one message, each within the Discord limit.
    Does NOT mark them alerted: the caller marks each message's ids only after its send succeeds.
    """
    rows = repo.urgent_unalerted(conn, now=now, within=URGENT_WITHIN)
    return messages.build_urgent(rows, now=now, tz=tz) if rows else []
