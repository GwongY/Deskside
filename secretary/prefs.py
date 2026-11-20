"""The owner's own choices: which mail to keep or skip, and when the daily routine runs.

Stored as JSON in the `setting` table so they can be changed from Discord without a restart.
Defaults come from Settings (.env). English terms match whole words, Chinese terms match
anywhere, case is ignored, and nothing here ever calls the LLM.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import time

from secretary.config import Settings
from secretary.store import repo

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_ALIASES = {"daily": "mon-sun", "everyday": "mon-sun", "weekdays": "mon-fri", "weekends": "sat-sun"}
MAX_TERMS = 50
MAX_TERM_LEN = 40


# ---------- interests ----------

@dataclass(frozen=True)
class Interests:
    keep: tuple[str, ...] = ()  # always keep mail/items mentioning these, even if they look like promo
    skip: tuple[str, ...] = ()  # never show mail/items mentioning these (unless a keep term also matches)


def _clean_terms(raw: str | list[str]) -> list[str]:
    parts = raw if isinstance(raw, list) else re.split(r"[,，;；\n]", raw)
    out = []
    for p in parts:
        t = re.sub(r"\s+", " ", p).strip().casefold()
        if t and len(t) <= MAX_TERM_LEN and t not in out:
            out.append(t)
    return out


def load_interests(conn: sqlite3.Connection) -> Interests:
    data = json.loads(repo.get_setting(conn, "interests", "{}") or "{}")
    return Interests(keep=tuple(data.get("keep", [])), skip=tuple(data.get("skip", [])))


def save_interests(conn: sqlite3.Connection, interests: Interests) -> None:
    repo.set_setting(conn, "interests", json.dumps(
        {"keep": list(interests.keep), "skip": list(interests.skip)}, ensure_ascii=False))


def update_interests(conn: sqlite3.Connection, *, keep: str = "", skip: str = "",
                     remove: str = "") -> Interests:
    """Add keep/skip terms (a term moves if it was in the other list) and remove terms."""
    cur = load_interests(conn)
    k, s = list(cur.keep), list(cur.skip)
    for t in _clean_terms(remove):
        k = [x for x in k if x != t]
        s = [x for x in s if x != t]
    for t in _clean_terms(keep):
        s = [x for x in s if x != t]
        if t not in k:
            k.append(t)
    for t in _clean_terms(skip):
        k = [x for x in k if x != t]
        if t not in s:
            s.append(t)
    new = Interests(keep=tuple(k[:MAX_TERMS]), skip=tuple(s[:MAX_TERMS]))
    save_interests(conn, new)
    return new


_ASCII_ALNUM = re.compile(r"[a-z0-9]")


def term_matches(term: str, low_text: str) -> bool:
    """English terms match whole words ("ai" does not match "said"); Chinese and other non-ASCII
    terms match anywhere, since Chinese has no spaces between words."""
    if not term:
        return False
    if not term.isascii():
        return term in low_text
    left = r"(?<![a-z0-9])" if _ASCII_ALNUM.match(term[0]) else ""
    right = r"(?![a-z0-9])" if _ASCII_ALNUM.match(term[-1]) else ""
    return re.search(left + re.escape(term) + right, low_text) is not None


def first_match(text: str, terms: tuple[str, ...]) -> str | None:
    low = text.casefold()
    return next((t for t in terms if term_matches(t, low)), None)


def interest_verdict(text: str, interests: Interests) -> tuple[str, str] | None:
    """('keep', term) or ('skip', term) when the owner's lists decide; None when they don't.
    Keep wins over skip: missing something wanted is worse than seeing one extra line."""
    if term := first_match(text, interests.keep):
        return "keep", term
    if term := first_match(text, interests.skip):
        return "skip", term
    return None


# ---------- routine ----------

@dataclass(frozen=True)
class Routine:
    digest_time: time
    digest_days: tuple[int, ...]   # 0 = Monday
    window_days: int               # how far ahead the digest looks
    opps_days: tuple[int, ...] = field(default=(0, 3))  # days the digest adds opportunities (Mon, Thu)


def parse_days(text: str) -> tuple[int, ...]:
    """'mon-fri', 'mon,thu', 'daily', 'weekends', 'none' -> sorted weekday numbers."""
    t = text.strip().casefold().replace(" ", "")
    if t in ("none", "never", "off"):
        return ()
    t = _DAY_ALIASES.get(t, t)
    days: set[int] = set()
    for part in t.split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            ia, ib = DAY_NAMES.index(a[:3]), DAY_NAMES.index(b[:3])
            days.update(range(ia, ib + 1) if ia <= ib else [*range(ia, 7), *range(0, ib + 1)])
        else:
            days.add(DAY_NAMES.index(part[:3]))
    return tuple(sorted(days))


def format_days(days: tuple[int, ...]) -> str:
    if not days:
        return "never"
    if days == tuple(range(7)):
        return "every day"
    if days == tuple(range(5)):
        return "Mon–Fri"
    return ", ".join(DAY_NAMES[d].title() for d in days)


def parse_clock(text: str) -> time:
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", text)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("time must look like 07:30")
    return time(int(m.group(1)), int(m.group(2)))


def default_routine(settings: Settings) -> Routine:
    return Routine(
        digest_time=settings.digest_time,
        digest_days=tuple(range(5)) if settings.digest_weekdays_only else tuple(range(7)),
        window_days=14,
    )


def load_routine(conn: sqlite3.Connection, settings: Settings) -> Routine:
    base = default_routine(settings)
    data = json.loads(repo.get_setting(conn, "routine", "{}") or "{}")
    return Routine(
        digest_time=parse_clock(data["digest_time"]) if "digest_time" in data else base.digest_time,
        digest_days=tuple(data.get("digest_days", base.digest_days)),
        window_days=int(data.get("window_days", base.window_days)),
        opps_days=tuple(data.get("opps_days", base.opps_days)),
    )


def update_routine(conn: sqlite3.Connection, settings: Settings, *, time_str: str | None = None,
                   days: str | None = None, window: int | None = None,
                   opps_days: str | None = None) -> Routine:
    """Validate everything first, then save; a bad value changes nothing (raises ValueError)."""
    cur = load_routine(conn, settings)
    new_time = parse_clock(time_str) if time_str else cur.digest_time
    try:
        new_days = parse_days(days) if days is not None else cur.digest_days
        new_opps = parse_days(opps_days) if opps_days is not None else cur.opps_days
    except ValueError:
        raise ValueError("days look like mon-fri, mon,thu, daily, weekends or none") from None
    new_window = cur.window_days if window is None else window
    if not 1 <= new_window <= 60:
        raise ValueError("window must be 1 to 60 days")
    new = Routine(digest_time=new_time, digest_days=new_days, window_days=new_window, opps_days=new_opps)
    data = asdict(new)
    data["digest_time"] = new.digest_time.strftime("%H:%M")
    repo.set_setting(conn, "routine", json.dumps(data))
    return new
