"""Generic website table & academic data extractor (pure code, zero hardcoded site scrapers).

Works on PageObservation.tables / PageObservation.text from eStudent, Canvas, Blackboard, Moodle,
or any other university portal:
- parse_tables_as_records: turn any HTML table with headers into list[dict[str, str]]
- extract_gpa_and_credits: find CGPA/GPA/WGPA, credits earned/attempted/required, and grade rows
- extract_course_sections: find course codes, titles, groups, weekdays, times, credits, and venues
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_COURSE_CODE_RE = re.compile(r"\b([A-Z]{2,5}\d{3,4}[A-Z]?)\b")
_GPA_PATTERNS = (
    ("cgpa", re.compile(r"(?:cumulative\s*gpa|c\.?gpa|累積平均積點)\s*[:=\s|]*([0-4](?:\.\d{1,3})?)", re.I)),
    ("wgpa", re.compile(r"(?:weighted\s*gpa|w\.?gpa)\s*[:=\s|]*([0-4](?:\.\d{1,3})?)", re.I)),
    ("gpa", re.compile(r"(?:term|semester|current)\s*gpa\s*[:=\s|]*([0-4](?:\.\d{1,3})?)|(?<!cumulative\s)(?<!weighted\s)\bgpa\b\s*[:=\s|]*([0-4](?:\.\d{1,3})?)", re.I)),
)
_CREDITS_PATTERNS = (
    ("credits_earned", re.compile(r"(?:credits?\s*earned|earned\s*credits?|total\s*credits?|已獲學分|總學分)\s*[:=\s|]*(\d+(?:\.\d+)?)", re.I)),
    ("credits_attempted", re.compile(r"(?:credits?\s*attempted|attempted\s*credits?|已修學分)\s*[:=\s|]*(\d+(?:\.\d+)?)", re.I)),
    ("credits_required", re.compile(r"(?:credits?\s*required|required\s*credits?|畢業學分)\s*[:=\s|]*(\d+(?:\.\d+)?)", re.I)),
)
_DAY_MAP = {
    "mon": "Mon", "monday": "Mon", "星期一": "Mon", "週一": "Mon",
    "tue": "Tue", "tues": "Tue", "tuesday": "Tue", "星期二": "Tue", "週二": "Tue",
    "wed": "Wed", "wednesday": "Wed", "星期三": "Wed", "週三": "Wed",
    "thu": "Thu", "thur": "Thu", "thurs": "Thu", "thursday": "Thu", "星期四": "Thu", "週四": "Thu",
    "fri": "Fri", "friday": "Fri", "星期五": "Fri", "週五": "Fri",
    "sat": "Sat", "saturday": "Sat", "星期六": "Sat", "週六": "Sat",
    "sun": "Sun", "sunday": "Sun", "星期日": "Sun", "週日": "Sun",
}
_TIME_RANGE_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\s*[-–~to]+\s*([01]?\d|2[0-3]):([0-5]\d)\b", re.I)
_GRADE_RE = re.compile(r"^(?:[A-DF][+-]?|P|F|I|W|PASS|FAIL|EX|CR)$", re.I)


def parse_tables_as_records(tables: list[list[list[str]]]) -> list[dict[str, str]]:
    """Convert HTML tables (row lists) whose first row looks like headers into flat dicts."""
    records: list[dict[str, str]] = []
    for table in tables or []:
        if len(table) < 2:
            continue
        headers = [h.strip() for h in table[0]]
        if sum(1 for h in headers if h) < 2:
            continue
        for row in table[1:]:
            if not any(cell.strip() for cell in row):
                continue
            rec: dict[str, str] = {}
            for idx, h in enumerate(headers):
                key = h or f"col_{idx + 1}"
                val = row[idx].strip() if idx < len(row) else ""
                rec[key] = val
            records.append(rec)
    return records


def _row_value(rec: dict[str, str], *keywords: str) -> str:
    for k, v in rec.items():
        kl = k.lower()
        if any(kw in kl for kw in keywords) and v:
            return v
    return ""


def extract_gpa_and_credits(text: str, tables: list[list[list[str]]] | None = None) -> dict[str, Any]:
    """Extract CGPA/GPA/WGPA, credit totals, and grade rows from any academic page."""
    blob = text or ""
    if tables:
        flat_rows = [" | ".join(cell for cell in row if cell) for t in tables for row in t]
        blob = blob + "\n" + "\n".join(flat_rows)

    out: dict[str, Any] = {
        "cgpa": None,
        "gpa": None,
        "wgpa": None,
        "credits_earned": None,
        "credits_attempted": None,
        "credits_required": None,
        "grades": [],
    }
    for key, pat in _GPA_PATTERNS:
        m = pat.search(blob)
        if m:
            raw_val = next((g for g in m.groups() if g is not None), "")
            try:
                val = float(raw_val)
                if 0.0 <= val <= 4.3:
                    out[key] = val
            except ValueError:
                pass
    for key, pat in _CREDITS_PATTERNS:
        m = pat.search(blob)
        if m:
            try:
                out[key] = float(m.group(1))
            except ValueError:
                pass

    for rec in parse_tables_as_records(tables or []):
        code_raw = _row_value(rec, "code", "subject", "course", "科目", "課程")
        m_code = _COURSE_CODE_RE.search(code_raw)
        grade_raw = _row_value(rec, "grade", "result", "成績").strip()
        if not m_code or not _GRADE_RE.match(grade_raw):
            continue
        cred_raw = _row_value(rec, "credit", "unit", "學分")
        cred_val: float | None = None
        if cred_raw:
            cm = re.search(r"\d+(?:\.\d+)?", cred_raw)
            if cm:
                cred_val = float(cm.group(0))
        out["grades"].append({
            "course_code": m_code.group(1),
            "title": _row_value(rec, "title", "name", "description", "名稱"),
            "grade": grade_raw.upper(),
            "credits": cred_val,
            "term": _row_value(rec, "term", "semester", "academic", "學期"),
        })
    return out


@dataclass(frozen=True)
class CourseSection:
    """One selectable course section / group with a weekday time slot."""

    course_code: str
    section: str
    day: str  # Mon..Sun
    start_hhmm: str
    end_hhmm: str
    credits: float = 3.0
    title: str = ""
    venue: str = ""

    @property
    def start_min(self) -> int:
        h, m = self.start_hhmm.split(":")
        return int(h) * 60 + int(m)

    @property
    def end_min(self) -> int:
        h, m = self.end_hhmm.split(":")
        return int(h) * 60 + int(m)


def _norm_day(raw: str) -> str:
    low = (raw or "").strip().lower()
    if low in _DAY_MAP:
        return _DAY_MAP[low]
    for tok, day in _DAY_MAP.items():
        if tok in low:
            return day
    return ""


def extract_course_sections(tables: list[list[list[str]]]) -> list[CourseSection]:
    """Extract course sections with weekday and HH:MM-HH:MM timeslots from any timetable/catalogue table."""
    sections: list[CourseSection] = []
    for rec in parse_tables_as_records(tables or []):
        joined = " ".join(rec.values())
        code_raw = _row_value(rec, "code", "subject", "course", "科目", "課程") or joined
        mc = _COURSE_CODE_RE.search(code_raw)
        if not mc:
            continue
        day_raw = _row_value(rec, "day", "weekday", "星期", "日") or joined
        day = _norm_day(day_raw)
        if not day:
            continue
        time_raw = _row_value(rec, "time", "slot", "period", "時間") or joined
        mt = _TIME_RANGE_RE.search(time_raw)
        if not mt:
            continue
        start = f"{int(mt.group(1)):02d}:{mt.group(2)}"
        end = f"{int(mt.group(3)):02d}:{mt.group(4)}"
        cred_raw = _row_value(rec, "credit", "unit", "學分")
        cred = 3.0
        if cred_raw:
            cm = re.search(r"\d+(?:\.\d+)?", cred_raw)
            if cm:
                cred = float(cm.group(0))
        sec = _row_value(rec, "section", "group", "class", "grp", "組") or "LEC"
        sections.append(CourseSection(
            course_code=mc.group(1),
            section=sec[:20],
            day=day,
            start_hhmm=start,
            end_hhmm=end,
            credits=cred,
            title=_row_value(rec, "title", "name", "description", "名稱")[:80],
            venue=_row_value(rec, "venue", "room", "location", "地點")[:40],
        ))
    return sections


def collect_extracted(obs: Any) -> dict[str, Any]:
    """Everything the readers above find on one observed page: table rows, GPA and credits, class sections."""
    out: dict[str, Any] = {}
    records = parse_tables_as_records(obs.tables)
    if records:
        out["table_rows"] = records
    gpa = extract_gpa_and_credits(obs.text, obs.tables)
    if gpa["cgpa"] is not None or gpa["gpa"] is not None or gpa["credits_earned"] is not None or gpa["grades"]:
        out["gpa_credits"] = gpa
    secs = extract_course_sections(obs.tables)
    if secs:
        out["course_sections"] = [s.__dict__ for s in secs]
    return out
