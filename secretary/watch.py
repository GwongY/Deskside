"""Watches: a read-only check of one page on a schedule, with a message when the answer changes.

"watch eStudent for a seat in COMP1011 every 30 minutes" makes an approval card (chat/service.py). Once approved, a
row in `watch` holds the page, the question, how often and until when (7 days unless the owner says otherwise).

Each run reads the page with the same browser agent and limits as a chat read: it may open pages and links on the
site's own hosts, it never types a password, and it never presses Add, Confirm, Submit, Pay or any step that needs a
card. A step that would need the owner ends that run; the answer says where it stopped. Nothing is ever registered,
bought or sent by a watch: the owner acts on the message.

Who runs it: the Discord bot when it is running (it sends the message), otherwise the dashboard (the answer shows in
Ask with "what are you watching" and in the activity log). Pure helpers here; the browser run is the chat service's.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from secretary.store import repo

MIN_EVERY, MAX_EVERY, DEFAULT_EVERY = 15, 1440, 30
DEFAULT_DAYS, MAX_DAYS = 7, 30
MAX_ACTIVE = 5
_VOLATILE = re.compile(r"\(\d+(?:\.\d+)? ?s\)|\b\d+(?:\.\d+)? ?s\b|\b\d{1,2}:\d{2}(?::\d{2})?\b|Done \(\d+ steps?\)\.?")


@dataclass(frozen=True)
class Watch:
    id: int
    site_name: str
    start_url: str
    goal: str
    every_min: int
    until_at: datetime
    last_run: datetime | None
    last_hash: str | None
    last_text: str | None
    runs: int


def _dt(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v).astimezone(timezone.utc) if v else None


def _row(r: sqlite3.Row) -> Watch:
    return Watch(id=int(r["id"]), site_name=r["site_name"], start_url=r["start_url"], goal=r["goal"],
                 every_min=int(r["every_min"]), until_at=_dt(r["until_at"]), last_run=_dt(r["last_run"]),
                 last_hash=r["last_hash"], last_text=r["last_text"], runs=int(r["runs"]))


def clamp_every(minutes: int | None) -> int:
    return max(MIN_EVERY, min(MAX_EVERY, int(minutes or DEFAULT_EVERY)))


def clamp_days(days: int | None) -> int:
    return max(1, min(MAX_DAYS, int(days or DEFAULT_DAYS)))


def active(conn: sqlite3.Connection) -> list[Watch]:
    return [_row(r) for r in conn.execute("SELECT * FROM watch WHERE status = 'active' ORDER BY id")]


def add(conn: sqlite3.Connection, *, site_name: str, start_url: str, goal: str, every_min: int, days: int,
        now: datetime) -> int:
    if len(active(conn)) >= MAX_ACTIVE:
        raise ValueError(f"You already have {MAX_ACTIVE} watches. Stop one first (\"stop watching #N\").")
    until = now.astimezone(timezone.utc) + timedelta(days=clamp_days(days))
    cur = conn.execute(
        "INSERT INTO watch(created_at, site_name, start_url, goal, every_min, until_at) VALUES (?, ?, ?, ?, ?, ?)",
        (repo.utc_iso(now), site_name[:60], start_url[:500], goal[:300], clamp_every(every_min), repo.utc_iso(until)))
    conn.commit()
    repo.audit(conn, "owner", "watch_added", {"watch_id": cur.lastrowid, "site": site_name[:60],
                                              "every_min": clamp_every(every_min)}, now=now)
    return int(cur.lastrowid)


def stop(conn: sqlite3.Connection, watch_id: int, *, now: datetime) -> bool:
    cur = conn.execute("UPDATE watch SET status = 'stopped' WHERE id = ? AND status = 'active'", (watch_id,))
    conn.commit()
    if cur.rowcount:
        repo.audit(conn, "owner", "watch_stopped", {"watch_id": watch_id}, now=now)
    return bool(cur.rowcount)


def due(conn: sqlite3.Connection, now: datetime) -> list[Watch]:
    """Active watches whose next check is due; watches past their end are ended here."""
    out = []
    utc = now.astimezone(timezone.utc)
    for w in active(conn):
        if utc >= w.until_at:
            conn.execute("UPDATE watch SET status = 'ended' WHERE id = ?", (w.id,))
            conn.commit()
            repo.audit(conn, "agent", "watch_ended", {"watch_id": w.id}, now=now)
            continue
        if w.last_run is None or utc - w.last_run >= timedelta(minutes=w.every_min):
            out.append(w)
    return out


def answer_hash(text: str) -> str:
    """The answer without what changes on every run (timings, clock times), so only a real change counts."""
    core = " ".join(_VOLATILE.sub(" ", text or "").split()).casefold()
    return hashlib.sha256(core.encode("utf-8")).hexdigest()[:24]


def record(conn: sqlite3.Connection, w: Watch, text: str, *, now: datetime) -> bool:
    """Store one run's answer. True when it differs from the last one (the first run counts as news)."""
    h = answer_hash(text)
    changed = h != w.last_hash
    conn.execute("UPDATE watch SET last_run = ?, last_hash = ?, last_text = ?, runs = runs + 1, "
                 "changes = changes + ? WHERE id = ?", (repo.utc_iso(now), h, text[:1500], int(changed), w.id))
    conn.commit()
    if changed:
        repo.audit(conn, "agent", "watch_changed", {"watch_id": w.id, "site": w.site_name, "first": w.runs == 0},
                   now=now)
    return changed


def message(w: Watch, text: str, *, first: bool) -> str:
    head = (f"Watch #{w.id} started on {w.site_name}. Right now:" if first else
            f"Watch #{w.id} on {w.site_name} changed:")
    return f"{head}\n{text[:1200]}\n(I only read the page. Say \"stop watching #{w.id}\" to stop.)"


def run_due(conn: sqlite3.Connection, read: Callable[[Watch], str], *, now: datetime) -> list[tuple[Watch, str, bool]]:
    """Run every due watch once with `read` (the chat service's read-only browser run). Returns the changed ones as
    (watch, answer, first)."""
    out = []
    for w in due(conn, now):
        try:
            text = read(w)
        except Exception as exc:  # noqa: BLE001 - one broken page never stops the others
            text = f"Could not check this time ({type(exc).__name__})."
        if record(conn, w, text, now=now):
            out.append((w, text, w.runs == 0))
    return out


def describe(conn: sqlite3.Connection, tz: Any) -> str:
    ws = active(conn)
    if not ws:
        return "You have no watches. Say, for example, \"watch eStudent for a seat in COMP1011 every 30 minutes\"."
    lines = []
    for w in ws:
        last = (f"last checked {w.last_run.astimezone(tz):%a %H:%M}: {(w.last_text or '').splitlines()[0][:160]}"
                if w.last_run else "not checked yet")
        lines.append(f"- #{w.id} {w.site_name}, every {w.every_min} min until {w.until_at.astimezone(tz):%a %d %b}: "
                     f"{w.goal[:80]} ({last})")
    return "What I'm watching (read only):\n" + "\n".join(lines)


__all__ = ["Watch", "add", "stop", "due", "record", "run_due", "describe", "message", "answer_hash", "active",
           "clamp_every", "clamp_days"]
