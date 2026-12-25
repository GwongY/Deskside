"""Dates and item numbers in a reply, held against what the task really saw. Code only.

A date or number no step showed is worth a second look, and "today (29 December)" is wrong on every other day."""
from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# with a capital, so that "step 3 may take a while" is not the third of May
_MON = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|"
        r"Nov(?:ember)?|Dec(?:ember)?)\b")
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DATE_RE = re.compile(
    rf"(?<![\d-])(?P<iy>20\d\d)-(?P<im>\d\d)-(?P<id>\d\d)(?!\d)"
    rf"|(?<![\d:/#.-])(?:(?P<d0>{_DAY})\s*(?:-|\u2013|\u2014|to|and|&)\s*)?(?P<d>{_DAY})\s+(?:of\s+)?(?P<m>{_MON})"
    rf"|\b(?P<m2>{_MON})\s+(?P<d2>{_DAY})(?!\d|:)"
    r"|(?P<cm>\d{1,2})\s*\u6708\s*(?P<cd>\d{1,2})\s*[\u65e5\u865f]")
_ITEM_RE = re.compile(r"#(\d{2,})\b")  # "#1 priority" is no item number
_WEEKDAY = r"(?:(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day\W{0,3})?"
_TODAY_BEFORE_RE = re.compile(rf"\btoday\W{{1,5}}{_WEEKDAY}$|\u4eca[\u65e5\u5929]\W{{0,3}}$", re.I)  # "today (29 December"
_TODAY_AFTER_RE = re.compile(r"^(?:\s+20\d\d)?\s*(?:\(\s*|,\s*|[\u2013\u2014-]\s*)(?:which\s+is\s+)?(?:today\b(?!\s*(?:I|we|you)\b)|\u4eca[\u65e5\u5929])", re.I)
WRONG_TODAY = "Today's date"
NOT_SEEN = "Dates and item numbers seen"


def _days(text: str) -> Iterator[tuple[int, int, re.Match[str]]]:
    for m in _DATE_RE.finditer(text or ""):
        if m["iy"]:
            pairs = [(m["id"], int(m["im"]))]
        elif m["m"]:
            month = _MONTHS.index(m["m"][:3].lower()) + 1
            pairs = [(d, month) for d in (m["d0"], m["d"]) if d]
        elif m["m2"]:
            pairs = [(m["d2"], _MONTHS.index(m["m2"][:3].lower()) + 1)]
        else:
            pairs = [(m["cd"], int(m["cm"]))]
        for d, month in pairs:
            day = int(re.match(r"\d+", d)[0])
            if 1 <= day <= 31 and 1 <= month <= 12:
                yield day, month, m


def never_seen(answer: str, seen: str, today: date | None = None) -> list[str]:
    """Dates (day and month) and item numbers in the reply that nothing in `seen` holds."""
    known = {(d, mo) for d, mo, _ in _days(seen)} | ({(today.day, today.month)} if today else set())
    out = [f"{d} {_MONTHS[mo - 1].title()}" for d, mo, _ in _days(answer) if (d, mo) not in known]
    ids = set(_ITEM_RE.findall(seen or ""))
    return list(dict.fromkeys(out + [f"#{n}" for n in _ITEM_RE.findall(answer or "") if n not in ids]))


_TO_RE = re.compile(r"^(?:\s+20\d\d)?\s*(?:to|until|till|through|and\s+ends?(?:\s+on)?|-|\u2013|\u2014|\u81f3|\u5230)\s*$", re.I)


def period(text: str) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """The first "from 31 December 2026 to 4 January 2027" in the text, as two (day, month) pairs."""
    days = list(_days(text))
    for (d1, m1, a), (d2, m2, b) in zip(days, days[1:]):
        if (d1, m1) != (d2, m2) and (a is b or _TO_RE.match(text[a.end():b.start()])):
            return (d1, m1), (d2, m2)
    return None


def wrong_today(answer: str, today: date) -> list[date]:
    """The days the reply calls today although they are not."""
    out: list[date] = []
    text = (answer or "").replace("*", "")
    for d, mo, m in _days(text):
        if (d, mo) == (today.day, today.month) or not (
                _TODAY_BEFORE_RE.search(text[max(0, m.start() - 30):m.start()]) or _TODAY_AFTER_RE.search(text[m.end():m.end() + 30])):
            continue
        near = []
        for y in (today.year - 1, today.year, today.year + 1):
            try:
                near.append(date(y, mo, d))
            except ValueError:  # 29 February
                continue
        if near:
            out.append(min(near, key=lambda x: abs((x - today).days)))
    return list(dict.fromkeys(out))


def _say(d: date) -> str:
    return f"{d.day} {d:%B}"


def right_today(answer: str, today: date) -> str:
    """One sentence that puts a wrong "today" right, or ""."""
    said = []
    for d in wrong_today(answer, today):
        n = (d - today).days
        said.append(f"{_say(d)} {'is' if n > 0 else 'was'} "
                    + (("tomorrow" if n > 0 else "yesterday") if abs(n) == 1 else f"in {n} days" if n > 0 else f"{-n} days ago"))
    return f"Correction: today is {_say(today)}. {'; '.join(said)}." if said else ""
