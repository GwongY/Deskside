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
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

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
    r"(?:coordinator|lecturer|instructor|professor|\bprof\.?(?=\s)|\bdr\.?(?=\s)|\bta\b|\bta@|subject\s+leader)",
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
        r"(?P<tomorrow>\btomorrow\b|聽日|听日|明天|明日|聽晚|听晚|明晚)",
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
            before = text[max(0, m.start() - 24):m.start()]
            if re.search(r"\b(?:no\s+(?:rush|hurry|need)|not\s+(?:urgent|due|needed))\s*$|不用|唔使|不急|毋須|無需", before, re.IGNORECASE):
                continue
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


# --- provenance and disagreeing sources (docs/TRUST_UPGRADES_SPEC.md U1) -------------------------------
# Pure code over SQLite: no model writes any of this text. Labels and quotes are untrusted display
# text; the sentences below only use fixed words, dates and counts.

_HK = ZoneInfo("Asia/Hong_Kong")
_AUTHORITY_NAMES = {AUTHORITY_LMS: "LMS", AUTHORITY_COORDINATOR: "Course coordinator",
                    AUTHORITY_DEPARTMENT: "Department", AUTHORITY_STUDENT_ORG: "Student organisation"}
_AUTHORITY_PHRASES = {AUTHORITY_LMS: "the course page", AUTHORITY_COORDINATOR: "a course-coordinator message",
                      AUTHORITY_DEPARTMENT: "a department notice", AUTHORITY_STUDENT_ORG: "a student-society email"}
_CONFLICT_SELECT = """SELECT i.*, r.title AS subject, r.fetched_at AS received_at,
                             s.kind AS source_kind, s.name AS source_name
                      FROM item i JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id"""


def authority_name(level: int) -> str:
    return _AUTHORITY_NAMES.get(int(level), "Student organisation")


def _plain_date(iso: str, time_known: bool, tz: ZoneInfo) -> str:
    d = datetime.fromisoformat(iso).astimezone(tz)
    return f"{d.day} {d:%b}" + (f" {d:%H:%M}" if time_known else "")


def _short_source(kind: str, group: str) -> str:
    """'Blackboard', 'an email', 'the timetable': fixed words, never the sender's own text."""
    if group == "lms":
        return repo.source_display_label(kind, "")[0]
    return {"email": "an email", "timetable": "the timetable"}.get(group, "another source")


@dataclass(frozen=True)
class Conflict:
    """Two active items for one task with different due dates. `using_item_id` is the one the agent
    trusts more (None when both have the same standing); the other is never hidden or deleted."""
    item_id: int
    other_item_id: int
    this_title: str
    this_course: str | None
    this_due_at: str
    this_time_known: bool
    this_source_label: str
    this_source_group: str
    this_source_short: str
    this_authority: int
    this_quote: str
    other_title: str
    other_due_at: str
    other_time_known: bool
    other_source_label: str
    other_source_group: str
    other_source_short: str
    other_authority: int
    other_quote: str
    other_received_at: str
    using_item_id: int | None
    sentence: str
    via_audit: bool = False

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def _parse_instant(iso: str, tz: ZoneInfo) -> datetime:
    dt = datetime.fromisoformat(str(iso).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt


def _differs(a_iso: str, a_known: bool, b_iso: str, b_known: bool, tz: ZoneInfo) -> bool:
    a, b = _parse_instant(a_iso, tz), _parse_instant(b_iso, tz)
    if a_known and b_known:
        return a.astimezone(tz) != b.astimezone(tz)
    return a.astimezone(tz).date() != b.astimezone(tz).date()  # an all-day date has no clock to compare


def due_times_agree(a_iso: str, a_known: bool, b_iso: str, b_known: bool, *, tz: ZoneInfo = _HK) -> bool:
    """True when two due timestamps represent the same instant (or same local day when time is unknown)."""
    return not _differs(a_iso, a_known, b_iso, b_known, tz)


def _using_sentence(this: sqlite3.Row, other: sqlite3.Row, this_auth: int, other_auth: int,
                    this_group: str, other_group: str, tz: ZoneInfo) -> tuple[int | None, str]:
    """Which date the agent trusts and why, in one fixed-wording sentence (None = no pick)."""
    if this_auth == other_auth:
        return None, ("Both sources have the same standing, so I have not picked one. "
                      "Tell me which date to use.")
    win, w_group, w_auth, l_auth = ((this, this_group, this_auth, other_auth) if this_auth > other_auth
                                    else (other, other_group, other_auth, this_auth))
    who = (f"{_short_source(win['source_kind'], 'lms')}'s" if w_group == "lms"
           else {"email": "the email's", "timetable": "the timetable's"}.get(w_group, "that source's"))
    w_phrase = "the official calendar" if w_group == "timetable" else _AUTHORITY_PHRASES[w_auth]
    when = _plain_date(win["due_at"], bool(win["time_known"]), tz)
    return int(win["id"]), f"Using {who} date ({when}) because {w_phrase} outranks {_AUTHORITY_PHRASES[l_auth]}."


def find_conflicts(conn: sqlite3.Connection, item_id: int, *, tz: ZoneInfo = _HK) -> list[Conflict]:
    """Other active deadlines for the same task (`same_task`) with a different due date, plus the
    partner of any `authority_conflict_with_lms` audit row for this item. Read-only: nothing is
    resolved, hidden or deleted here."""
    me = conn.execute(_CONFLICT_SELECT + " WHERE i.id = ?", (item_id,)).fetchone()
    if me is None or me["type"] != "deadline" or me["due_at"] is None \
            or me["status"] != "active" or me["suspicious"]:
        return []
    found: dict[int, tuple[sqlite3.Row, bool]] = {}
    course = (me["course"] or "").strip().casefold()
    for o in conn.execute(
        _CONFLICT_SELECT + """ WHERE i.type = 'deadline' AND i.due_at IS NOT NULL AND i.status = 'active'
             AND i.suspicious = 0 AND i.id != ? AND i.raw_item_id != ?
             AND COALESCE(LOWER(TRIM(i.course)), '') = ? ORDER BY i.id""",
        (item_id, me["raw_item_id"], course),
    ):
        if same_task(me["title"], me["course"], o["title"], o["course"]) and _differs(
                me["due_at"], bool(me["time_known"]), o["due_at"], bool(o["time_known"]), tz):
            found[int(o["id"])] = (o, False)
    for a in conn.execute("SELECT detail FROM audit WHERE event = 'authority_conflict_with_lms' ORDER BY id"):
        try:
            d = json.loads(a["detail"])
            new_id, lms_id = int(d["new_item_id"]), int(d["lms_item_id"])
        except (ValueError, KeyError, TypeError):
            continue
        other_id = lms_id if new_id == item_id else new_id if lms_id == item_id else None
        if other_id is None or other_id == item_id:
            continue
        if other_id in found:
            found[other_id] = (found[other_id][0], True)
            continue
        o = conn.execute(_CONFLICT_SELECT + " WHERE i.id = ?", (other_id,)).fetchone()
        if (o is not None and o["type"] == "deadline" and o["due_at"] is not None and o["status"] == "active"
                and not o["suspicious"]
                and _differs(me["due_at"], bool(me["time_known"]), o["due_at"], bool(o["time_known"]), tz)):
            found[other_id] = (o, True)

    this_label, this_group = repo.source_display_label(me["source_kind"], me["source_name"])
    this_auth = classify_source_authority(me["source_kind"], me["source_name"])
    out: list[Conflict] = []
    for o, via_audit in found.values():
        o_label, o_group = repo.source_display_label(o["source_kind"], o["source_name"])
        o_auth = classify_source_authority(o["source_kind"], o["source_name"])
        using, sentence = _using_sentence(me, o, this_auth, o_auth, this_group, o_group, tz)
        out.append(Conflict(
            item_id=int(me["id"]), other_item_id=int(o["id"]),
            this_title=me["title"], this_course=me["course"], this_due_at=me["due_at"],
            this_time_known=bool(me["time_known"]), this_source_label=this_label,
            this_source_group=this_group, this_source_short=_short_source(me["source_kind"], this_group),
            this_authority=this_auth, this_quote=me["evidence_quote"],
            other_title=o["title"], other_due_at=o["due_at"], other_time_known=bool(o["time_known"]),
            other_source_label=o_label, other_source_group=o_group,
            other_source_short=_short_source(o["source_kind"], o_group), other_authority=o_auth,
            other_quote=o["evidence_quote"], other_received_at=o["received_at"],
            using_item_id=using, sentence=sentence, via_audit=via_audit))
    return out


class ConflictResolutionError(ValueError):
    """The owner's choice is not one of the items that actually disagree."""


def resolve_conflict(conn: sqlite3.Connection, item_id: int, keep_item_id: int, *, now: datetime,
                     tz: ZoneInfo = _HK) -> tuple[int, list[int]]:
    """Owner's choice: keep one date. Every other conflicting item becomes `done` (reason
    `superseded_by_owner`, in the audit log); nothing is deleted. `keep_item_id` must be `item_id`
    or an id `find_conflicts` returns for it. Returns (kept id, dropped ids)."""
    others = {c.other_item_id for c in find_conflicts(conn, item_id, tz=tz)}
    group = others | {item_id}
    if not others:
        raise ConflictResolutionError("No sources disagree about that item, so there is nothing to choose.")
    if keep_item_id not in group:
        raise ConflictResolutionError("That is not one of the items whose dates disagree.")
    keep = conn.execute("SELECT due_at, time_known FROM item WHERE id = ?", (keep_item_id,)).fetchone()
    dropped: list[int] = []
    for gid in sorted(group - {keep_item_id}):
        row = conn.execute("SELECT due_at, time_known FROM item WHERE id = ?", (gid,)).fetchone()
        if row is None or not _differs(keep["due_at"], bool(keep["time_known"]), row["due_at"],
                                       bool(row["time_known"]), tz):
            continue  # same date as the kept one: not a disagreement
        if repo.mark_done(conn, gid, now=now):
            repo.audit(conn, "owner", "conflict_resolved",
                       {"item_id": gid, "kept_item_id": keep_item_id, "reason": "superseded_by_owner"}, now=now)
            dropped.append(gid)
    if not dropped:
        raise ConflictResolutionError("Nothing changed: those items are no longer both open.")
    return keep_item_id, dropped
