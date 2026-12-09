"""Notice when a deadline moves: a new item for the same task with a different due time.

Deliberately strict, because a false "moved" hides a real deadline:
- both items must have the same course code, or, with no course, exactly the same title words;
- identifiers must match exactly: numbers ("Lab 2", "Week 10") and the label after words like
  "part" or "section" ("Part A" vs "Part B"), so two parts of one assignment are never merged;
- with a course, at least 75% of the longer title's remaining words must be shared;
- items from the same message are never compared with each other.
"""
from __future__ import annotations

import functools
import re
import sqlite3
from datetime import date, datetime, timedelta

import holidays

from secretary.domain import ItemRow
from secretary.store import repo

AUTHORITY_LMS = 4
AUTHORITY_COORDINATOR = 3
AUTHORITY_DEPARTMENT = 2
AUTHORITY_STUDENT_ORG = 1

_LMS_KINDS = frozenset({"canvas", "blackboard", "ics", "moodle"})
_STUDENT_ORG_HINT = re.compile(
    r"(?:student|society|club|union|hall|su@|polyusu|external|gmail|yahoo|hotmail|\.org\b|\.xyz\b|\.top\b)",
    re.IGNORECASE,
)
_COORDINATOR_HINT = re.compile(
    r"(?:coordinator|lecturer|instructor|professor|prof\.|dr\.|\bta\b|\bta@|subject\s+leader)",
    re.IGNORECASE,
)
_DEPARTMENT_HINT = re.compile(
    r"(?:dept|department|faculty|registry|office|acad|notice|polyu\.edu\.hk|polyu\.hk|edu\.hk)",
    re.IGNORECASE,
)

_EN_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_TC_NUMS = {
    "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_EN_WORKDAY_RE = re.compile(
    r"\b(?:within|in)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:working|business)\s+days?\b",
    re.IGNORECASE,
)
_TC_WORKDAY_RE = re.compile(r"(\d+|[一二兩三四五六七八九十])\s*個?\s*工作[天日]")
_NEXT_WORKDAY_RE = re.compile(r"(?:\bnext\s+(?:working|business)\s+day\b|下一?個?工作[天日])", re.IGNORECASE)

_TOKEN = re.compile(r"[a-z0-9]+|[一-鿿]+")
_STOP = frozenset({"the", "an", "of", "for", "to", "in", "on", "and", "due", "deadline", "submission",
                   "submit", "date", "new", "updated", "update", "reminder", "extended", "extension",
                   "postponed", "moved", "changed", "revised"})
_LABEL_WORDS = frozenset({"part", "section", "group", "lab", "question", "task", "phase", "stage",
                          "unit", "chapter", "week", "assignment", "quiz", "test", "project", "report"})


def _tokens(title: str) -> list[str]:
    return _TOKEN.findall(title.casefold())


def _identifiers(tokens: list[str]) -> set[str]:
    ids = {t for t in tokens if any(c.isdigit() for c in t)}
    for prev, tok in zip(tokens, tokens[1:]):
        if prev in _LABEL_WORDS and len(tok) <= 3:  # "part a", "section ii", "lab 3"
            ids.add(f"{prev}:{tok}")
    return ids


def same_task(new_title: str, new_course: str | None, old_title: str, old_course: str | None) -> bool:
    nc, oc = (new_course or "").strip().casefold(), (old_course or "").strip().casefold()
    if nc != oc:
        return False
    nt, ot = _tokens(new_title), _tokens(old_title)
    if _identifiers(nt) != _identifiers(ot):
        return False
    nw, ow = {t for t in nt if t not in _STOP}, {t for t in ot if t not in _STOP}
    if not nw or not ow:
        return False
    if not nc:
        return nw == ow
    return len(nw & ow) / max(len(nw), len(ow)) >= 0.75  # longer title: "Quiz" vs "Quiz makeup" is not a match


def classify_source_authority(source_kind: str, source_name: str = "") -> int:
    """Rank source authority: LMS (4) > Course Coordinator (3) > Department Notice (2) > Student Org (1)."""
    kind = (source_kind or "").strip().lower()
    if kind in _LMS_KINDS:
        return AUTHORITY_LMS
    name = (source_name or "").strip()
    if _COORDINATOR_HINT.search(name):
        return AUTHORITY_COORDINATOR
    if _STUDENT_ORG_HINT.search(name):
        return AUTHORITY_STUDENT_ORG
    if _DEPARTMENT_HINT.search(name):
        return AUTHORITY_DEPARTMENT
    return AUTHORITY_STUDENT_ORG


@functools.lru_cache(maxsize=8)
def _hk_holidays(year: int) -> holidays.HolidayBase:
    return holidays.HK(years=[year], categories=holidays.HK.supported_categories)


def is_hk_public_holiday(d: date) -> bool:
    """True if `d` is a Hong Kong statutory/general public holiday."""
    return d in _hk_holidays(d.year)


def is_hk_working_day(d: date) -> bool:
    """True if `d` is Monday-Friday and not a Hong Kong public holiday."""
    return d.weekday() < 5 and not is_hk_public_holiday(d)


def add_hk_working_days(start: date, n: int) -> date:
    """Advance (or step back if n < 0) `n` Hong Kong working days from `start`."""
    if n == 0:
        return start
    step = 1 if n > 0 else -1
    remaining = abs(n)
    cur = start
    while remaining > 0:
        cur = cur + timedelta(days=step)
        if is_hk_working_day(cur):
            remaining -= 1
    return cur


def resolve_relative_working_days(text: str, reference_date: date) -> date | None:
    """Resolve EN/TC relative working-day phrases (e.g. 'within 3 working days', '3個工作天內')."""
    if _NEXT_WORKDAY_RE.search(text):
        return add_hk_working_days(reference_date, 1)
    if m := _EN_WORKDAY_RE.search(text):
        tok = m.group(1).lower()
        n = int(tok) if tok.isdigit() else _EN_WORDS[tok]
        return add_hk_working_days(reference_date, n)
    if m := _TC_WORKDAY_RE.search(text):
        tok = m.group(1)
        n = int(tok) if tok.isdigit() else _TC_NUMS[tok]
        return add_hk_working_days(reference_date, n)
    return None


def _split_local_date_time(dt: datetime, *, time_known: bool, tz) -> tuple[str, str | None]:
    local = dt.astimezone(tz) if (tz is not None and dt.tzinfo is not None) else dt
    return local.strftime("%Y-%m-%d"), (local.strftime("%H:%M") if time_known else None)


def record_move_if_any(conn: sqlite3.Connection, *, raw_item_id: int, new_item_id: int, item: ItemRow,
                       now: datetime) -> bool:
    """If `item` is an earlier deadline with a new due time, link them (no commit).

    Authority guard: a lower-authority email cannot silently overwrite an LMS deadline; instead a
    `conflict_with_lms` audit entry is recorded and False is returned.
    """
    if item.type != "deadline" or item.due_at is None:
        return False
    new_src = repo.raw_item_source(conn, raw_item_id)
    new_auth = classify_source_authority(new_src["kind"], new_src["name"]) if new_src else AUTHORITY_STUDENT_ORG

    for old in repo.deadline_candidates(conn, raw_item_id=raw_item_id, exclude_item_id=new_item_id):
        if not same_task(item.title, item.course, old["title"], old["course"]):
            continue
        old_due = datetime.fromisoformat(old["due_at"])
        if old_due == item.due_at:
            return False  # same task, same time: a repeat, not a move

        old_kind = old["source_kind"] if "source_kind" in old.keys() else ""
        old_name = old["source_name"] if "source_name" in old.keys() else ""
        old_auth = classify_source_authority(old_kind, old_name)

        if old_auth == AUTHORITY_LMS and new_auth < old_auth:
            repo.audit(
                conn,
                "deadlines",
                "authority_conflict_with_lms",
                {
                    "raw_item_id": raw_item_id,
                    "new_item_id": new_item_id,
                    "lms_item_id": int(old["id"]),
                    "new_authority": new_auth,
                    "old_authority": old_auth,
                },
                now=now,
                commit=False,
            )
            return False

        repo.mark_deadline_moved(conn, new_item_id=new_item_id, old_item_id=old["id"],
                                 old_due_iso=old["due_at"], now=now)
        tz = item.due_at.tzinfo
        prev_d, prev_t = _split_local_date_time(old_due, time_known=bool(old["time_known"]), tz=tz)
        new_d, new_t = _split_local_date_time(item.due_at, time_known=bool(item.time_known), tz=tz)
        repo.insert_item_revision(
            conn,
            item_id=new_item_id,
            prev_due_date=prev_d,
            prev_due_time=prev_t,
            new_due_date=new_d,
            new_due_time=new_t,
            source_authority=new_auth,
            evidence_quote=item.evidence_quote,
            now=now,
            commit=False,
        )
        return True
    return False
