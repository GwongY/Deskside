"""Answers built by code from stored data: grades, site changes, reminder times and mail accuracy."""
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from secretary.bot import messages
from secretary.chat.intents import EditSiteIntent
from secretary.chat.routing import _number, _score
from secretary.chat.said_time import SAID_TIME, said_time
from secretary.collectors.sites import SiteError
from secretary.store import repo

def _site_changes(site: Any, intent: EditSiteIntent) -> dict[str, Any]:
    """One chat edit as the fields `site_admin.plan_edit` takes (validated there)."""
    value = intent.value.strip()
    if intent.field == "page_budget":
        return {"page_budget": _number(value)}
    if intent.field == "time_limit_s":
        return {"time_limit_s": _number(value, minutes_ok=True)}
    if intent.field in ("name", "start_url"):
        return {intent.field: value}
    if intent.field == "kind":
        return {"kind": value.lower()}
    field = "signin_hosts" if "signin" in intent.field else "allowed_hosts"
    current = list(getattr(site, field))
    host = value.lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    if intent.field.startswith("add"):
        return {field: [*current, host]}
    if host not in current:
        raise SiteError(f"{host} is not in that list. Nothing to remove.")
    if field == "allowed_hosts" and host == site.host:
        raise SiteError("That is the start page's host; change the start page instead.")
    return {field: [h for h in current if h != host]}


def _grades_text(conn: sqlite3.Connection, course: str | None) -> str:
    """Grades the Canvas reader stored, grouped by course. Text from the site is escaped."""
    esc = messages.esc
    rows = repo.list_grades(conn)
    if course:
        key = course.replace(" ", "").upper()
        rows = [r for r in rows if key in (r["course_name"] or "").replace(" ", "").upper()]
    if not rows:
        return ("No grades stored yet. They are read from your course sites on the next collect." if not course
                else f"No grades stored for {course}.")
    by_course: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        by_course.setdefault(r["course_name"], []).append(r)
    lines = ["Your grades (read from your course sites):"]
    shown = 0
    for name, items in by_course.items():
        total = next((r for r in items if not r["assignment_id"]), None)
        head = f"{esc(name)[:80]}"
        if total is not None:
            head += f": current total {_score(total)}"
        lines.append(head)
        for r in [r for r in items if r["assignment_id"]][:8]:
            lines.append(f"  - {esc(r['title'])[:80]}: {_score(r)}")
            shown += 1
        if shown > 40:
            lines.append("... more on the dashboard (Grades).")
            break
    return "\n".join(lines)
CALENDAR_LIST_MAX = 12  # saved items named in one "which one?" reply


_IN_N_RE = re.compile(r"\bin\s+(\d{1,3}|a|an|one|two|three)\s+(day|week|month)s?\b", re.I)
_ZH_MD_RE = re.compile(r"(\d{1,2})月(\d{1,2})[日號]")


def reminder_due(when_text: str, *, now: datetime, tz: Any) -> tuple[datetime | None, bool]:
    """The day (and time, when stated) of an owner's reminder. A day without a year that has passed this year is
    next year's. None when no day can be read; never a guess."""
    from secretary.pipeline.deadlines import resolve_relative_date
    from secretary.pipeline.extract import _extract_clock_time, parse_due

    v = re.sub(r"^\s*(?:on|by|at|before)\s+", "", when_text or "", flags=re.I).strip(" .,")
    today = now.astimezone(tz).date()
    t = said_time(v)
    clock = (t.hour, t.minute) if t is not None else _extract_clock_time(v)
    day = None
    m = _IN_N_RE.search(v)
    if m:
        n = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3}.get(m.group(1).lower())
        n = n if n is not None else int(m.group(1))
        unit = m.group(2).lower()
        day = today + timedelta(days=n * (7 if unit == "week" else 30 if unit == "month" else 1))
    z = _ZH_MD_RE.search(v)
    if day is None and z:
        try:
            day = date(today.year, int(z.group(1)), int(z.group(2)))
        except ValueError:
            return None, False
        if day < today:
            day = day.replace(year=today.year + 1)
    if day is None:
        day = resolve_relative_date(v, today, skip_if_explicit=True)
    if day is None and re.fullmatch(rf"\s*(?:{SAID_TIME.pattern})\s*", v, re.I) and clock is not None:
        day = today if clock > (now.astimezone(tz).hour, now.astimezone(tz).minute) else today + timedelta(days=1)
    if day is None:
        if not re.search(r"\d|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec", v, re.I):
            return None, False
        dt, known = parse_due(v, tz=tz, reference=now, evidence=v, source_text=v)
        if dt is None:
            return None, False
        if dt.date() < today and not re.search(r"\b\d{4}\b", v):
            try:
                dt = dt.replace(year=dt.year + 1)
            except ValueError:
                return None, False
        return dt, known
    if clock is not None:
        return datetime(day.year, day.month, day.day, clock[0], clock[1], tzinfo=tz), True
    return datetime(day.year, day.month, day.day, tzinfo=tz), False


def mail_accuracy_text(conn: sqlite3.Connection, *, zh: bool = False) -> str:
    """Mail sorting on the owner's real mail, from what he checked himself ([Real]). Counts only: no sender,
    subject or text."""
    def one(sql: str, *args: Any) -> int:
        row = conn.execute(sql, args).fetchone()
        return int(row[0] or 0) if row else 0

    real = "r.label = 'real'"
    read = one(f"SELECT COUNT(*) FROM raw_item r JOIN source s ON s.id = r.source_id WHERE {real} AND s.kind = 'outlook'")
    skipped = one(f"SELECT COUNT(*) FROM raw_item r JOIN source s ON s.id = r.source_id WHERE {real} "
                  "AND s.kind = 'outlook' AND r.filtered_reason IS NOT NULL")
    ok = one(f"SELECT COUNT(*) FROM triage_label t JOIN raw_item r ON r.id = t.raw_item_id WHERE {real} "
             "AND t.verdict = 'correct_skip'")
    bad = one(f"SELECT COUNT(*) FROM triage_label t JOIN raw_item r ON r.id = t.raw_item_id WHERE {real} "
              "AND t.verdict = 'wrong_skip'")
    should_skip = one("SELECT COUNT(*) FROM correction WHERE kind = 'should_skip' AND undone_at IS NULL")
    retype = one("SELECT COUNT(*) FROM correction WHERE kind = 'retype' AND undone_at IS NULL")
    checked = ok + bad
    if zh:
        if not read:
            return "仲未讀過你嘅真電郵，所以未有真數字。收一次信先，再喺 Settings → Skipped mail 檢查幾封。"
        lines = [f"你嘅真電郵 [Real]：讀咗 {read} 封，skip 咗 {skipped} 封。"]
        lines.append(f"你檢查咗 {checked} 封 skip 咗嘅：{ok} 封啱，{bad} 封應該留低。" if checked else
                     "你仲未檢查過 skip 咗嘅信。去 Settings → Skipped mail — was this right? 揀幾封。")
        lines.append(f"留低嘅項目你改咗：{should_skip} 個應該 skip，{retype} 個類型唔啱。")
        return "\n".join(lines)
    if not read:
        return ("I haven't read any of your real mail yet, so there are no real numbers. Collect once, then check a "
                "few in Settings → Skipped mail — was this right?")
    lines = [f"On your real mail [Real]: I read {read} and skipped {skipped}."]
    if checked:
        pct = round(100 * ok / checked, 1)
        lines.append(f"You checked {checked} skipped mails: {ok} were right to skip ({pct}%), {bad} should have been "
                     "kept." + (" That is too few to call it a result; check about 50 for a fair number."
                                if checked < 50 else ""))
    else:
        lines.append("You haven't checked any skipped mail yet. Open Settings → Skipped mail — was this right? and "
                     "mark a few; this number then fills in.")
    lines.append(f"On kept items you corrected {should_skip} that should have been skipped and {retype} with the "
                 "wrong type.")
    return "\n".join(lines)
