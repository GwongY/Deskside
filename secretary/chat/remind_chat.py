"""How "remind me an hour before the dentist" works: a reminder for something that is already in the calendar or on the list.

The local AI only says which thing is meant and how long before, from a numbered list; code looks it up, works out the
time and sets it. It is the owner's own small setting: done at once, and "undo" takes it back.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from secretary.chat.intents import RemindBeforeIntent
from secretary.chat.said_time import said_time
from secretary.llm.client import every_field
from secretary.pipeline import calendar_book, item_care, reminders
from secretary.pipeline.calendar_book import CalendarError
from secretary.prefs import load_proactive_prefs
from secretary.safety.untrusted import UNTRUSTED_RULES, wrap_untrusted
from secretary.store import repo

MAX_LISTED = 40
AHEAD = timedelta(days=60)
_UNIT = {"minutes": 1, "hours": 60, "days": 1440, "weeks": 10080}


class RemindAsk(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=every_field)
    wants: Literal["a reminder before a thing in the list", "no reminder for a thing in the list", "something else"]
    number: int = Field(ge=0, le=MAX_LISTED)
    how_many: int = Field(ge=0, le=1000)
    unit: Literal["minutes", "hours", "days", "weeks", "not said"]


_SYSTEM = (
    "A person has a numbered list of coming events and tasks. Read one message from them.\n"
    "wants: 'a reminder before a thing in the list' when they ask to be reminded, told, warned or pinged some time before a thing that is "
    "in the list, or at the moment it starts. 'no reminder for a thing in the list' when they no longer want to be reminded of it. "
    "'something else' for everything else: a new task or event that is not in the list, a question, moving or removing an event, "
    "changing the settings for all reminders.\n"
    "number: the number of the thing they mean, 0 when none fits. A thing with another name is not it.\n"
    "how_many and unit: how long before. 'an hour before' is 1 hours, 'half an hour' is 30 minutes, 'the day before' is 1 days, "
    "'when it starts' is 0 minutes. unit is 'not said' when they give no length.\n"
) + UNTRUSTED_RULES


def _listed(conn: sqlite3.Connection, now: datetime) -> list[dict[str, Any]]:
    out, seen = [], set()
    for o in calendar_book.expand(conn, start=now, end=now + AHEAD):
        if not o.suspicious and o.event_id not in seen:  # a repeating event once: the reminder is for every time
            seen.add(o.event_id)
            out.append({"event": o.event_id, "title": o.title, "start": o.start, "timed": not o.all_day})
    rows, _ = item_care.one_each(conn, repo.items_due_between(conn, now, now + AHEAD), tz=now.tzinfo)
    out += [{"item": int(r["id"]), "title": r["title"], "start": datetime.fromisoformat(r["due_at"]).astimezone(now.tzinfo),
             "timed": bool(r["time_known"])} for r in rows]
    return sorted(out, key=lambda x: x["start"])[:MAX_LISTED]


def understand(llm: Any, text: str, listed: list[dict[str, Any]], *, now: datetime) -> RemindAsk:
    lines = "\n".join(f"{n}. {x['title']} | {x['start']:%A %d %B}" + (f", {x['start']:%H:%M}" if x["timed"] else "") for n, x in enumerate(listed, 1))
    user = f"Today is {now:%A %d %B}.\n\nThe list:\n" + wrap_untrusted(lines, "list") + f"\n\nThe message: {text[:400]}"
    return llm.complete_json(system=_SYSTEM, user=user, schema=RemindAsk, step="remind_before", private=True, max_tokens=90)


def pick(conn: sqlite3.Connection, llm: Any, text: str, *, zh: bool, now: datetime) -> RemindBeforeIntent | None:
    """What to set when the message is about a reminder for a thing in the list, else None. `now` is local."""
    got = pick_all(conn, llm, text, zh=zh, now=now)
    return got[0] if got else None


def _said(text: str) -> set[str]:
    out: set[str] = set()
    for w in re.findall(r"[a-z0-9]{2,}|[㐀-鿿]{2,}", text.casefold()):
        out |= {w[i:i + 2] for i in range(len(w) - 1)} if w[0] >= "㐀" else {w}
    return out


def _fits(x: dict[str, Any], said: set[str], text: str, now: datetime) -> set[str]:
    """The owner's words that are about this one: in its name, or its day and time as he may say them."""
    start, away = x["start"], (x["start"].date() - now.date()).days
    day = "一二三四五六日"[start.weekday()]
    near = {0: "today tonight 今日 今晚 今朝", 1: "tomorrow 聽日 聽晚 聽朝", 2: "後日"}.get(away, "")
    names = f"{x['title']} {start:%A %a %d %B %b %Y} {start.day} 星期{day} 禮拜{day} 週{day} {start.month}月{start.day}日 {near}"
    got = said & _said(names)
    clock = said_time(text)
    return got | {"the time"} if clock and x["timed"] and clock == start.time().replace(second=0, microsecond=0) else got


def pick_all(conn: sqlite3.Connection, llm: Any, text: str, *, zh: bool, now: datetime) -> list[RemindBeforeIntent]:
    """The thing the model chose, then every other thing in the list the owner's words fit just as well (two dentists)."""
    listed = _listed(conn, now)
    if not listed:
        return []
    try:
        ask = understand(llm, text, listed, now=now)
    except Exception:  # noqa: BLE001 - the message goes the usual way
        return []
    if ask.wants == "something else" or not 0 < ask.number <= len(listed):
        return []
    hit, off = listed[ask.number - 1], ask.wants.startswith("no reminder")
    said = _said(text)
    fit = _fits(hit, said, text, now)
    also = [x for x in listed if x is not hit and _said(x["title"]) & fit and _fits(x, said, text, now) >= fit]

    def as_intent(x: dict[str, Any]) -> RemindBeforeIntent:
        if not off and ask.unit == "not said":
            minutes = reminders.USUAL if x["timed"] else 1440
        else:
            minutes = reminders.NEVER if off else min(ask.how_many * _UNIT.get(ask.unit, 1), reminders.LONGEST)
        return RemindBeforeIntent(event_id=x.get("event"), item_id=x.get("item"), minutes=minutes, title=x["title"][:200],
                                  start=x["start"].isoformat(), timed=x["timed"], zh=zh)

    return [as_intent(x) for x in [hit, *also]]


def apply(conn: sqlite3.Connection, want: RemindBeforeIntent, *, now: datetime) -> str:
    """Set it and say when it will ring."""
    minutes, name, zh, off = want.minutes, want.title, want.zh, want.minutes == reminders.NEVER
    at = reminders.rings_at(datetime.fromisoformat(want.start).astimezone(now.tzinfo), want.timed, max(minutes, 0))
    if not off and at + reminders.LATE < now:
        return (f"「{name}」之前{reminders.words(minutes, zh=True)}已經過咗，所以我冇設定。" if zh else
                f"{reminders.words(minutes)[:1].upper()}{reminders.words(minutes)[1:]} {name} has already passed, so I set nothing.")
    try:
        if want.event_id is not None:
            calendar_book.apply_change(conn, "remind", event_id=want.event_id, remind=reminders.check(minutes), now=now,
                                       tz=now.tzinfo if isinstance(now.tzinfo, ZoneInfo) else None)
        else:
            reminders.set_item(conn, want.item_id or 0, minutes, now=now)
    except CalendarError as exc:
        return str(exc)
    if off:
        return f"好，我唔會再提你「{name}」。" if zh else f"OK. I will not remind you of {name}."
    when = f"{at.month}月{at.day}日 {at:%H:%M}" if zh else f"{at:%a} {at.day} {at:%b} at {at:%H:%M}"
    said = (f"好，我會喺 {when} 提你「{name}」（{reminders.words(minutes, zh=True)}）。" if zh else
            f"OK. I will remind you of {name} on {when}, {reminders.words(minutes)}.")
    prefs = load_proactive_prefs(conn)
    if not prefs.event_enabled or not prefs.enabled:
        said += " 不過你而家熄咗日曆提醒，要喺設定開返先會提。" if zh else " Calendar reminders are turned off in Settings, so turn them on for this to work."
    return said
