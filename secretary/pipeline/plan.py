"""Workload planner: analyzes deadlines, timetable busy slots, crunch clusters, and study blocks."""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

_WEEKDAY_MAP = {
    "MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6,
}


def _unfold_ics_lines(raw_text: str) -> list[str]:
    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    for ln in lines:
        if ln.startswith((" ", "\t")) and out:
            out[-1] += ln[1:]
        else:
            out.append(ln)
    return out


def _parse_ics_dt(value: str, tz: ZoneInfo) -> tuple[datetime | None, bool]:
    v = value.strip()
    if re.fullmatch(r"\d{8}", v):
        d = datetime.strptime(v, "%Y%m%d").date()
        return datetime(d.year, d.month, d.day, tzinfo=tz), False
    if re.fullmatch(r"\d{8}T\d{6}Z", v):
        dt = datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return dt.astimezone(tz), True
    if re.fullmatch(r"\d{8}T\d{6}", v):
        dt = datetime.strptime(v, "%Y%m%dT%H%M%S").replace(tzinfo=tz)
        return dt, True
    return None, False


def parse_timetable_ics(
    ics_bytes: bytes,
    *,
    start_dt: datetime,
    days: int = 14,
) -> list[tuple[datetime, datetime, str]]:
    """Expand single and weekly recurring VEVENT class slots into [(start, end, summary), ...]."""
    if not ics_bytes:
        return []
    tz = start_dt.tzinfo if isinstance(start_dt.tzinfo, ZoneInfo) else ZoneInfo("Asia/Hong_Kong")
    end_dt = start_dt + timedelta(days=days)
    raw = ics_bytes.decode("utf-8", errors="replace")

    events: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    for line in _unfold_ics_lines(raw):
        st = line.strip()
        if st == "BEGIN:VEVENT":
            cur = {}
            continue
        if st == "END:VEVENT":
            if cur:
                events.append(cur)
            cur = None
            continue
        if cur is None or ":" not in line:
            continue
        k_part, val = line.split(":", 1)
        prop = k_part.split(";", 1)[0].strip().upper()
        if prop in ("SUMMARY", "DTSTART", "DTEND", "RRULE"):
            cur[prop] = val.strip()

    slots: list[tuple[datetime, datetime, str]] = []
    for ev in events:
        if "DTSTART" not in ev:
            continue
        dt_start, timed = _parse_ics_dt(ev["DTSTART"], tz)
        if dt_start is None:
            continue
        dt_end, _ = _parse_ics_dt(ev.get("DTEND", ""), tz) if ev.get("DTEND") else (None, False)
        duration = (dt_end - dt_start) if (dt_end and dt_end > dt_start) else (
            timedelta(hours=1) if timed else timedelta(days=1)
        )
        summary = ev.get("SUMMARY", "Class")
        rrule = ev.get("RRULE", "")

        if "FREQ=WEEKLY" in rrule.upper():
            byday_m = re.search(r"BYDAY=([A-Z,]+)", rrule.upper())
            until_m = re.search(r"UNTIL=([0-9TZ]+)", rrule.upper())
            until_dt = _parse_ics_dt(until_m.group(1), tz)[0] if until_m else end_dt
            cap_end = min(end_dt, until_dt or end_dt)
            wanted_weekdays = (
                {_WEEKDAY_MAP[d] for d in byday_m.group(1).split(",") if d in _WEEKDAY_MAP}
                if byday_m
                else {dt_start.weekday()}
            )
            scan_day = max(start_dt.date(), dt_start.date())
            last_day = cap_end.date()
            while scan_day <= last_day:
                if scan_day.weekday() in wanted_weekdays:
                    occ_start = datetime(
                        scan_day.year, scan_day.month, scan_day.day,
                        dt_start.hour, dt_start.minute, dt_start.second, tzinfo=tz,
                    )
                    occ_end = occ_start + duration
                    if occ_start >= dt_start and occ_end > start_dt and occ_start <= end_dt:
                        slots.append((occ_start, occ_end, summary))
                scan_day += timedelta(days=1)
        else:
            occ_end = dt_start + duration
            if occ_end > start_dt and dt_start <= end_dt:
                slots.append((dt_start, occ_end, summary))

    slots.sort(key=lambda s: s[0])
    return slots


def detect_crunch_clusters(
    items: list[dict[str, Any]], *, window_hours: float = 72.0
) -> list[dict[str, Any]]:
    """Identify 72-hour crunch clusters containing >= 2 deadlines."""
    sorted_items = sorted((it for it in items if it.get("due_at") is not None), key=lambda x: x["due_at"])
    clusters: list[dict[str, Any]] = []
    i = 0
    n = len(sorted_items)
    while i < n:
        anchor = sorted_items[i]["due_at"]
        window_end = anchor + timedelta(hours=window_hours)
        j = i
        group = []
        while j < n and sorted_items[j]["due_at"] <= window_end:
            group.append(sorted_items[j])
            j += 1
        if len(group) >= 2:
            clusters.append({
                "window_start": anchor,
                "window_end": group[-1]["due_at"],
                "count": len(group),
                "titles": [str(g["title"]) for g in group],
            })
            i = j
        else:
            i += 1
    return clusters


def _overlaps(a_start: datetime, a_end: datetime, busy: list[tuple[datetime, datetime]]) -> bool:
    return any(a_start < b_end and a_end > b_start for b_start, b_end in busy)


def _pick_study_slot(
    due: datetime,
    *,
    start_dt: datetime,
    duration_hours: int,
    busy: list[tuple[datetime, datetime]],
) -> datetime:
    """Find a non-overlapping 2h study slot before `due`, avoiding classes and existing blocks."""
    dur = timedelta(hours=duration_hours)
    candidate_hours = (14, 16, 10, 19, 8)
    for days_before in (1, 2, 3, 0):
        day_base = (due - timedelta(days=days_before)).replace(minute=0, second=0, microsecond=0)
        for hr in candidate_hours:
            cand_start = day_base.replace(hour=hr)
            cand_end = cand_start + dur
            if cand_start < start_dt or cand_end > due:
                continue
            if not _overlaps(cand_start, cand_end, busy):
                return cand_start
    fallback = (due - timedelta(days=1)).replace(hour=14, minute=0, second=0, microsecond=0)
    return fallback


def export_study_blocks_ics(blocks: list[dict[str, Any]], *, now: datetime) -> bytes:
    """Export suggested study blocks as a single T2-approved RFC 5545 .ics bundle."""
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Campus Secretary Agent//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    for b in blocks:
        s_dt = b["block_start"].astimezone(timezone.utc)
        e_dt = (b["block_start"] + timedelta(hours=int(b.get("duration_hours", 2)))).astimezone(timezone.utc)
        from secretary.pipeline.actions import _ics_text

        course = f"[{b['course']}] " if b.get("course") else ""
        summary = _ics_text(f"{course}{b['title']}"[:200])  # RFC 5545 escaping: a title can't add properties
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:study-{uuid.uuid4().hex[:12]}@campus-secretary.local",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{s_dt:%Y%m%dT%H%M%SZ}",
            f"DTEND:{e_dt:%Y%m%dT%H%M%SZ}",
            f"SUMMARY:{summary}",
            "END:VEVENT",
        ])
    lines.append("END:VCALENDAR")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def compute_workload_plan(
    items: list[dict[str, Any]],
    *,
    start_dt: datetime,
    days: int = 7,
    busy_slots: list[tuple[datetime, datetime, str]] | None = None,
) -> dict[str, Any]:
    """Compute workload level, crunch clusters, clashes, and non-overlapping prep blocks."""
    end_dt = start_dt + timedelta(days=days)

    # Filter deadlines within window
    active_items = []
    for item in items:
        due = item.get("due_at")
        if due and start_dt <= due <= end_dt:
            active_items.append(item)

    active_items.sort(key=lambda x: x["due_at"])
    count = len(active_items)

    # Determine load level
    if count >= 4:
        load_level = "heavy"
    elif count >= 2:
        load_level = "moderate"
    elif count == 1:
        load_level = "light"
    else:
        load_level = "clear"

    # Clash detection: any two deadlines within 36 hours of each other
    clashes: list[str] = []
    for i in range(len(active_items)):
        for j in range(i + 1, len(active_items)):
            a = active_items[i]
            b = active_items[j]
            diff_hours = abs((a["due_at"] - b["due_at"]).total_seconds()) / 3600.0
            if diff_hours <= 36.0:
                a_time = a["due_at"].strftime("%d %b %H:%M")
                b_time = b["due_at"].strftime("%d %b %H:%M")
                clashes.append(
                    f"Clash: '{a['title']}' ({a_time}) and '{b['title']}' ({b_time}) are within {int(diff_hours)} hours."
                )

    crunch_clusters = detect_crunch_clusters(active_items, window_hours=72.0)

    occupied: list[tuple[datetime, datetime]] = [(s, e) for s, e, _ in (busy_slots or [])]
    suggested_blocks: list[dict[str, Any]] = []
    for item in active_items:
        due = item["due_at"]
        if busy_slots is None and not occupied:
            prep_time = due - timedelta(days=1)
            block_start = prep_time.replace(hour=14, minute=0, second=0, microsecond=0)
            if _overlaps(block_start, block_start + timedelta(hours=2), occupied):
                block_start = _pick_study_slot(due, start_dt=start_dt, duration_hours=2, busy=occupied)
        else:
            block_start = _pick_study_slot(due, start_dt=start_dt, duration_hours=2, busy=occupied)
        occupied.append((block_start, block_start + timedelta(hours=2)))
        suggested_blocks.append({
            "title": f"Prep: {item['title']}",
            "course": item.get("course"),
            "target_deadline": item["title"],
            "block_start": block_start,
            "duration_hours": 2,
        })

    return {
        "start_date": start_dt,
        "end_date": end_dt,
        "items_count": count,
        "load_level": load_level,
        "clashes": clashes,
        "crunch_clusters": crunch_clusters,
        "suggested_blocks": suggested_blocks,
    }
