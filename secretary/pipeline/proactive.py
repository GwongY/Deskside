"""Proactive messages: code decides when and what, never the model.

Rules:
- Every number, title and date comes from SQLite; the model is never called.
- Messages only inform; they never modify a plan, list or calendar.
- One combined daily limit (default 2, range 0..5), quiet hours (default 22:00..08:00),
  paused state, and owner-chatting quiet window apply across all kinds together.
- Each message has a stable key recorded in `proactive_sent` only after delivery
  (Discord accepted it, or Home displayed it). Rows older than 90 days are purged.
- Untrusted titles are defanged for Discord (no links, no @mentions, no markdown injection)
  and kept as single-line plain text for Dashboard Home (rendered via textContent only).
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from secretary.bot import messages
from secretary.config import Settings
from secretary.pipeline import calendar_book
from secretary.pipeline.deadlines import is_hk_public_holiday
from secretary.pipeline.study_plan import (
    SLOT,
    Task,
    _Grid,
    effective_due,
    estimate_effort,
    latest_end_for,
    round_up_to_slot,
)
from secretary.prefs import (
    ProactivePrefs,
    StudyPrefs,
    is_quiet_hours,
    load_interests,
    load_proactive_prefs,
    load_study_prefs,
)
from secretary.store import repo

SENT_KEEP_DAYS = 90
UPDATES_LOOKBACK = timedelta(days=7)
GAP_MIN_MINUTES = 60
GAP_LOOKAHEAD = timedelta(hours=2)
HOME_CACHE_SETTING = "proactive_home_today"
OPEN_APP = messages.OPEN_APP

OPT_OUT_TEXT: dict[str, str] = {
    "start": 'To turn this off, say "stop telling me when to start".',
    "gap": 'To turn this off, say "stop telling me about free gaps".',
    "missed": 'To turn this off, say "stop telling me about missed blocks".',
    "updates": 'To turn this off, say "stop telling me about new grades or documents".',
}
OPT_OUT_TEXT["clash"] = 'To turn this off, say "stop telling me about clashes".'
DEFAULT_OPT_OUT = 'To turn these off, say "stop proactive messages".'


@dataclass(frozen=True)
class ProactiveMessage:
    key: str
    kind: str
    text: str              # Discord text (defanged, includes opt-out line)
    plain_text: str        # Dashboard Home text (plain text, rendered via textContent)
    title: str = ""
    item_id: int | None = None
    minimal_count: int = 1
    source: str = "proactive"

    def as_home_dict(self, *, sent_at: str) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "title": self.title,
            "text": self.plain_text,
            "item_id": self.item_id,
            "sent_at": sent_at,
        }


@dataclass(frozen=True)
class StartCandidate:
    task: Task
    latest_end: datetime
    free_total_hours: float
    free_if_wait_hours: float

    @property
    def remaining_hours(self) -> float:
        return max(self.task.effort_hours - self.task.done_hours, 0.0)


@dataclass(frozen=True)
class PlannedBlockRef:
    block_id: int
    item_id: int
    title: str
    course: str | None
    start: datetime
    end: datetime
    status: str

    @property
    def minutes(self) -> int:
        return max(0, int(round((self.end - self.start).total_seconds() / 60)))


# Extension point: other sources (e.g. health reminders) may register a callable here.
# A source receives (conn, settings, now) and returns zero or one ProactiveMessage.
# The scheduler applies the same pause, quiet-hours, daily-limit, dedupe and minimal rules.
ProactiveSource = Callable[[sqlite3.Connection, Settings, datetime], ProactiveMessage | None]
EXTRA_SOURCES: list[ProactiveSource] = []


def register_source(source: ProactiveSource) -> None:
    """Register an additional proactive message source (e.g. future health checks)."""
    if source not in EXTRA_SOURCES:
        EXTRA_SOURCES.append(source)


# ---------- text helpers ----------

def _plain_one_line(text: str, limit: int = 120) -> str:
    cleaned = " ".join(str(text or "").split())
    return cleaned[:limit] + ("…" if len(cleaned) > limit else "")


def _defang(text: str, limit: int = 120) -> str:
    return messages._plain_defanged(_plain_one_line(text, limit))


def _opt_out(kind: str) -> str:
    return OPT_OUT_TEXT.get(kind, DEFAULT_OPT_OUT)


def _fmt_hours(h: float) -> str:
    rounded = round(h, 1)
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.1f}"


def _fmt_due(dt: datetime, tz: ZoneInfo) -> str:
    local = dt.astimezone(tz)
    return local.strftime("%a %d %b %H:%M")


def format_minimal_message(msg: ProactiveMessage) -> ProactiveMessage:
    """Counts-only version for `discord_detail=minimal`: no titles, no courses."""
    text = f"{messages.build_minimal_alert(msg.kind, msg.minimal_count)}\n{_opt_out(msg.kind)}"
    return ProactiveMessage(
        key=msg.key,
        kind=msg.kind,
        text=text,
        plain_text=msg.plain_text,
        title="",
        item_id=None,
        minimal_count=msg.minimal_count,
        source=msg.source,
    )


# ---------- pure scheduling / free-hours helper ----------

def free_study_hours(
    start: datetime,
    end: datetime,
    busy: list[tuple[datetime, datetime]] | tuple[tuple[datetime, datetime], ...],
    prefs: StudyPrefs,
    *,
    is_holiday: Callable[[date], bool] | None = None,
) -> float:
    """Total free study hours inside [start, end), using the study planner's own grid rules.

    Respects `study_days`, `window_start..window_end`, `max_hours_per_day`, `gap_minutes`,
    timetable busy slots, and Hong Kong public holidays when `prefs.skip_public_holidays` is True.
    """
    if start >= end:
        return 0.0
    grid = _Grid(start=start, horizon_end=end, prefs=prefs, is_holiday=is_holiday)
    for a, b in busy:
        grid.block_out(a, b, prefs.gap_minutes)
    per_day: dict[date, int] = {}
    for slot_start in grid.free:
        d = slot_start.date()
        per_day[d] = per_day.get(d, 0) + 30
    total_min = sum(min(mins, grid.cap_min) for mins in per_day.values())
    return round(total_min / 60.0, 2)


# ---------- 1. Time to start ----------

def time_to_start_candidates(
    tasks: list[Task],
    *,
    busy: list[tuple[datetime, datetime]] | tuple[tuple[datetime, datetime], ...],
    prefs: StudyPrefs,
    now: datetime,
    blocked_item_ids: set[int] | frozenset[int] = frozenset(),
    is_holiday: Callable[[date], bool] | None = None,
) -> list[StartCandidate]:
    """Open deadlines with clear due times whose work exceeds free hours if starting after tomorrow,
    and that have no study block and no recorded progress yet."""
    tz = now.tzinfo
    local_now = now.astimezone(tz)
    now_slot = round_up_to_slot(local_now)
    later_start = datetime.combine(local_now.date() + timedelta(days=2), time(0, 0), tzinfo=tz)
    out: list[StartCandidate] = []
    for task in tasks:
        if not task.time_known:
            continue
        if task.item_id in blocked_item_ids:
            continue
        if task.done_hours > 0:
            continue
        due = effective_due(task).astimezone(tz)
        if due <= local_now:
            continue
        remaining = max(task.effort_hours - task.done_hours, 0.0)
        if remaining <= 0:
            continue
        latest_end = latest_end_for(task, prefs).astimezone(tz)
        free_wait = free_study_hours(later_start, latest_end, busy, prefs, is_holiday=is_holiday)
        if remaining > free_wait:
            free_total = free_study_hours(now_slot, latest_end, busy, prefs, is_holiday=is_holiday)
            out.append(StartCandidate(
                task=task,
                latest_end=latest_end,
                free_total_hours=free_total,
                free_if_wait_hours=free_wait,
            ))
    out.sort(key=lambda c: (effective_due(c.task), -c.remaining_hours, c.task.item_id))
    return out


def check_time_to_start(
    tasks: list[Task],
    *,
    busy: list[tuple[datetime, datetime]] | tuple[tuple[datetime, datetime], ...],
    prefs: StudyPrefs,
    now: datetime,
    sent_keys: set[str] | frozenset[str] = frozenset(),
    blocked_item_ids: set[int] | frozenset[int] = frozenset(),
    is_holiday: Callable[[date], bool] | None = None,
) -> ProactiveMessage | None:
    """Return zero or one 'time to start' message for the most urgent unstarted deadline."""
    tz = now.tzinfo
    for cand in time_to_start_candidates(
        tasks, busy=busy, prefs=prefs, now=now, blocked_item_ids=blocked_item_ids, is_holiday=is_holiday
    ):
        key = f"start:{cand.task.item_id}"
        if key in sent_keys:
            continue
        t = cand.task
        course_plain = f" ({_plain_one_line(t.course, 30)})" if t.course else ""
        course_disc = f" ({_defang(t.course, 30)})" if t.course else ""
        due_str = _fmt_due(t.due_at, tz)
        est = _fmt_hours(cand.remaining_hours)
        free_tot = _fmt_hours(cand.free_total_hours)
        free_wait = _fmt_hours(cand.free_if_wait_hours)
        opt = _opt_out("start")
        plain = (
            f"Time to start: {_plain_one_line(t.title)}{course_plain} — due {due_str}. "
            f"Estimated work: about {est} h (estimate). Free study time left: {free_tot} h "
            f"({free_wait} h if you start after tomorrow). {opt}"
        )
        disc = (
            f"⏰ **Time to start** · #{t.item_id}\n"
            f"**{_defang(t.title)}**{course_disc}\n"
            f"Due {due_str} · about {est} h (estimate) · {free_tot} h free study time left "
            f"({free_wait} h if you start after tomorrow).\n{opt}"
        )
        return ProactiveMessage(
            key=key,
            kind="start",
            text=disc,
            plain_text=plain,
            title="Time to start",
            item_id=t.item_id,
            minimal_count=1,
        )
    return None


# ---------- 2. A gap today ----------

def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda pair: (pair[0], pair[1]))
    merged = [ordered[0]]
    for s, e in ordered[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _today_gaps(
    today_slots: list[tuple[datetime, datetime]] | tuple[tuple[datetime, datetime], ...],
    *,
    prefs: StudyPrefs,
    now: datetime,
) -> list[tuple[datetime, datetime]]:
    tz = now.tzinfo
    local_now = now.astimezone(tz)
    d = local_now.date()
    if d.weekday() not in prefs.study_days:
        return []
    w_start = datetime.combine(d, prefs.window_start, tzinfo=tz)
    w_end = datetime.combine(d, prefs.window_end, tzinfo=tz)
    if w_start >= w_end:
        return []
    clipped = []
    for s, e in today_slots:
        sa, ea = s.astimezone(tz), e.astimezone(tz)
        if ea <= w_start or sa >= w_end:
            continue
        clipped.append((max(sa, w_start), min(ea, w_end)))
    if not clipped:
        return []
    merged = _merge_intervals(clipped)
    gaps: list[tuple[datetime, datetime]] = []
    cursor = w_start
    for s, e in merged:
        if s > cursor:
            gaps.append((cursor, s))
        cursor = max(cursor, e)
    if cursor < w_end:
        gaps.append((cursor, w_end))
    lookahead_end = local_now + GAP_LOOKAHEAD
    min_delta = timedelta(minutes=GAP_MIN_MINUTES)
    return [
        (gs, ge)
        for gs, ge in gaps
        if local_now <= gs <= lookahead_end and (ge - gs) >= min_delta
    ]


def check_gap_today(
    today_slots: list[tuple[datetime, datetime]] | tuple[tuple[datetime, datetime], ...],
    *,
    has_timetable: bool,
    prefs: StudyPrefs,
    now: datetime,
    planned_blocks: list[PlannedBlockRef] | tuple[PlannedBlockRef, ...] = (),
    start_items: list[StartCandidate] | tuple[StartCandidate, ...] = (),
    sent_keys: set[str] | frozenset[str] = frozenset(),
    is_holiday: Callable[[date], bool] | None = None,
) -> ProactiveMessage | None:
    """Return zero or one message for a free gap >= 60 min starting in the next 2 hours today.

    Never sends without an uploaded timetable.
    """
    if not has_timetable or not today_slots:
        return None
    tz = now.tzinfo
    local_now = now.astimezone(tz)
    if prefs.skip_public_holidays and is_holiday is not None and is_holiday(local_now.date()):
        return None
    active_blocks = [b for b in planned_blocks if b.status in ("planned", "stale") and b.minutes > 0]
    active_blocks.sort(key=lambda b: (b.start.astimezone(tz).date() != local_now.date(), b.start, b.block_id))

    for gs, ge in _today_gaps(today_slots, prefs=prefs, now=now):
        key = f"gap:{gs.strftime('%Y-%m-%dT%H:%M')}"
        if key in sent_keys:
            continue
        gap_min = int((ge - gs).total_seconds() // 60)
        fitting_block = next((b for b in active_blocks if b.minutes <= gap_min), None)
        fitting_start = next((c for c in start_items if prefs.min_block_minutes <= gap_min), None)
        if fitting_block is None and fitting_start is None:
            continue
        opt = _opt_out("gap")
        if fitting_block is not None:
            course_plain = f" ({_plain_one_line(fitting_block.course, 30)})" if fitting_block.course else ""
            course_disc = f" ({_defang(fitting_block.course, 30)})" if fitting_block.course else ""
            fit_plain = f"that fits your {fitting_block.minutes}-min planned block for {_plain_one_line(fitting_block.title)}{course_plain}."
            fit_disc = f"That fits your {fitting_block.minutes}-min planned block for **{_defang(fitting_block.title)}**{course_disc}."
            item_id = fitting_block.item_id
        else:
            assert fitting_start is not None
            t = fitting_start.task
            course_plain = f" ({_plain_one_line(t.course, 30)})" if t.course else ""
            course_disc = f" ({_defang(t.course, 30)})" if t.course else ""
            fit_plain = f"a good slot to start {_plain_one_line(t.title)}{course_plain} (about {_fmt_hours(fitting_start.remaining_hours)} h estimate)."
            fit_disc = f"A good slot to start **{_defang(t.title)}**{course_disc} (about {_fmt_hours(fitting_start.remaining_hours)} h estimate)."
            item_id = t.item_id
        plain = f"Free gap today: {gs:%H:%M}–{ge:%H:%M} ({gap_min} min) — {fit_plain} {opt}"
        disc = f"🕳 **Free gap today**: {gs:%H:%M}–{ge:%H:%M} ({gap_min} min)\n{fit_disc}\n{opt}"
        return ProactiveMessage(
            key=key,
            kind="gap",
            text=disc,
            plain_text=plain,
            title="Free gap today",
            item_id=item_id,
            minimal_count=1,
        )
    return None


# ---------- 3. A block was missed ----------

def check_missed_blocks(
    yesterday_blocks: list[PlannedBlockRef] | tuple[PlannedBlockRef, ...],
    *,
    now: datetime,
    sent_keys: set[str] | frozenset[str] = frozenset(),
) -> ProactiveMessage | None:
    """Return zero or one message if yesterday had planned blocks neither done nor skipped."""
    tz = now.tzinfo
    yesterday = now.astimezone(tz).date() - timedelta(days=1)
    key = f"missed:{yesterday.isoformat()}"
    if key in sent_keys:
        return None
    missed = [
        b for b in yesterday_blocks
        if b.start.astimezone(tz).date() == yesterday and b.status in ("planned", "stale")
    ]
    if not missed:
        return None
    count = len(missed)
    titles_plain = ", ".join(_plain_one_line(b.title, 50) for b in missed[:3])
    titles_disc = ", ".join(_defang(b.title, 50) for b in missed[:3])
    more = f" and {count - 3} more" if count > 3 else ""
    noun = "block" if count == 1 else "blocks"
    opt = _opt_out("missed")
    plain = (
        f"Missed study {noun} yesterday ({yesterday:%a %d %b}): {titles_plain}{more} "
        f"({'was' if count == 1 else 'were'} neither done nor skipped). "
        f'Say "plan my week" if you want to plan again. {opt}'
    )
    disc = (
        f"📋 **Missed study {noun} yesterday** ({yesterday:%a %d %b})\n"
        f"{count} {noun} ({titles_disc}{more}) {'was' if count == 1 else 'were'} neither done nor skipped.\n"
        f'Say "plan my week" if you want to plan again.\n{opt}'
    )
    return ProactiveMessage(
        key=key,
        kind="missed",
        text=disc,
        plain_text=plain,
        title="Missed study block",
        item_id=missed[0].item_id,
        minimal_count=count,
    )


# ---------- 4. New documents or grades (already stored only) ----------

def check_new_updates(
    grades: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    mark_items: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    *,
    now: datetime,
    sent_keys: set[str] | frozenset[str] = frozenset(),
) -> ProactiveMessage | None:
    """Return zero or one message for a newly stored grade or mark item. Reads nothing new."""
    opt = _opt_out("updates")
    for g in grades:
        key = f"grade:{g['site_id']}:{g['course_id']}:{g['assignment_id']}"
        if key in sent_keys:
            continue
        score_txt = ""
        if g.get("score") is not None and g.get("points_possible") is not None:
            score_txt = f": {float(g['score']):g}/{float(g['points_possible']):g}"
        elif g.get("score") is not None:
            score_txt = f": {float(g['score']):g}"
        elif g.get("grade"):
            score_txt = f": {_plain_one_line(str(g['grade']), 20)}"
        course_plain = _plain_one_line(str(g.get("course_name") or ""), 40)
        course_disc = _defang(str(g.get("course_name") or ""), 40)
        title_plain = _plain_one_line(str(g.get("title") or "Assignment"))
        title_disc = _defang(str(g.get("title") or "Assignment"))
        prefix_plain = f"{course_plain} — " if course_plain else ""
        prefix_disc = f"{course_disc} — " if course_disc else ""
        score_disc = _defang(score_txt, 30) if score_txt else ""
        plain = f"New grade: {prefix_plain}{title_plain}{score_txt}. {opt}"
        disc = f"📄 **New grade**\n{prefix_disc}**{title_disc}**{score_disc}\n{opt}"
        return ProactiveMessage(
            key=key,
            kind="updates",
            text=disc,
            plain_text=plain,
            title="New grade",
            minimal_count=1,
        )
    for it in mark_items:
        key = f"update:{it['id']}"
        if key in sent_keys:
            continue
        title_plain = _plain_one_line(str(it.get("title") or "Update"))
        title_disc = _defang(str(it.get("title") or "Update"))
        course_plain = f" ({_plain_one_line(str(it['course']), 30)})" if it.get("course") else ""
        course_disc = f" ({_defang(str(it['course']), 30)})" if it.get("course") else ""
        plain = f"New grade or update: {title_plain}{course_plain}. {opt}"
        disc = f"📄 **New grade or update** · #{it['id']}\n**{title_disc}**{course_disc}\n{opt}"
        return ProactiveMessage(
            key=key,
            kind="updates",
            text=disc,
            plain_text=plain,
            title="New grade or update",
            item_id=int(it["id"]),
            minimal_count=1,
        )
    return None


# ---------- SQLite orchestration ----------

def check_clash(conn: sqlite3.Connection, settings: Settings, now: datetime) -> ProactiveMessage | None:
    """The first calendar clash in the next two weeks that was not told yet, with times that are free instead."""
    sent = repo.proactive_sent_keys(conn)
    for a, b in calendar_book.clashes(conn, now=now, tz=settings.tz):
        key = f"clash:{a.event_id or a.title}:{b.event_id or b.title}:{b.start.isoformat()}"
        if key in sent or a.suspicious or b.suspicious:
            continue
        move, free = calendar_book.way_out(conn, a, b, now=now, tz=settings.tz)

        def text(show: Callable[[str], str]) -> str:
            line = f"{show(a.title)} and {show(b.title)} overlap on {_fmt_due(b.start, settings.tz)}."
            return line + (f" {show(move.title)} could move to {' or '.join(_fmt_due(t, settings.tz) for t in free)}. "
                           'Say "fix the clash" and I will prepare it.' if free else "")

        return ProactiveMessage(key=key, kind="clash", text=f"📅 {text(_defang)}\n{_opt_out('clash')}", plain_text=text(_plain_one_line),
                                title="Two things at the same time")
    return None


def event_reminders(conn: sqlite3.Connection, settings: Settings, *, now: datetime, minimal: bool = False) -> list[ProactiveMessage]:
    """Half an hour before an event the owner made in this app, or when he chose it (pipeline/reminders.py). A calendar
    read from Google, Apple or Outlook reminds them by itself. These are asked for, so they are outside the daily limit
    and the quiet hours."""
    from secretary.pipeline import reminders

    if repo.is_paused(conn) or not load_proactive_prefs(conn).event_enabled:
        return []
    local, sent, out = now.astimezone(settings.tz), repo.proactive_sent_keys(conn), []
    for o in reminders.due_now(conn, now=local):
        if o.key in sent:
            continue
        where = f" ({o.place})" if o.place else ""
        day = "" if o.start.date() == local.date() else f"{o.start:%a} {o.start.day} {o.start:%b}"
        when = " ".join(filter(None, (day, f"{o.start:%H:%M}" if o.timed else ""))) or "Today"
        out.append(ProactiveMessage(key=o.key, kind="event", title="Coming up", plain_text=f"{when} {_plain_one_line(o.title + where)}",
                                    text=messages.build_minimal_alert("event", 1) if minimal else f"\U0001f4c5 {when} {_defang(o.title + where)}"))
    return out


def count_sent_today(conn: sqlite3.Connection, *, now: datetime, tz: ZoneInfo) -> int:
    today = now.astimezone(tz).date()
    count = 0
    for r in repo.proactive_sent_rows(conn):
        if r["kind"] in ("event", "life"):  # reminders the owner expects are outside the daily limit
            continue
        if str(r["key"] or "").startswith("win:"):  # Windows copy never double-counts the daily limit
            continue
        try:
            if datetime.fromisoformat(r["sent_at"]).astimezone(tz).date() == today:
                count += 1
        except ValueError:
            continue
    return count


def record_sent(conn: sqlite3.Connection, *, key: str, kind: str, now: datetime,
                keep_days: int = SENT_KEEP_DAYS) -> bool:
    """Record a delivered proactive message and prune entries older than `keep_days`."""
    inserted = repo.record_proactive_sent(conn, key=key, kind=kind, now=now, commit=False)
    repo.purge_proactive_sent(conn, now=now, keep_days=keep_days, commit=False)
    conn.commit()
    return inserted


def _is_snoozed(row: sqlite3.Row, now: datetime) -> bool:
    raw = row["snoozed_until"] if "snoozed_until" in row.keys() else None
    if not raw:
        return False
    try:
        return datetime.fromisoformat(raw) > now
    except ValueError:
        return False


def is_errand(row: sqlite3.Row) -> bool:
    """A bill, renewal, appointment or parcel needs no hours of work beforehand, unless the owner gave it some."""
    from secretary.pipeline.life import LIFE_KINDS

    return row["life_kind"] in LIFE_KINDS and row["effort_hours"] is None


def _load_deadline_tasks(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> list[Task]:
    interests = load_interests(conn)
    done_hours = repo.item_done_study_hours(conn)
    rows = repo.items_due_between(conn, now, now + timedelta(days=365))
    rows = [r for r in rows if r["type"] == "deadline" and bool(r["time_known"]) and not _is_snoozed(r, now)
            and not is_errand(r)]
    rows = messages.visible(rows, interests)
    tasks: list[Task] = []
    for r in rows:
        est, is_exam = estimate_effort(r["title"], r["weight"])
        effort = float(r["effort_hours"]) if r["effort_hours"] is not None else est
        tasks.append(Task(
            item_id=int(r["id"]),
            title=r["title"],
            course=r["course"],
            due_at=datetime.fromisoformat(r["due_at"]).astimezone(settings.tz),
            time_known=True,
            weight=r["weight"],
            effort_hours=effort,
            done_hours=done_hours.get(int(r["id"]), 0.0),
            is_exam=is_exam,
        ))
    return tasks


def _load_block_refs(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> list[PlannedBlockRef]:
    plan = repo.approved_study_plan(conn)
    if plan is None:
        return []
    interests = load_interests(conn)
    out: list[PlannedBlockRef] = []
    for b in repo.study_blocks(conn, int(plan["id"])):
        item = conn.execute(
            "SELECT status, suspicious, snoozed_until, title, course, evidence_quote FROM item WHERE id = ?",
            (int(b["item_id"]),),
        ).fetchone()
        if item is None or item["status"] != "active" or item["suspicious"] or _is_snoozed(item, now):
            continue
        if not messages.visible([item], interests):
            continue
        out.append(PlannedBlockRef(
            block_id=int(b["id"]),
            item_id=int(b["item_id"]),
            title=b["title"],
            course=b["course"],
            start=datetime.fromisoformat(b["start_at"]).astimezone(settings.tz),
            end=datetime.fromisoformat(b["end_at"]).astimezone(settings.tz),
            status=str(b["status"]),
        ))
    return out


def collect_proactive(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime,
    minimal: bool = False,
    extra_sources: tuple[ProactiveSource, ...] | list[ProactiveSource] = (),
) -> list[ProactiveMessage]:
    """Select proactive messages to send right now, in priority order, obeying all limits.

    Does NOT record anything in `proactive_sent`; the caller records each message only
    after delivery succeeds.
    """
    if repo.is_paused(conn):
        return []
    p_prefs: ProactivePrefs = load_proactive_prefs(conn)
    if not p_prefs.enabled:
        return []
    tz = settings.tz
    local_now = now.astimezone(tz)
    if is_quiet_hours(local_now.time(), p_prefs):
        return []
    remaining = max(0, int(p_prefs.daily_limit) - count_sent_today(conn, now=now, tz=tz))
    if remaining <= 0:
        return []

    sent_keys = repo.proactive_sent_keys(conn)
    study_prefs = load_study_prefs(conn)
    holiday = is_hk_public_holiday if study_prefs.skip_public_holidays else None

    from secretary.pipeline import study_flow

    has_tt = repo.get_timetable(conn) is not None
    # Load timetable across the upcoming horizon when available
    horizon_end = local_now + timedelta(days=365)
    all_tt = study_flow.timetable_slots(conn, start=local_now, end=horizon_end) if has_tt else []
    busy = [(s, e) for s, e, _ in all_tt]

    tasks = _load_deadline_tasks(conn, settings, now=now)
    blocked_ids = repo.item_ids_with_study_block(conn)
    start_cands = time_to_start_candidates(
        tasks, busy=busy, prefs=study_prefs, now=now, blocked_item_ids=blocked_ids, is_holiday=holiday
    )

    day_start = datetime.combine(local_now.date(), time(0, 0), tzinfo=tz)
    day_end = day_start + timedelta(days=1)
    today_slots = (
        [(s, e) for s, e, _ in study_flow.timetable_slots(conn, start=day_start, end=day_end)]
        if has_tt else []
    )
    block_refs = _load_block_refs(conn, settings, now=now)

    selected: list[ProactiveMessage] = []

    def _add(msg: ProactiveMessage | None) -> None:
        if msg is None or msg.key in sent_keys or len(selected) >= remaining:
            return
        if any(m.key == msg.key for m in selected):
            return
        selected.append(format_minimal_message(msg) if minimal else msg)

    if p_prefs.kind_enabled("clash"):
        _add(check_clash(conn, settings, now))
    if p_prefs.kind_enabled("start") and len(selected) < remaining:
        _add(check_time_to_start(
            tasks, busy=busy, prefs=study_prefs, now=now,
            sent_keys=sent_keys, blocked_item_ids=blocked_ids, is_holiday=holiday,
        ))
    if p_prefs.kind_enabled("gap") and len(selected) < remaining:
        _add(check_gap_today(
            today_slots, has_timetable=has_tt, prefs=study_prefs, now=now,
            planned_blocks=block_refs, start_items=start_cands,
            sent_keys=sent_keys, is_holiday=holiday,
        ))
    if p_prefs.kind_enabled("missed") and len(selected) < remaining:
        _add(check_missed_blocks(block_refs, now=now, sent_keys=sent_keys))
    if p_prefs.kind_enabled("updates") and len(selected) < remaining:
        interests = load_interests(conn)
        since = now - UPDATES_LOOKBACK
        grades = [dict(r) for r in repo.recent_grades(conn, since=since)]
        mark_rows = [r for r in repo.recent_mark_items(conn, since=since) if not _is_snoozed(r, now)]
        mark_items = [dict(r) for r in messages.visible(mark_rows, interests)]
        _add(check_new_updates(grades, mark_items, now=now, sent_keys=sent_keys))

    for source in (*EXTRA_SOURCES, *extra_sources):
        if len(selected) >= remaining:
            break
        msg = source(conn, settings, now)
        if msg is not None and p_prefs.kind_enabled(msg.kind):
            _add(msg)

    return selected


def _load_home_cache(conn: sqlite3.Connection, today_iso: str) -> list[dict[str, Any]]:
    raw = repo.get_setting(conn, HOME_CACHE_SETTING, "") or ""
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and data.get("date") == today_iso and isinstance(data.get("items"), list):
            return list(data["items"])
    except ValueError:
        pass
    return []


def _save_home_cache(conn: sqlite3.Connection, today_iso: str, items: list[dict[str, Any]]) -> None:
    repo.set_setting(conn, HOME_CACHE_SETTING, json.dumps({"date": today_iso, "items": items}, ensure_ascii=False))


def home_proactive(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> list[dict[str, Any]]:
    """Proactive messages for Dashboard Home (localhost only).

    Uses the same rules, limits and `proactive_sent` table as Discord so messages shown
    on Home while the bot is off do not repeat later on Discord. Cached for today so
    Home's 60-second refresh keeps showing them.
    """
    if repo.is_paused(conn):
        return []
    p_prefs = load_proactive_prefs(conn)
    if not p_prefs.enabled:
        return []
    local_now = now.astimezone(settings.tz)
    if is_quiet_hours(local_now.time(), p_prefs):
        return []
    today_iso = local_now.date().isoformat()
    cached = [it for it in _load_home_cache(conn, today_iso) if p_prefs.kind_enabled(str(it.get("kind") or ""))]
    new_msgs = collect_proactive(conn, settings, now=now, minimal=False)
    if new_msgs:
        ts = repo.utc_iso(now)
        for msg in new_msgs:
            if record_sent(conn, key=msg.key, kind=msg.kind, now=now):
                cached.append(msg.as_home_dict(sent_at=ts))
        _save_home_cache(conn, today_iso, cached)
    soon = [m.as_home_dict(sent_at=repo.utc_iso(now)) for m in event_reminders(conn, settings, now=now)]  # shown while it is near
    return soon + cached
