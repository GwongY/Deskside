"""Study plan scheduler (docs/STUDY_PLAN_SPEC.md §6).

Pure functions: no database, no clock, no model. The same inputs always give the same plan,
so the plan can be tested exactly and an approval can prove that nothing changed (`inputs_hash`).

Design notes:
- Time is a 30-minute grid. A gap shorter than a slot still blocks the whole slot it touches, so
  a 15-minute gap around a class becomes up to 30 minutes in practice (never less).
- A deadline whose time is unknown (`time_known=False`) is treated as due at 00:00 that day.
- Titles are untrusted text: they are carried for display only and never decide anything here,
  except the deterministic keyword effort estimate, which the owner can override per item.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable

from secretary.prefs import StudyPrefs, term_matches

SLOT = timedelta(minutes=30)
DAY_BEFORE_EXAM_END = time(22, 0)
MAX_PIECES_PER_DAY = 2

# Checked in order; the first row with a matching term wins. English terms match whole words,
# Chinese terms anywhere (prefs.term_matches). "lab report" is before "report" on purpose.
EFFORT_TABLE: tuple[tuple[tuple[str, ...], float, bool], ...] = (
    (("final exam", "final examination", "期末考", "期末試"), 10.0, True),
    (("midterm", "mid-term", "mid term", "test", "中期考", "測驗"), 6.0, True),
    (("lab report", "實驗報告"), 4.0, False),
    (("project", "report", "essay", "proposal", "thesis", "報告", "論文"), 6.0, False),
    (("presentation", "pre", "簡報"), 3.0, False),
    (("assignment", "homework", "problem set", "worksheet", "功課", "作業"), 3.0, False),
    (("quiz", "小測"), 1.5, False),
    (("reading", "閱讀"), 1.0, False),
)
DEFAULT_EFFORT = 2.0
_PERCENT = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


def _round_half(x: float) -> float:
    return max(0.5, math.floor(x * 2 + 0.5) / 2)


def estimate_effort(title: str, weight: str | None = None) -> tuple[float, bool]:
    """(hours, is_exam) from the title keywords and the assessment weight."""
    low = (title or "").casefold()
    hours, is_exam = DEFAULT_EFFORT, False
    for terms, h, exam in EFFORT_TABLE:
        if any(term_matches(t, low) for t in terms):
            hours, is_exam = h, exam
            break
    m = _PERCENT.search(weight or "")
    if m:
        pct = float(m.group(1))
        if 0 < pct <= 100:
            hours *= min(2.0, max(0.75, 0.5 + pct / 40))
    return _round_half(hours), is_exam


@dataclass(frozen=True)
class Task:
    item_id: int
    title: str
    course: str | None
    due_at: datetime          # tz-aware
    time_known: bool = True
    weight: str | None = None
    effort_hours: float = DEFAULT_EFFORT   # already resolved: override, else estimate
    done_hours: float = 0.0
    is_exam: bool = False


@dataclass(frozen=True)
class Block:
    item_id: int
    start: datetime
    end: datetime
    seq: int = 0              # order within its item (1..n); the store assigns calendar uids
    uid: str | None = None    # set only on locked (already approved) blocks

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600


@dataclass(frozen=True)
class PlanResult:
    horizon_start: datetime
    horizon_end: datetime
    blocks: list[Block]                       # locked + new, sorted by start
    shortfalls: list[tuple[int, float]]       # (item_id, hours that did not fit)
    day_load: dict[date, float]               # planned study hours per day
    planned_hours: dict[int, float]           # item_id -> hours in this plan (locked + new)
    clusters: list[dict[str, Any]] = field(default_factory=list)
    inputs_hash: str = ""


def round_up_to_slot(dt: datetime) -> datetime:
    base = dt.replace(second=0, microsecond=0)
    if dt.second or dt.microsecond:
        base += timedelta(minutes=1)
    extra = base.minute % 30
    if extra:
        base += timedelta(minutes=30 - extra)
    return base


def effective_due(task: Task) -> datetime:
    if task.time_known:
        return task.due_at
    return datetime.combine(task.due_at.date(), time(0, 0), tzinfo=task.due_at.tzinfo)


def latest_end_for(task: Task, prefs: StudyPrefs) -> datetime:
    due = effective_due(task)
    if task.is_exam:
        tz = due.tzinfo
        night_before = datetime.combine(due.date() - timedelta(days=1), DAY_BEFORE_EXAM_END, tzinfo=tz)
        return min(night_before, due)
    return due - timedelta(hours=prefs.finish_buffer_hours)


def split_pieces(hours: float, prefs: StudyPrefs) -> list[int]:
    """Remaining hours -> piece lengths in minutes (multiples of 30)."""
    left = int(math.ceil(hours * 2 - 1e-9)) * 30
    out: list[int] = []
    while left > 0:
        piece = min(prefs.block_minutes, left)
        piece = max(piece, prefs.min_block_minutes)
        out.append(piece)
        left -= piece
    return out


def inputs_hash(tasks: list[Task], *, start: datetime, horizon_end: datetime,
                busy: list[tuple[datetime, datetime]], prefs: StudyPrefs,
                locked: list[Block]) -> str:
    def iso(d: datetime) -> str:
        return d.isoformat()

    p = {k: (v.strftime("%H:%M") if isinstance(v, time) else list(v) if isinstance(v, tuple) else v)
         for k, v in vars(prefs).items()}
    doc = {
        "start": iso(start),
        "end": iso(horizon_end),
        "tasks": sorted([t.item_id, iso(t.due_at), t.time_known, round(t.effort_hours, 2),
                         round(t.done_hours, 2), t.is_exam] for t in tasks),
        "busy": sorted([iso(a), iso(b)] for a, b in busy),
        "locked": sorted([b.uid or "", b.item_id, iso(b.start), iso(b.end)] for b in locked),
        "prefs": p,
    }
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class _Grid:
    """Free 30-minute slots per local day, and hours already used per day."""

    def __init__(self, *, start: datetime, horizon_end: datetime, prefs: StudyPrefs,
                 is_holiday: Callable[[date], bool] | None):
        self.prefs = prefs
        self.tz = start.tzinfo
        self.cap_min = int(round(prefs.max_hours_per_day * 60))
        self.days: list[date] = []
        self.free: set[datetime] = set()
        self.used_min: dict[date, int] = {}
        d = start.date()
        while d <= horizon_end.date():
            self.days.append(d)
            self.used_min[d] = 0
            ok = d.weekday() in prefs.study_days and not (
                prefs.skip_public_holidays and is_holiday is not None and is_holiday(d))
            if ok:
                s = datetime.combine(d, prefs.window_start, tzinfo=self.tz)
                e = datetime.combine(d, prefs.window_end, tzinfo=self.tz)
                while s + SLOT <= e:
                    if s >= start and s + SLOT <= horizon_end:
                        self.free.add(s)
                    s += SLOT
            d += timedelta(days=1)

    def block_out(self, a: datetime, b: datetime, gap_min: int) -> None:
        pa, pb = a - timedelta(minutes=gap_min), b + timedelta(minutes=gap_min)
        for s in [s for s in self.free if s < pb and s + SLOT > pa]:
            self.free.discard(s)

    def fits(self, s: datetime, minutes: int, latest_end: datetime) -> bool:
        end = s + timedelta(minutes=minutes)
        if end > latest_end:  # slots exist only inside the study window, so a block never crosses midnight
            return False
        if self.used_min[s.date()] + minutes > self.cap_min:
            return False
        t = s
        while t < end:
            if t not in self.free:
                return False
            t += SLOT
        return True

    def starts_for(self, d: date, minutes: int) -> list[datetime]:
        p = self.prefs
        first = datetime.combine(d, p.window_start, tzinfo=self.tz)
        last = datetime.combine(d, p.window_end, tzinfo=self.tz) - timedelta(minutes=minutes)
        all_starts: list[datetime] = []
        s = first
        while s <= last:
            all_starts.append(s)
            s += SLOT
        if p.prefer == "morning":
            return all_starts
        if p.prefer == "evening":
            return list(reversed(all_starts))
        pivot = datetime.combine(d, time(14, 0), tzinfo=self.tz)
        return [s for s in all_starts if s >= pivot] + list(reversed([s for s in all_starts if s < pivot]))


def build_plan(tasks: list[Task], *, now: datetime, horizon_end: datetime,
               busy: list[tuple[datetime, datetime]], prefs: StudyPrefs,
               locked: list[Block] | tuple[Block, ...] = (),
               is_holiday: Callable[[date], bool] | None = None,
               start: datetime | None = None) -> PlanResult:
    """Place study blocks for `tasks` between `start` (default: `now` rounded up to :00/:30) and
    `horizon_end`, earliest deadline first, working backwards from each deadline."""
    start = start or round_up_to_slot(now)
    locked = list(locked)
    grid = _Grid(start=start, horizon_end=horizon_end, prefs=prefs, is_holiday=is_holiday)
    for a, b in busy:
        grid.block_out(a, b, prefs.gap_minutes)
    planned: dict[int, float] = {}
    for blk in locked:
        grid.block_out(blk.start, blk.end, prefs.gap_minutes)
        if blk.start.date() in grid.used_min:
            grid.used_min[blk.start.date()] += int((blk.end - blk.start).total_seconds() // 60)
        planned[blk.item_id] = planned.get(blk.item_id, 0.0) + blk.hours

    new_blocks: list[Block] = []
    shortfalls: list[tuple[int, float]] = []
    order = sorted(tasks, key=lambda t: (effective_due(t),
                                         -(t.effort_hours - t.done_hours), t.item_id))
    for task in order:
        remaining = task.effort_hours - task.done_hours - planned.get(task.item_id, 0.0)
        if remaining <= 0:
            continue
        pieces = split_pieces(remaining, prefs)
        latest_end = min(latest_end_for(task, prefs), horizon_end)
        days = [d for d in reversed(grid.days)
                if datetime.combine(d, prefs.window_start, tzinfo=grid.tz) < latest_end]
        if not days:
            shortfalls.append((task.item_id, sum(pieces) / 60))
            continue
        limit = min(MAX_PIECES_PER_DAY, math.ceil(len(pieces) / len(days)))
        per_day: dict[date, int] = {}
        placed: list[tuple[datetime, int]] = []
        missing = 0
        queue = list(pieces)
        while queue:
            want = queue.pop(0)
            spot, minutes = None, want
            # full length first (spread, then anywhere); then shorter pieces fill leftover gaps
            for size in range(want, prefs.min_block_minutes - 1, -30):
                spot = _find(grid, days, size, latest_end, per_day, limit)
                if spot is None:
                    spot = _find(grid, days, size, latest_end, per_day, None)
                if spot is not None:
                    minutes = size
                    break
            if spot is None:
                missing += want
                continue
            if minutes < want:
                queue.insert(0, want - minutes)
            per_day[spot.date()] = per_day.get(spot.date(), 0) + 1
            grid.used_min[spot.date()] += minutes
            grid.block_out(spot, spot + timedelta(minutes=minutes), prefs.gap_minutes)
            placed.append((spot, minutes))
        for seq, (s, minutes) in enumerate(sorted(placed), start=1):
            new_blocks.append(Block(item_id=task.item_id, start=s, end=s + timedelta(minutes=minutes), seq=seq))
            planned[task.item_id] = planned.get(task.item_id, 0.0) + minutes / 60
        if missing:
            shortfalls.append((task.item_id, missing / 60))

    blocks = sorted([*locked, *new_blocks], key=lambda b: (b.start, b.item_id, b.seq))
    day_load = {d: 0.0 for d in grid.days}
    for b in blocks:
        if b.start.date() in day_load:
            day_load[b.start.date()] += b.hours

    from secretary.pipeline.plan import detect_crunch_clusters
    clusters = detect_crunch_clusters([{"title": t.title, "due_at": effective_due(t)} for t in tasks])
    return PlanResult(
        horizon_start=start,
        horizon_end=horizon_end,
        blocks=blocks,
        shortfalls=sorted(shortfalls),
        day_load=day_load,
        planned_hours=planned,
        clusters=clusters,
        inputs_hash=inputs_hash(tasks, start=start, horizon_end=horizon_end, busy=busy,
                                prefs=prefs, locked=locked),
    )


def _find(grid: _Grid, days: list[date], minutes: int, latest_end: datetime,
          per_day: dict[date, int], limit: int | None) -> datetime | None:
    for d in days:
        if limit is not None and per_day.get(d, 0) >= limit:
            continue
        for s in grid.starts_for(d, minutes):
            if grid.fits(s, minutes, latest_end):
                return s
    return None


# ---------- calendar file (§7.4) ----------

@dataclass(frozen=True)
class IcsEntry:
    uid: str
    sequence: int
    start: datetime
    end: datetime
    summary: str           # untrusted title text; escaped here
    description: str = ""
    cancelled: bool = False


def fold_ics_line(line: str) -> list[str]:
    """RFC 5545 §3.1: lines longer than 75 octets continue on the next line after one space,
    never splitting a UTF-8 character."""
    out: list[str] = []
    cur, size, limit = "", 0, 75
    for ch in line:
        n = len(ch.encode("utf-8"))
        if size + n > limit:
            out.append(cur)
            cur, size, limit = " ", 1, 75
        cur += ch
        size += n
    out.append(cur)
    return out


def study_plan_ics(entries: list[IcsEntry], *, now: datetime) -> bytes:
    """One calendar file for a whole approved plan. Stable UIDs plus SEQUENCE make re-imports update
    events instead of duplicating them; removed blocks are sent as STATUS:CANCELLED."""
    from secretary.pipeline.actions import _ics_text

    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Campus Secretary Agent//Study plan//EN",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    for e in sorted(entries, key=lambda e: (e.start, e.uid)):
        s = e.start.astimezone(timezone.utc)
        t = e.end.astimezone(timezone.utc)
        lines += [
            "BEGIN:VEVENT",
            f"UID:{e.uid}",
            f"SEQUENCE:{int(e.sequence)}",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{s:%Y%m%dT%H%M%SZ}",
            f"DTEND:{t:%Y%m%dT%H%M%SZ}",
            f"SUMMARY:{_ics_text(e.summary[:200])}",
        ]
        if e.description:
            lines.append(f"DESCRIPTION:{_ics_text(e.description[:400])}")
        if e.cancelled:
            lines += ["STATUS:CANCELLED", "TRANSP:TRANSPARENT"]
        else:
            lines += ["STATUS:CONFIRMED", "TRANSP:OPAQUE",
                      "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Study block", "TRIGGER:-PT10M",
                      "END:VALARM"]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    folded = [part for ln in lines for part in fold_ics_line(ln)]
    return ("\r\n".join(folded) + "\r\n").encode("utf-8")

