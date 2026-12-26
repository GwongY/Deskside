"""Code-only fact fetchers for allowed friend-chat topics.

Never fetches: mail text/senders, calendar event names, private chat, grades, finance,
personal details, notes, files, or other friends' chats.
Excludes `source.kind = 'decoy'` everywhere.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, time, timedelta
from typing import Any

from secretary import prefs
from secretary.friends.models import MAX_WINDOW_DAYS, FreeSlot

DAY_START = time(9, 0)
DAY_END = time(21, 0)
_SLOT_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\s*(?:-|\u2013|to)\s*(\d{2}:\d{2})")


def clamp_date_window(
    start_str: str | None,
    end_str: str | None,
    *,
    today: date,
) -> tuple[date, date]:
    """Clamp requested date range to [today, today + 28 days]."""
    max_day = today + timedelta(days=MAX_WINDOW_DAYS)

    def _parse(s: str | None, fallback: date) -> date:
        if not s:
            return fallback
        try:
            d = date.fromisoformat(s.strip()[:10])
        except ValueError:
            return fallback
        if d < today:
            return today
        if d > max_day:
            return max_day
        return d

    start = _parse(start_str, today)
    end = _parse(end_str, min(start + timedelta(days=6), max_day))
    if end < start:
        end = start
    return start, end


def _merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    ordered = sorted(intervals)
    out = [ordered[0]]
    for s, e in ordered[1:]:
        ps, pe = out[-1]
        if s <= pe:
            out[-1] = (ps, max(pe, e))
        else:
            out.append((s, e))
    return out


def _free_from_busy(busy: list[tuple[int, int]], start_min: int = 9 * 60, end_min: int = 21 * 60) -> list[tuple[int, int]]:
    merged = _merge_intervals([(max(s, start_min), min(e, end_min)) for s, e in busy if e > start_min and s < end_min])
    free: list[tuple[int, int]] = []
    cur = start_min
    for s, e in merged:
        if s > cur:
            free.append((cur, s))
        cur = max(cur, e)
    if cur < end_min:
        free.append((cur, end_min))
    return free


def _fmt_min(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def _parse_hhmm(s: str) -> int:
    hh, mm = s.split(":", 1)
    return int(hh) * 60 + int(mm)


def free_times_slots(
    conn: sqlite3.Connection,
    start_day: date,
    end_day: date,
    *,
    tz: Any,
) -> tuple[bool, list[FreeSlot]]:
    """Return (has_timetable, free_slots) for 09:00-21:00. Never returns labels.

    If there is no timetable stored, returns (False, []) — never 'free all day'.
    """
    from secretary.pipeline import study_flow

    tt = study_flow.timetable_slots(
        conn,
        start=datetime.combine(start_day, time(0, 0), tzinfo=tz),
        end=datetime.combine(end_day, time(23, 59, 59), tzinfo=tz),
    )
    if not tt:
        # Check if any timetable row exists at all
        try:
            cnt = int(conn.execute("SELECT (SELECT COUNT(*) FROM timetable) + (SELECT COUNT(*) FROM calendar_event)").fetchone()[0])
        except sqlite3.OperationalError:
            cnt = 0
        if cnt == 0:
            return False, []

    busy_by_day: dict[str, list[tuple[int, int]]] = {}
    for slot in tt:
        s_dt = slot[0] if isinstance(slot, (tuple, list)) else getattr(slot, "start", None)
        e_dt = slot[1] if isinstance(slot, (tuple, list)) else getattr(slot, "end", None)
        if not isinstance(s_dt, datetime) or not isinstance(e_dt, datetime):
            continue
        s_loc = s_dt.astimezone(tz)
        e_loc = e_dt.astimezone(tz)
        if not (start_day <= s_loc.date() <= end_day):
            continue
        d_key = s_loc.date().isoformat()
        busy_by_day.setdefault(d_key, []).append((s_loc.hour * 60 + s_loc.minute, e_loc.hour * 60 + e_loc.minute))

    # Add active non-suspicious event items (excluding decoy sources)
    rows = conn.execute(
        """SELECT i.due_at, i.time_known
           FROM item i
           JOIN raw_item r ON r.id = i.raw_item_id
           JOIN source s ON s.id = r.source_id
           WHERE i.status = 'active' AND i.suspicious = 0 AND i.type = 'event'
             AND i.due_at IS NOT NULL AND s.kind != 'decoy'"""
    ).fetchall()
    for r in rows:
        try:
            dt = datetime.fromisoformat(str(r["due_at"]).replace("Z", "+00:00")).astimezone(tz)
        except ValueError:
            continue
        if start_day <= dt.date() <= end_day and r["time_known"]:
            s_min = dt.hour * 60 + dt.minute
            busy_by_day.setdefault(dt.date().isoformat(), []).append((s_min, min(s_min + 60, 21 * 60)))

    slots: list[FreeSlot] = []
    cur = start_day
    while cur <= end_day:
        d_key = cur.isoformat()
        for fs, fe in _free_from_busy(busy_by_day.get(d_key, [])):
            if fe - fs >= 30:
                slots.append(FreeSlot(day=d_key, start=_fmt_min(fs), end=_fmt_min(fe)))
        cur += timedelta(days=1)
    return True, slots


def compute_overlap(mine: list[FreeSlot], theirs: list[FreeSlot], *, limit: int = 3) -> list[FreeSlot]:
    """Compute overlapping free ranges in code and return up to `limit` slots."""
    by_day: dict[str, list[tuple[int, int]]] = {}
    for s in theirs:
        by_day.setdefault(s.day, []).append((_parse_hhmm(s.start), _parse_hhmm(s.end)))
    hits: list[FreeSlot] = []
    for m in mine:
        ms, me = _parse_hhmm(m.start), _parse_hhmm(m.end)
        for ts, te in by_day.get(m.day, []):
            os_min = max(ms, ts)
            oe_min = min(me, te)
            if oe_min - os_min >= 30:
                hits.append(FreeSlot(day=m.day, start=_fmt_min(os_min), end=_fmt_min(oe_min)))
                if len(hits) >= limit:
                    return hits
    return hits


def compute_group_overlap(slot_lists: list[list[FreeSlot]], *, limit: int = 3) -> list[FreeSlot]:
    """Compute overlapping free ranges across all group members in code (minimum 30 min)."""
    if not slot_lists or any(not sl for sl in slot_lists):
        return []
    current = list(slot_lists[0])
    for other in slot_lists[1:]:
        by_day: dict[str, list[tuple[int, int]]] = {}
        for s in other:
            by_day.setdefault(s.day, []).append((_parse_hhmm(s.start), _parse_hhmm(s.end)))
        nxt: list[FreeSlot] = []
        for m in current:
            ms, me = _parse_hhmm(m.start), _parse_hhmm(m.end)
            for ts, te in by_day.get(m.day, []):
                os_min = max(ms, ts)
                oe_min = min(me, te)
                if oe_min - os_min >= 30:
                    nxt.append(FreeSlot(day=m.day, start=_fmt_min(os_min), end=_fmt_min(oe_min)))
        if not nxt:
            return []
        current = nxt
    seen: set[tuple[str, str, str]] = set()
    out: list[FreeSlot] = []
    for s in sorted(current, key=lambda x: (x.day, x.start, x.end)):
        key = (s.day, s.start, s.end)
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
        if len(out) >= limit:
            break
    return out


def parse_free_slots_from_facts(facts: list[str]) -> list[FreeSlot]:
    out: list[FreeSlot] = []
    for line in facts:
        for m in _SLOT_RE.finditer(line or ""):
            out.append(FreeSlot(day=m.group(1), start=m.group(2), end=m.group(3)))
    return out


def fetch_topic_facts(
    conn: sqlite3.Connection,
    friend_id: int,
    topic: str,
    *,
    now: datetime,
    tz: Any,
    start_date: str | None = None,
    end_date: str | None = None,
    course: str | None = None,
    relay_text: str = "",
) -> list[str]:
    """Fetch facts for a single topic using code only. `other` has no fetcher."""
    if topic == "other":
        return []
    if topic == "relay":
        return [relay_text.strip()] if relay_text.strip() else []
    if topic == "free_times":
        sd, ed = clamp_date_window(start_date, end_date, today=now.astimezone(tz).date())
        has_tt, slots = free_times_slots(conn, sd, ed, tz=tz)
        if not has_tt:
            return ["Free times unknown: no timetable is stored on this PC."]
        if not slots:
            return [f"No free slots between {sd.isoformat()} and {ed.isoformat()} (09:00-21:00)."]
        return [f"Free {s.day} {s.start}-{s.end}" for s in slots[:20]]
    if topic == "plans":
        rows = conn.execute(
            "SELECT id, title, when_at, status FROM friend_plan WHERE friend_id = ? ORDER BY id DESC LIMIT 10",
            (int(friend_id),),
        ).fetchall()
        return [f"Plan #{r['id']}: {r['title']} ({r['when_at'] or 'no time'}, {r['status']})" for r in rows]
    if topic == "competitions":
        rows = conn.execute(
            """SELECT name, status FROM opportunity
               WHERE status IN ('interested','registered','submitted')
               ORDER BY id DESC LIMIT 10"""
        ).fetchall()
        return [f"Competition: {r['name']} ({r['status']})" for r in rows]
    if topic == "interests":
        keep = prefs.load_interests(conn).keep
        return [f"Interests: {', '.join(keep)}"] if keep else ["No saved interests."]
    if topic == "course_deadlines":
        code = (course or "").strip().upper()
        if not code:
            return ["No course code named in the question."]
        rows = conn.execute(
            """SELECT i.course, i.title, i.due_at, i.time_known
               FROM item i
               JOIN raw_item r ON r.id = i.raw_item_id
               JOIN source s ON s.id = r.source_id
               WHERE i.status = 'active' AND i.suspicious = 0 AND i.type = 'deadline'
                 AND UPPER(COALESCE(i.course, '')) = ? AND s.kind != 'decoy'
               ORDER BY i.due_at IS NULL, i.due_at ASC LIMIT 10""",
            (code,),
        ).fetchall()
        out: list[str] = []
        for r in rows:
            due = "no date"
            if r["due_at"]:
                try:
                    dt = datetime.fromisoformat(str(r["due_at"]).replace("Z", "+00:00")).astimezone(tz)
                    due = dt.strftime("%Y-%m-%d %H:%M") if r["time_known"] else dt.strftime("%Y-%m-%d")
                except ValueError:
                    due = str(r["due_at"])[:16]
            out.append(f"{r['course']}: {r['title']} — {due}")
        return out or [f"No active deadlines found for {code}."]
    if topic == "courses":
        names: list[str] = []
        seen_c: set[str] = set()
        for r in conn.execute(
            """SELECT DISTINCT UPPER(TRIM(i.course)) AS c
               FROM item i
               JOIN raw_item r ON r.id = i.raw_item_id
               JOIN source s ON s.id = r.source_id
               WHERE i.status = 'active' AND i.suspicious = 0 AND s.kind != 'decoy'
                 AND i.course IS NOT NULL AND TRIM(i.course) != ''
               ORDER BY c ASC LIMIT 15"""
        ).fetchall():
            val = str(r["c"]).strip()
            if val and val.casefold() not in seen_c:
                seen_c.add(val.casefold())
                names.append(val)
        try:
            for r in conn.execute(
                "SELECT DISTINCT course_name FROM grade WHERE TRIM(COALESCE(course_name, '')) != '' ORDER BY course_name ASC LIMIT 15"
            ).fetchall():
                val = str(r["course_name"]).strip()
                if val and val.casefold() not in seen_c and len(names) < 15:
                    seen_c.add(val.casefold())
                    names.append(val)
        except sqlite3.OperationalError:
            pass
        return [f"Courses: {', '.join(names)}"] if names else ["No courses recorded yet."]
    if topic == "grades":
        q = (course or "").strip()
        try:
            if q:
                like = f"%{q}%"
                rows = conn.execute(
                    """SELECT course_name, title, score, points_possible, grade
                       FROM grade
                       WHERE UPPER(course_id) LIKE UPPER(?) OR UPPER(course_name) LIKE UPPER(?)
                       ORDER BY fetched_at DESC, id DESC LIMIT 10""",
                    (like, like),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT course_name, title, score, points_possible, grade
                       FROM grade ORDER BY fetched_at DESC, id DESC LIMIT 10"""
                ).fetchall()
        except sqlite3.OperationalError:
            return ["No grades stored yet."]
        out_g: list[str] = []
        for r in rows:
            score_s = "?" if r["score"] is None else str(r["score"])
            pts_s = "?" if r["points_possible"] is None else str(r["points_possible"])
            grd_s = f" ({r['grade']})" if r["grade"] else ""
            out_g.append(f"{r['course_name']}: {r['title']} — {score_s}/{pts_s}{grd_s}")
        return out_g or ([f"No grades found for {q}."] if q else ["No grades stored yet."])
    if topic == "study_plan":
        try:
            now_iso = now.astimezone(tz).isoformat()
            rows = conn.execute(
                """SELECT i.course, i.title, sb.start_at, sb.end_at
                   FROM study_block sb
                   JOIN item i ON i.id = sb.item_id
                   JOIN raw_item r ON r.id = i.raw_item_id
                   JOIN source s ON s.id = r.source_id
                   WHERE sb.status = 'planned' AND i.suspicious = 0 AND s.kind != 'decoy'
                     AND sb.end_at >= ?
                   ORDER BY sb.start_at ASC LIMIT 10""",
                (now_iso,),
            ).fetchall()
        except sqlite3.OperationalError:
            return ["No study plan blocks stored yet."]
        out_sp: list[str] = []
        for r in rows:
            label = f"{r['course']} {r['title']}".strip() if r["course"] else str(r["title"])
            out_sp.append(f"{label}: {str(r['start_at'])[:16]}–{str(r['end_at'])[:16]}")
        return out_sp or ["No upcoming planned study blocks."]
    if topic == "profile":
        from secretary.store import repo

        prof = repo.get_profile(conn)
        safe_keys = ("name", "institution", "department", "programme", "major", "degree_level", "year", "role")
        parts: list[str] = []
        for k in safe_keys:
            val = prof.get(k)
            if val is not None and str(val).strip():
                parts.append(f"{k}: {str(val).strip()[:80]}")
        return parts or ["No basic profile details saved yet."]
    if topic == "notes":
        q = (course or "").strip()
        try:
            if q:
                like = f"%{q}%"
                rows = conn.execute(
                    """SELECT path, heading, text FROM note_chunk
                       WHERE heading LIKE ? OR text LIKE ? OR path LIKE ?
                       ORDER BY id DESC LIMIT 5""",
                    (like, like, like),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT path, heading, text FROM note_chunk ORDER BY id DESC LIMIT 5"
                ).fetchall()
        except sqlite3.OperationalError:
            return ["No indexed notes yet."]
        out_n: list[str] = []
        for r in rows:
            head = str(r["heading"] or r["path"] or "Note").strip()[:60]
            snip = " ".join(str(r["text"] or "").split())[:160]
            out_n.append(f"{head}: {snip}")
        return out_n or ["No matching notes found."]
    return []
