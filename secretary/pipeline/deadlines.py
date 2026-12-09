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


# --- relative calendar dates (EN / TC / Cantonese) -------------------------------------------------

_MONTHS = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
           r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
_EXPLICIT_DATE_RE = re.compile(
    r"(?<!\d)\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?!\d)"                         # 2026-12-18, 2026/12/18
    r"|(?<!\d)\d{1,2}/\d{1,2}(?:/\d{2,4})?(?!\d)"                         # 18/12, 18/12/2026
    r"|(?<!\d)\d{1,2}[-.]\d{1,2}[-.]\d{2,4}(?!\d)"                        # 18-12-2026, 18.12.2026
    rf"|(?<!\d)\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{_MONTHS})\b"      # 18 Dec, 18th of December
    rf"|\b(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?!\d)"             # Dec 18, December 18th
    r"|\d{1,2}\s*月\s*\d{1,2}\s*[日號号]",                                 # 12月18日
    re.IGNORECASE,
)

_EN_DAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
            "mon": 0, "tue": 1, "tues": 1, "wed": 2, "thu": 3, "thur": 3, "thurs": 3, "fri": 4, "sat": 5,
            "sun": 6}
_ZH_DAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_EN_FULL_DAY = r"monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_EN_ANY_DAY = _EN_FULL_DAY + r"|tues|tue|wed|thurs|thur|thu|fri|sat|sun|mon"
_ZH_WEEK = r"(?:星期|禮拜|礼拜|週|周)"
_RELATIVE_RE = re.compile(
    "|".join((
        r"(?P<dayafter>\bday\s+after\s+tomorrow\b|大後日|大后日|大後天|大后天)",
        r"(?P<twodays>後日|后日|後天|后天)",
        r"(?P<tomorrow>\btomorrow\b|聽日|听日|明天|明日)",
        r"(?P<today>\btoday\b|\btonight\b|今日|今天|今晚)",
        rf"(?P<enday_nextweek>\b(?:{_EN_FULL_DAY})\s+next\s+week\b)",
        rf"(?P<ennext>\bnext\s+(?:{_EN_ANY_DAY})\b\.?)",
        rf"(?P<enthis>\b(?:this|coming|the\s+coming)\s+(?:{_EN_ANY_DAY})\b\.?)",
        rf"(?P<enbare>\b(?:{_EN_FULL_DAY})\b)",
        rf"(?P<zhnext>下(?:個|个)?{_ZH_WEEK}[一二三四五六日天])",
        rf"(?P<zhthis>(?:今個|今个|呢個|呢个|本|這|这)?{_ZH_WEEK}[一二三四五六日天])",
    )),
    re.IGNORECASE,
)


def has_explicit_calendar_date(text: str) -> bool:
    """True if `text` states a calendar date (ISO, D/M, 18 Dec, Dec 18, 12月18日)."""
    return bool(text) and bool(_EXPLICIT_DATE_RE.search(text))


def _weekday_of(token: str) -> int | None:
    m = re.search(rf"({_EN_ANY_DAY})", token, re.IGNORECASE)
    if m:
        return _EN_DAYS[m.group(1).lower()]
    zh = re.search(r"[一二三四五六日天]$", token)
    return _ZH_DAYS[zh.group(0)] if zh else None


def resolve_relative_date(text: str, reference_date: date, *, skip_if_explicit: bool = True) -> date | None:
    """Resolve 'tomorrow', 'this/next Friday', '聽日', '下星期五' etc. against `reference_date`.

    Conventions: a bare or 'this' weekday is the next one on or after the reference day; 'next Friday'
    and 'Friday next week' are the Friday of the following Monday-start week. Returns None when the
    text has no relative phrase, states an explicit date (with skip_if_explicit), or names two
    different relative days (ambiguous: 'opens tomorrow, closes Friday').
    """
    if not text or (skip_if_explicit and has_explicit_calendar_date(text)):
        return None
    found: set[date] = set()
    next_week_monday = reference_date - timedelta(days=reference_date.weekday()) + timedelta(days=7)
    for m in _RELATIVE_RE.finditer(text):
        kind = m.lastgroup
        if kind == "today":
            found.add(reference_date)
        elif kind == "tomorrow":
            found.add(reference_date + timedelta(days=1))
        elif kind == "twodays":
            found.add(reference_date + timedelta(days=2))
        elif kind == "dayafter":
            found.add(reference_date + timedelta(days=2 if "after" in m.group(0).lower() else 3))
        else:
            wd = _weekday_of(m.group(0))
            if wd is None:
                continue
            if kind in ("ennext", "zhnext", "enday_nextweek"):
                found.add(next_week_monday + timedelta(days=wd))
            else:
                found.add(reference_date + timedelta(days=(wd - reference_date.weekday()) % 7))
    return found.pop() if len(found) == 1 else None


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
