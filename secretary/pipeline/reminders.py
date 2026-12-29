"""When to remind the owner about something in the calendar or on the list, as he chose it himself.

The choice is a number of minutes before: on the event (`calendar_event.remind_min`) or on the found item
(`item_extra.remind_min`). Without a choice an event made in this app is reminded half an hour before, and everything
else is not. Something without a time counts from 9:00 that morning. The messages go out through
`proactive.event_reminders`, so Discord and Windows both have them. No model.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

from secretary import undo
from secretary.pipeline import calendar_book
from secretary.pipeline.calendar_book import CalendarError
from secretary.store import repo

USUAL = 30  # minutes, for an event made in this app that has a time
NEVER = -1
LONGEST = 28 * 24 * 60
MORNING, EVENING = time(9, 0), time(21, 0)
LATE = timedelta(minutes=15)  # "at that time" may still come this much later


@dataclass(frozen=True)
class Due:
    key: str
    title: str
    place: str
    start: datetime
    timed: bool


def check(minutes: int) -> int:
    if minutes != NEVER and not 0 <= minutes <= LONGEST:
        raise CalendarError("A reminder can come at most 4 weeks before.")
    return minutes


def rings_at(start: datetime, timed: bool, minutes: int) -> datetime:
    """`start` in the owner's own time zone."""
    return (start if timed else datetime.combine(start.date(), MORNING, start.tzinfo)) - timedelta(minutes=minutes)


def _is_now(start: datetime, timed: bool, minutes: int, now: datetime) -> bool:
    at = rings_at(start, timed, minutes)
    last = max(start, at + LATE) if timed else datetime.combine(start.date(), EVENING, start.tzinfo)
    return at <= now <= last


def due_now(conn: sqlite3.Connection, *, now: datetime) -> list[Due]:
    """What the owner is to be reminded of at this moment. `now` is in his time zone. The caller drops what was sent."""
    chosen = {int(r[0]): int(r[1]) for r in conn.execute("SELECT id, remind_min FROM calendar_event WHERE remind_min IS NOT NULL")}
    ahead = timedelta(minutes=max([USUAL, *chosen.values()])) + timedelta(days=1)
    out: list[Due] = []
    for o in calendar_book.expand(conn, start=now - LATE, end=now + ahead):
        minutes = chosen.get(o.event_id)
        if minutes is None:
            minutes = USUAL if o.calendar == calendar_book.OWN and not o.all_day else NEVER
        if minutes == NEVER or not _is_now(o.start, not o.all_day, minutes, now):
            continue
        key = f"event:{o.event_id}:{o.start.isoformat()}" + (f":{chosen[o.event_id]}" if o.event_id in chosen else "")
        out.append(Due(key, "An event in your calendar" if o.suspicious else o.title, "" if o.suspicious else o.place, o.start, not o.all_day))
    for r in conn.execute("SELECT i.id, i.title, i.due_at, i.time_known, x.remind_min FROM item i JOIN item_extra x ON x.item_id = i.id "
                          "WHERE i.status = 'active' AND i.suspicious = 0 AND x.remind_min >= 0 AND i.due_at >= ? ORDER BY i.due_at",
                          (repo.utc_iso(now - timedelta(days=1)),)):
        at, timed = datetime.fromisoformat(r["due_at"]).astimezone(now.tzinfo), bool(r["time_known"])
        if _is_now(at, timed, int(r["remind_min"]), now):
            out.append(Due(f"event:item{r['id']}:{at.isoformat()}:{r['remind_min']}", r["title"], "", at, timed))
    return out


def of_item(conn: sqlite3.Connection, item_id: int) -> int:
    r = conn.execute("SELECT remind_min FROM item_extra WHERE item_id = ?", (item_id,)).fetchone()
    return NEVER if r is None or r[0] is None else int(r[0])


def of_event(ev: dict[str, Any]) -> int:
    if ev.get("remind_min") is not None:
        return int(ev["remind_min"])
    return USUAL if ev["source_id"] is None and not ev["all_day"] else NEVER


def set_item(conn: sqlite3.Connection, item_id: int, minutes: int, *, now: datetime) -> int | None:
    """Returns the undo id, or None when it was like that already."""
    if of_item(conn, item_id) == check(minutes):
        return None
    tr = undo.begin(conn, "item_edit", {"item_id": item_id})
    conn.execute("INSERT OR IGNORE INTO item_extra(item_id) VALUES (?)", (item_id,))
    conn.execute("UPDATE item_extra SET remind_min = ? WHERE item_id = ?", (minutes, item_id))
    repo.audit(conn, "owner", "item_text_fix", {"item_id": item_id, "fields": ["reminder"]}, now=now)
    conn.commit()
    return undo.finish(tr, conn, now=now)


def ring_then(conn: sqlite3.Connection, item_id: int) -> None:
    """A reminder the owner just made himself: it comes at the time he gave, or that morning."""
    conn.execute("INSERT OR IGNORE INTO item_extra(item_id) VALUES (?)", (item_id,))
    conn.execute("UPDATE item_extra SET remind_min = 0 WHERE item_id = ?", (item_id,))
    conn.commit()


def words(minutes: int, *, zh: bool = False) -> str:
    """"1 hour before" for a number of minutes."""
    if minutes == NEVER:
        return "唔使提" if zh else "no reminder"
    if minutes == 0:
        return "到時" if zh else "at that time"
    for size, one, many, han in ((10080, "week", "weeks", "個星期"), (1440, "day", "days", "日"), (60, "hour", "hours", "個鐘"), (1, "minute", "minutes", "分鐘")):
        if minutes % size == 0:
            n = minutes // size
            return f"{n} {han}前" if zh else f"{n} {one if n == 1 else many} before"
    raise AssertionError(minutes)
