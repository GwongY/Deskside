"""Reading dates that are written in a message, and removing doubles. No model, no database.

What a message means is the model's answer (`date_range`, `invited_only`, `type` in extract.py). Code only reads the
dates it points at: every written form of a day, and the first and last day of a period."""
from __future__ import annotations

import re
from calendar import month_abbr, month_name
from collections.abc import Callable
from datetime import date
from zoneinfo import ZoneInfo

from secretary.domain import ItemRow

MAX_PERIOD_DAYS = 200
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MON = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
        r"nov(?:ember)?|dec(?:ember)?)\b\.?")
_D = r"(?<!\d)\d{1,2}(?:st|nd|rd|th)?(?!\d)"
_WEEKDAY = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*|(?:星期|週|周|禮拜)?[一二三四五六日]"
_CLOCK = (r"\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.|noon)|\d{1,2}:\d{2}|noon|midnight|"
          r"(?:上午|早上|朝早|中午|下午|晚上|夜晚)?\s*\d{1,2}\s*[時时點点](?:半|\d{1,2}\s*分)?")


def _date_token(tag: str) -> str:
    """One written date, with its parts in groups named after `tag`."""
    return (rf"(?:(?P<y1{tag}>20\d\d)[-/.](?P<m1{tag}>\d{{1,2}})[-/.](?P<d1{tag}>\d{{1,2}})(?!\d)"
            rf"|(?:(?P<y2{tag}>20\d\d)\s*年\s*)?(?P<m2{tag}>\d{{1,2}})\s*月\s*(?P<d2{tag}>\d{{1,2}})\s*[日號号]"
            rf"|(?P<d3{tag}>{_D})\s*(?:of\s+)?(?P<m3{tag}>{_MON})(?:,?\s*(?P<y3{tag}>20\d\d))?"
            rf"|(?P<m4{tag}>\b{_MON})\s*(?P<d4{tag}>{_D})(?:,?\s*(?P<y4{tag}>20\d\d))?"
            rf"|(?<![\d/])(?P<d5{tag}>\d{{1,2}})/(?P<m5{tag}>\d{{1,2}})(?:/(?P<y5{tag}>20\d\d))?(?![\d/]))")


_NOISE = rf"(?:[\s,()（），]|{_WEEKDAY}|{_CLOCK}|\bat\b){{0,12}}"
_TO = r"(?:to|until|till|through|and\s+(?:ends?|closes?)(?:\s+on)?|-|–|—|~|至|到)"
_ONE_DATE_RE = re.compile(_date_token("x"), re.IGNORECASE)
_FULL_PERIOD_RE = re.compile(_date_token("a") + _NOISE + _TO + _NOISE + _date_token("b"), re.IGNORECASE)
_SHORT_PERIOD_RE = re.compile(rf"(?P<d0>{_D})\s*{_TO}\s*(?={_D}\s*(?:of\s+)?{_MON})" + _date_token("b"), re.IGNORECASE)
_AFTER_CLOCK_RE = re.compile(rf"^(?:[\s,()（），@]|{_WEEKDAY}|\bat\b|\bby\b){{0,8}}({_CLOCK})", re.IGNORECASE)


def date_patterns(d: date) -> tuple[str, ...]:
    """Every way the calendar date `d` is commonly written (ISO, D/M, DD Mon, Mon DD, 18th, M月D日)."""
    y, m, day = d.year, d.month, d.day
    mon = "|".join([month_abbr[m], month_name[m], *(["Sept"] if m == 9 else [])])
    return (
        rf"(?<!\d){y}[-/.]0?{m}[-/.]0?{day}(?!\d)",
        rf"(?<!\d)0?{day}[-/.]0?{m}(?:[-/.](?:{y}|{y % 100:02d}))?(?!\d)",
        rf"(?<!\d)0?{day}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{mon})\.?\b",
        rf"\b(?:{mon})\.?\s+0?{day}(?:st|nd|rd|th)?(?!\d)",
        rf"(?<!\d)0?{day}(?:st|nd|rd|th)\b",  # "Friday 18th": an ordinal day is never a coincidence
        rf"(?<!\d)0?{m}\s*月\s*0?{day}\s*[日號号]",
    )


def _token_day(m: re.Match[str], tag: str, near: date) -> date | None:
    for i in range(1, 6):
        if m.group(f"d{i}{tag}") is None:
            continue
        mon = m.group(f"m{i}{tag}")
        month = int(mon) if mon.isdigit() else _MONTHS.index(mon[:3].lower()) + 1
        day = int(re.match(r"\d+", m.group(f"d{i}{tag}"))[0])
        year = m.group(f"y{i}{tag}")
        try:
            got = date(int(year) if year else near.year, month, day)
            return got if year or got >= near else date(near.year + 1, month, day)
        except ValueError:
            return None
    return None


def written_dates(text: str, *, near: date) -> set[date]:
    """Every full date written in `text`; one without a year is the next one from `near` on."""
    return {d for m in _ONE_DATE_RE.finditer(text) if (d := _token_day(m, "x", near)) is not None}


def period_end(text: str, *, first: date | None, near: date) -> tuple[date, date, str] | None:
    """(first day, last day, the clock time written after it) of the period of dates written in `text`.

    Date reading only: whether a period is something to act within is the model's answer (`date_range`). With several
    periods in `text` the one starting on `first` is meant; when none does, None."""
    found: list[tuple[date, date, str]] = []
    for rx in (_FULL_PERIOD_RE, _SHORT_PERIOD_RE):
        for m in rx.finditer(text):
            last = _token_day(m, "b", near)
            if last is None:
                continue
            if rx is _FULL_PERIOD_RE:
                start = _token_day(m, "a", min(near, last))
                if start is not None and start > last:  # "31 Dec to 4 Jan 2027": the first year is the one before
                    start = _same_day_in(start, last.year if (start.month, start.day) <= (last.month, last.day) else last.year - 1)
            else:  # "23 - 24 January"
                day = int(re.match(r"\d+", m["d0"])[0])
                start = last.replace(day=day) if day < last.day else None
            if start is not None and 0 < (last - start).days <= MAX_PERIOD_DAYS:
                clock = _AFTER_CLOCK_RE.match(text[m.end():])
                found.append((start, last, clock[1] if clock else ""))
    same = [f for f in found if f[0] == first]
    pick = same or (found if len({f[:2] for f in found}) == 1 else [])
    return pick[0] if pick else None


def _same_day_in(d: date, year: int) -> date | None:
    try:
        return d.replace(year=year)
    except ValueError:
        return None


def apply_item_rules(
    items: list[ItemRow],
    text: str,
    *,
    tz: ZoneInfo,
    line_of: Callable[[str, str], str],
    clock_of: Callable[[str], tuple[int, int] | None],
    disabled_rules: frozenset[str] = frozenset(),
) -> tuple[list[ItemRow], int]:
    """Deduplicate extracted items without overriding the model's type, date, or invitation judgment."""
    del text, tz, line_of, clock_of, disabled_rules
    out: list[ItemRow] = []
    seen: set[tuple] = set()
    dropped = 0
    for it in items:
        key = (it.type, it.due_at, " ".join(it.title.casefold().split())) if it.due_at is not None else (id(it),)
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        out.append(it)
    return out, dropped
