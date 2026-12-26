"""The owner's calendar: events typed here, imported from an .ics file, or read from a private calendar link.

Everything is stored in SQLite on this PC. Reading a calendar never writes back to it. An event the owner changed or
removed here stays that way when the same calendar is read again (`edited`, `hidden`). Titles and places come from other
people's files, so text that reads like an order to an AI is marked `suspicious` and never shown to a model.

Repeats are worked out in the event's own time zone (`expand`), so 09:00 stays 09:00 when clocks change.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rrulestr

from secretary.safety.untrusted import detect_injection
from secretary.store import repo
from secretary.textutil import normalize_for_grounding

MAX_BYTES = 5_000_000
MAX_EVENTS = 5_000
MAX_OCCURRENCES = 1_500  # of one event, in the asked period
OWN = "My calendar"  # the name of the events made in this app
DAY_START, DAY_END = time(9, 0), time(21, 0)  # new times are suggested inside this
# Outlook writes Windows names for time zones. The ones people here are likely to meet; others use this PC's zone.
_WINDOWS_ZONES = {
    "china standard time": "Asia/Hong_Kong", "singapore standard time": "Asia/Singapore", "taipei standard time": "Asia/Taipei",
    "tokyo standard time": "Asia/Tokyo", "korea standard time": "Asia/Seoul", "gmt standard time": "Europe/London",
    "w. europe standard time": "Europe/Berlin", "romance standard time": "Europe/Paris", "eastern standard time": "America/New_York",
    "central standard time": "America/Chicago", "pacific standard time": "America/Los_Angeles",
    "aus eastern standard time": "Australia/Sydney", "india standard time": "Asia/Kolkata", "utc": "UTC",
}


class CalendarError(ValueError):
    """A plain sentence for the owner."""


@dataclass(frozen=True)
class Occurrence:
    event_id: int
    title: str
    start: datetime
    end: datetime
    all_day: bool
    place: str
    calendar: str  # "My calendar" or the name of the one it was read from
    repeats: bool
    busy: bool
    suspicious: bool


# ---------------------------------------------------------------- reading an .ics file

def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _plain(value: str, limit: int) -> str:
    text = re.sub(r"\\([\\;,nN])", lambda m: " " if m.group(1) in "nN" else m.group(1), value)
    return " ".join(text.split())[:limit]


def _zone(name: str, default: ZoneInfo) -> ZoneInfo:
    name = name.strip().strip('"')
    try:
        return ZoneInfo(_WINDOWS_ZONES.get(name.casefold(), name)) if name else default
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return default


def _when(params: str, value: str, default: ZoneInfo) -> tuple[datetime, bool, ZoneInfo] | None:
    """(time, all day, zone) of one DTSTART-like value, or None when it cannot be read."""
    value = value.strip()
    tzid = re.search(r"TZID=([^;:]+)", params, re.I)
    zone = _zone(tzid.group(1), default) if tzid else default
    try:
        if re.fullmatch(r"\d{8}", value):
            return datetime.strptime(value, "%Y%m%d").replace(tzinfo=default), True, default
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(default), False, default
        return datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=zone), False, zone
    except ValueError:
        return None


_DURATION_RE = re.compile(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:\d+S)?)?$")


def _duration(value: str) -> timedelta | None:
    m = _DURATION_RE.match(value.strip().lstrip("+"))
    if m is None:
        return None
    w, d, h, mi = (int(x or 0) for x in m.groups())
    return timedelta(weeks=w, days=d, hours=h, minutes=mi) or None


def parse_ics(data: bytes, *, tz: ZoneInfo) -> tuple[str, list[dict[str, Any]]]:
    """(calendar name, events) of an .ics file from Google, Apple, Outlook or anything else. Raises CalendarError."""
    if not data:
        raise CalendarError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise CalendarError("The calendar file is larger than 5 MB.")
    text = data.decode("utf-8-sig", errors="replace")
    if "BEGIN:VCALENDAR" not in text:
        raise CalendarError("That is not a calendar file. Export your calendar as .ics and choose that file.")
    name, events = "", []
    cur: list[tuple[str, str, str]] | None = None
    depth = 0  # an alarm inside an event has its own lines
    for line in _unfold(text):
        up = line.strip().upper()
        if up == "BEGIN:VEVENT":
            cur, depth = [], 0
        elif up == "END:VEVENT" and cur is not None:
            ev = _event(cur, tz)
            if ev is not None:
                events.append(ev)
                if len(events) > MAX_EVENTS:
                    raise CalendarError("That calendar has more than 5,000 events. Export a shorter period.")
            cur = None
        elif cur is not None and up.startswith("BEGIN:"):
            depth += 1
        elif cur is not None and up.startswith("END:"):
            depth -= 1
        elif ":" in line:
            head, value = line.split(":", 1)
            key, _, params = head.partition(";")
            if cur is not None and depth == 0:
                cur.append((key.strip().upper(), params, value))
            elif cur is None and key.strip().upper() == "X-WR-CALNAME" and not name:
                name = _plain(value, 80)
    return name, events


def _event(lines: list[tuple[str, str, str]], tz: ZoneInfo) -> dict[str, Any] | None:
    first: dict[str, tuple[str, str]] = {}
    exdates: list[str] = []
    for key, params, value in lines:
        if key == "EXDATE":
            exdates += [w[0].isoformat() for v in value.split(",") if (w := _when(params, v, tz)) is not None]
        first.setdefault(key, (params, value))
    if "DTSTART" not in first or first.get("STATUS", ("", ""))[1].strip().upper() == "CANCELLED" and "RECURRENCE-ID" not in first:
        return None
    start = _when(*first["DTSTART"], tz)
    if start is None:
        return None
    begin, all_day, zone = start
    end = _when(*first["DTEND"], tz) if "DTEND" in first else None
    length = (end[0] - begin) if end is not None else _duration(first.get("DURATION", ("", ""))[1])
    if length is None or length <= timedelta(0):
        length = timedelta(days=1) if all_day else timedelta(hours=1)
    rid = _when(*first["RECURRENCE-ID"], tz) if "RECURRENCE-ID" in first else None
    title = _plain(first.get("SUMMARY", ("", ""))[1], 200) or "(no title)"
    place = _plain(first.get("LOCATION", ("", ""))[1], 200)
    notes = _plain(first.get("DESCRIPTION", ("", ""))[1], 1000)
    uid = first.get("UID", ("", ""))[1].strip()[:300] or f"{title}|{begin.isoformat()}"
    return {
        "uid": uid, "recur_of": rid[0].isoformat() if rid else "", "title": title, "start_at": begin.isoformat(),
        "end_at": (begin + length).isoformat(), "all_day": all_day, "tz": str(zone), "rrule": first.get("RRULE", ("", ""))[1].strip()[:300],
        "exdates": exdates, "place": place, "notes": notes,
        "busy": first.get("TRANSP", ("", ""))[1].strip().upper() != "TRANSPARENT" and not all_day,
        "cancelled": first.get("STATUS", ("", ""))[1].strip().upper() == "CANCELLED",
        "suspicious": bool(detect_injection(f"{title}\n{place}\n{notes}")),
    }


# ---------------------------------------------------------------- storing

_COLS = ("title", "start_at", "end_at", "all_day", "tz", "rrule", "exdates", "place", "notes", "busy", "cancelled", "suspicious")


def _values(ev: dict[str, Any]) -> list[Any]:
    return [json.dumps(ev[c]) if c == "exdates" else int(ev[c]) if isinstance(ev[c], bool) else ev[c] for c in _COLS]


def save_feed(conn: sqlite3.Connection, source_id: int, events: list[dict[str, Any]], *, now: datetime) -> dict[str, int]:
    """Make the stored copy of one calendar match `events`. What the owner changed or removed here is left alone."""
    have = {(r["uid"], r["recur_of"]): r for r in conn.execute(
        "SELECT * FROM calendar_event WHERE source_id = ?", (source_id,))}
    seen: set[tuple[str, str]] = set()
    added = changed = 0
    ts = repo.utc_iso(now)
    for ev in events:
        key = (ev["uid"], ev["recur_of"])
        if key in seen:
            continue
        seen.add(key)
        row = have.get(key)
        if row is None:
            conn.execute(f"INSERT INTO calendar_event(source_id, uid, recur_of, {', '.join(_COLS)}, created_at, updated_at) "
                         f"VALUES (?, ?, ?, {', '.join('?' * len(_COLS))}, ?, ?)", (source_id, *key, *_values(ev), ts, ts))
            added += 1
        elif not row["edited"] and not row["hidden"] and [row[c] for c in _COLS] != _values(ev):
            changed += 1
            conn.execute(f"UPDATE calendar_event SET {', '.join(c + ' = ?' for c in _COLS)}, updated_at = ? WHERE id = ?",
                         (*_values(ev), ts, row["id"]))
    gone = [r["id"] for k, r in have.items() if k not in seen and not r["edited"]]
    conn.executemany("DELETE FROM calendar_event WHERE id = ?", [(i,) for i in gone])
    conn.execute("UPDATE calendar_source SET last_sync_at = ?, last_error = NULL WHERE id = ?", (ts, source_id))
    conn.commit()
    if added or changed or gone:
        repo.mark_study_plan_stale(conn, now=now)
    return {"events": len(seen), "added": added, "changed": changed, "removed": len(gone)}


def import_file(conn: sqlite3.Connection, data: bytes, *, file_name: str, tz: ZoneInfo, now: datetime) -> dict[str, Any]:
    """Import an exported .ics. The same calendar imported again is brought up to date, never doubled."""
    name, events = parse_ics(data, tz=tz)
    if not events:
        raise CalendarError("That calendar file has no events in it.")
    name = name or re.sub(r"\.ics$", "", " ".join(file_name.split()), flags=re.I)[:80] or "Imported calendar"
    row = conn.execute("SELECT id FROM calendar_source WHERE kind = 'file' AND name = ?", (name,)).fetchone()
    sid = int(row["id"]) if row else add_source(conn, name=name, kind="file", now=now)
    counts = save_feed(conn, sid, events, now=now)
    repo.audit(conn, "owner", "calendar_import", {"source_id": sid, **counts}, now=now)
    return {"source_id": sid, "name": name, **counts}


def add_source(conn: sqlite3.Connection, *, name: str, kind: str, now: datetime) -> int:
    cur = conn.execute("INSERT INTO calendar_source(name, kind, created_at) VALUES (?, ?, ?)", (name[:80], kind, repo.utc_iso(now)))
    conn.commit()
    return int(cur.lastrowid)


def sources(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(
        "SELECT s.id, s.name, s.kind, s.last_sync_at, s.last_error, "
        "(SELECT COUNT(*) FROM calendar_event e WHERE e.source_id = s.id AND e.hidden = 0) AS events "
        "FROM calendar_source s ORDER BY s.id")]


def remove_source(conn: sqlite3.Connection, source_id: int, *, now: datetime) -> bool:
    n = conn.execute("DELETE FROM calendar_source WHERE id = ?", (source_id,)).rowcount
    conn.execute("DELETE FROM calendar_event WHERE source_id = ?", (source_id,))
    conn.commit()
    if n:
        repo.audit(conn, "owner", "calendar_source_removed", {"source_id": source_id}, now=now)
        repo.mark_study_plan_stale(conn, now=now)
    return bool(n)


# ---------------------------------------------------------------- the owner's own changes

REPEATS = {"": "", "daily": "FREQ=DAILY", "weekly": "FREQ=WEEKLY", "monthly": "FREQ=MONTHLY", "yearly": "FREQ=YEARLY"}


def check_fields(*, title: str, start: datetime, end: datetime | None, all_day: bool = False, place: str = "", notes: str = "",
                 repeat: str = "") -> dict[str, Any]:
    title = " ".join((title or "").split())[:200]
    if not title:
        raise CalendarError("Give the event a name.")
    if start.tzinfo is None:
        raise CalendarError("Give the event a day and a time.")
    if repeat not in REPEATS:
        raise CalendarError("An event can repeat every day, week, month or year.")
    if all_day:
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
        end = max(end or start, start).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)  # `end` is the last day
    end = end or start + timedelta(hours=1)
    if end <= start:
        raise CalendarError("The event ends before it starts.")
    if end - start > timedelta(days=366):
        raise CalendarError("An event can last at most one year.")
    return {"title": title, "start_at": start.isoformat(), "end_at": end.isoformat(), "all_day": bool(all_day), "tz": str(start.tzinfo),
            "rrule": REPEATS[repeat], "exdates": [], "place": " ".join((place or "").split())[:200], "notes": (notes or "").strip()[:1000],
            "busy": not all_day, "cancelled": False, "suspicious": False}


def add_event(conn: sqlite3.Connection, fields: dict[str, Any], *, now: datetime) -> int:
    ts = repo.utc_iso(now)
    cur = conn.execute(f"INSERT INTO calendar_event(source_id, uid, recur_of, {', '.join(_COLS)}, edited, created_at, updated_at) "
                       f"VALUES (NULL, '', '', {', '.join('?' * len(_COLS))}, 1, ?, ?)", (*_values(fields), ts, ts))
    conn.commit()
    return int(cur.lastrowid)


def get(conn: sqlite3.Connection, event_id: int) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM calendar_event WHERE id = ? AND hidden = 0", (event_id,)).fetchone()
    return dict(r) if r else None


def _skip_day(conn: sqlite3.Connection, ev: dict[str, Any], on: date, now: datetime) -> None:
    begin = datetime.fromisoformat(ev["start_at"]).astimezone(ZoneInfo(ev["tz"]))
    out = [*json.loads(ev["exdates"] or "[]"), datetime.combine(on, begin.timetz().replace(tzinfo=None), begin.tzinfo).isoformat()]
    conn.execute("UPDATE calendar_event SET exdates = ?, edited = 1, updated_at = ? WHERE id = ?", (json.dumps(out), repo.utc_iso(now), ev["id"]))
    conn.commit()


def change_event(conn: sqlite3.Connection, event_id: int, fields: dict[str, Any], *, now: datetime, only_on: date | None = None) -> int:
    """Change an event, or with `only_on` just that day of a repeating one (which becomes an event of its own)."""
    ev = get(conn, event_id)
    if ev is None:
        raise CalendarError("That event is no longer in the calendar.")
    if only_on is not None and ev["rrule"]:
        _skip_day(conn, ev, only_on, now)
        return add_event(conn, {**fields, "rrule": ""}, now=now)
    keep = {} if fields["rrule"] else {"exdates": []}
    if fields["rrule"] and ev["rrule"].startswith(fields["rrule"]):
        fields = {**fields, "rrule": ev["rrule"], "exdates": json.loads(ev["exdates"] or "[]")}  # keep "until" and days
    conn.execute(f"UPDATE calendar_event SET {', '.join(c + ' = ?' for c in _COLS)}, edited = 1, updated_at = ? WHERE id = ?",
                 (*_values({**fields, **keep}), repo.utc_iso(now), event_id))
    conn.commit()
    return event_id


def remove_event(conn: sqlite3.Connection, event_id: int, *, now: datetime, only_on: date | None = None) -> None:
    """Take an event (or one day of a repeating one) off the calendar. It is hidden, so Undo can bring it back."""
    ev = get(conn, event_id)
    if ev is None:
        raise CalendarError("That event is no longer in the calendar.")
    if only_on is not None and ev["rrule"]:
        _skip_day(conn, ev, only_on, now)
        return
    conn.execute("UPDATE calendar_event SET hidden = 1, updated_at = ? WHERE id = ?", (repo.utc_iso(now), event_id))
    conn.commit()


def snapshot(conn: sqlite3.Connection, ids: list[int]) -> dict[str, Any]:
    """The rows as they are now (None when there is none), for Undo."""
    rows = {int(r["id"]): dict(r) for r in conn.execute(
        f"SELECT * FROM calendar_event WHERE id IN ({','.join('?' * len(ids))})", ids)}
    return {"rows": {str(i): rows.get(i) for i in ids}}


def restore(conn: sqlite3.Connection, state: dict[str, Any]) -> None:
    for i, row in state["rows"].items():
        conn.execute("DELETE FROM calendar_event WHERE id = ?", (int(i),))
        if row is not None:
            conn.execute(f"INSERT INTO calendar_event({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


def apply_change(conn: sqlite3.Connection, action: str, *, event_id: int | None = None, fields: dict[str, Any] | None = None,
                 only_on: date | None = None, now: datetime) -> int:
    """One change by the owner (from the page, or a card they approved), with audit and Undo. Returns the event's id."""
    from secretary import undo

    new_id = int(conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM calendar_event").fetchone()[0])
    ids = sorted({i for i in (event_id, new_id) if i is not None})
    before = snapshot(conn, ids)
    if action == "add":
        done = add_event(conn, fields or {}, now=now)
    elif event_id is None:
        raise CalendarError("I don't know which event you mean.")
    elif action == "remove":
        remove_event(conn, event_id, now=now, only_on=only_on)
        done = event_id
    else:
        done = change_event(conn, event_id, fields or {}, now=now, only_on=only_on)
    repo.audit(conn, "owner", "calendar_change", {"action": action, "event_id": done}, now=now)
    undo.finish(undo.Tracker("calendar_change", {"ids": ids}, before), conn, now=now)
    repo.mark_study_plan_stale(conn, now=now)
    return done


# ---------------------------------------------------------------- looking at it

def _starts(ev: dict[str, Any], start: datetime, end: datetime) -> list[datetime]:
    begin = datetime.fromisoformat(ev["start_at"]).astimezone(ZoneInfo(ev["tz"]))
    rule = (ev["rrule"] or "").upper()
    if not rule or re.search(r"FREQ=(?:SECONDLY|MINUTELY|HOURLY)", rule):
        return [begin]
    length = datetime.fromisoformat(ev["end_at"]) - datetime.fromisoformat(ev["start_at"])
    wall = begin.replace(tzinfo=None)

    def local_until(m: re.Match[str]) -> str:  # the rule runs on wall-clock time, so its last day must too
        w = _when("", m.group(1), begin.tzinfo)  # type: ignore[arg-type]
        return "UNTIL=" + (w[0].replace(hour=23, minute=59) if w and w[1] else w[0] if w else wall).strftime("%Y%m%dT%H%M%S")

    try:
        found = rrulestr(re.sub(r"UNTIL=([0-9TZ]+)", local_until, rule), dtstart=wall)
        first = (start.astimezone(begin.tzinfo) - length).replace(tzinfo=None)
        last = end.astimezone(begin.tzinfo).replace(tzinfo=None)
        out = []
        for t in found.xafter(first, count=MAX_OCCURRENCES, inc=True):
            if t > last:
                break
            out.append(t.replace(tzinfo=begin.tzinfo))
    except (ValueError, TypeError, OverflowError):
        return [begin]
    skip = {datetime.fromisoformat(x).astimezone(timezone.utc) for x in json.loads(ev["exdates"] or "[]")}
    return [t for t in out if t.astimezone(timezone.utc) not in skip]


def expand(conn: sqlite3.Connection, *, start: datetime, end: datetime) -> list[Occurrence]:
    """Every event that touches [start, end), repeats included, in order."""
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT e.*, s.name AS calendar FROM calendar_event e LEFT JOIN calendar_source s ON s.id = e.source_id")]
    except sqlite3.OperationalError:  # a database from before this table, opened read-only
        return []
    moved = {(r["source_id"], r["uid"], datetime.fromisoformat(r["recur_of"]).astimezone(timezone.utc)) for r in rows if r["recur_of"]}
    out: list[Occurrence] = []
    for r in rows:
        if r["hidden"] or r["cancelled"]:
            continue
        length = datetime.fromisoformat(r["end_at"]) - datetime.fromisoformat(r["start_at"])
        for t in _starts(r, start, end):
            if r["rrule"] and (r["source_id"], r["uid"], t.astimezone(timezone.utc)) in moved:
                continue  # this day was moved or cancelled in the calendar it came from
            if t + length > start and t < end:
                out.append(Occurrence(int(r["id"]), r["title"], t.astimezone(start.tzinfo), (t + length).astimezone(start.tzinfo),
                                      bool(r["all_day"]), r["place"] or "", r["calendar"] or OWN, bool(r["rrule"]),
                                      bool(r["busy"]), bool(r["suspicious"])))
    return sorted(out, key=lambda o: (o.start, o.end, o.title))


def busy_slots(conn: sqlite3.Connection, *, start: datetime, end: datetime) -> list[tuple[datetime, datetime, str]]:
    return [(o.start, o.end, o.title) for o in expand(conn, start=start, end=end) if o.busy]


# ---------------------------------------------------------------- clashes and free times

@dataclass(frozen=True)
class Entry:
    """Anything with a start and an end: a calendar event, a class, or an event found in mail."""
    title: str
    start: datetime
    end: datetime
    event_id: int | None = None
    item_id: int | None = None
    suspicious: bool = False


def entries(conn: sqlite3.Connection, *, start: datetime, end: datetime) -> list[Entry]:
    from secretary.pipeline import study_flow

    out = [Entry(o.title, o.start, o.end, event_id=o.event_id, suspicious=o.suspicious)
           for o in expand(conn, start=start, end=end) if o.busy]
    out += [Entry(label, s, e) for s, e, label in study_flow.class_slots(conn, start=start, end=end)]
    for r in repo.items_due_between(conn, start, end):
        if r["type"] == "event" and r["time_known"]:
            at = datetime.fromisoformat(r["due_at"]).astimezone(start.tzinfo)
            out.append(Entry(r["title"], at, at + timedelta(hours=1), item_id=int(r["id"])))
    return sorted(out, key=lambda x: (x.start, x.end))


def _same(a: Entry, b: Entry) -> bool:
    """One thing listed twice (in two calendars, or in a mail and the calendar) is not a clash."""
    x, y = (normalize_for_grounding(t.title).casefold() for t in (a, b))
    return a.start == b.start and (x == y or (min(len(x), len(y)) >= 6 and (x in y or y in x)))


def clashes(conn: sqlite3.Connection, *, now: datetime, tz: ZoneInfo, days: int = 14) -> list[tuple[Entry, Entry]]:
    local = now.astimezone(tz)
    rows = [e for e in entries(conn, start=local, end=local + timedelta(days=days)) if e.end > local]
    out = []
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if b.start >= a.end:
                break
            if not _same(a, b):
                out.append((a, b))
    return out[:20]


def free_times(conn: sqlite3.Connection, *, length: timedelta, after: datetime, tz: ZoneInfo, count: int = 3, days: int = 7,
               a_day: int = 2) -> list[datetime]:
    """The next free starts long enough for `length`, between 09:00 and 21:00, on the half hour, at most `a_day` a day."""
    local = after.astimezone(tz)
    taken = [(e.start, e.end) for e in entries(conn, start=local, end=local + timedelta(days=days + 1))]
    out: list[datetime] = []
    for d in range(days + 1):
        day, found = local.date() + timedelta(days=d), 0
        at, last = datetime.combine(day, DAY_START, tz), datetime.combine(day, DAY_END, tz)
        while at + length <= last and found < a_day and len(out) < count:
            hit = max((e for s, e in taken if s < at + length and e > at), default=None)
            if at < local:
                at += timedelta(minutes=30)
            elif hit is None:
                out.append(at)
                found += 1
                at += max(length, timedelta(hours=2 if a_day == 2 else 1))
            else:
                at = hit + timedelta(minutes=(-hit.minute) % 30)
    return out


def way_out(conn: sqlite3.Connection, a: Entry, b: Entry, *, now: datetime, tz: ZoneInfo) -> tuple[Entry, list[datetime]]:
    """For a clash: the event to move (one in the calendar, the later one first) and up to three free times near its own."""
    move = b if b.event_id is not None else a
    if move.event_id is None:
        return move, []
    day = datetime.combine(move.start.astimezone(tz).date(), DAY_START, tz)
    near = sorted(free_times(conn, length=move.end - move.start, after=max(now, day), tz=tz, count=60, a_day=20), key=lambda t: abs(t - move.start))
    return move, sorted(near[:3])
