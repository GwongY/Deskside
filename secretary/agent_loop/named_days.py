"""The date of a Hong Kong holiday whose name stands in the owner's words ("Christmas", "聖誕節", "年初二"), worked out by code.

A small model reads "聖誕節" as 24 December. Names and dates come from the `holidays` package, in English and Chinese, without network.
The note states when the holiday is and nothing about what the owner wants, so it also helps with "the day before Christmas".
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from functools import lru_cache

import holidays

_AFTER = re.compile(r"^the day following (?:the )?|翌日$", re.I)  # "中秋節翌日" is a holiday, 中秋節 itself is not
_NOT_ITSELF = re.compile(r"observed|補假|^the first weekday after|後第一個", re.I)
_CHINESE = re.compile(r"[\u4e00-\u9fff]")


@lru_cache(maxsize=4)
def _days(year: int) -> dict[str, tuple[date, ...]]:
    """Name -> its dates from the year before to the year after."""
    found: dict[str, set[date]] = {}
    for language in ("en_US", "en_HK", "zh_HK"):
        for day, names in holidays.HK(years=[year - 1, year, year + 1], language=language, categories=holidays.HK.supported_categories).items():
            for name in names.split("; "):
                if _NOT_ITSELF.search(name):
                    continue
                real = _AFTER.sub("", name)
                found.setdefault(real, set()).add(day - timedelta(days=1) if real != name else day)
    return {n: tuple(sorted(d)) for n, d in found.items()}


def _ways_to_say(name: str) -> tuple[str, ...]:
    if _CHINESE.search(name):
        short = re.sub(r"^農曆|[節日]$", "", name)
        return (name, short) if len(short) >= 2 else (name,)
    short = re.sub(r"^The | (?:Day|Festival)$", "", name)
    return (name, short) if len(short) >= 9 else (name,)


def day_note(request: str, today: date) -> str:
    """When the holidays named in the request were and will be, or ""."""
    said = " ".join((request or "").replace("\u2019", "'").split()).casefold()
    hits: dict[str, tuple[date, ...]] = {}
    for name, dates in _days(today.year).items():
        for way in _ways_to_say(name):
            pattern = re.escape(way.casefold())
            if re.search(pattern if _CHINESE.search(way) else rf"\b{pattern}\b", said):
                hits[way] = dates
                break
    out, seen = [], set()
    for way in sorted(hits, key=len, reverse=True):  # "Chinese New Year" before a shorter name inside it
        dates = hits[way]
        if dates in seen or any(way in longer for longer in hits if longer != way):
            continue
        seen.add(dates)
        last = max((d for d in dates if d < today), default=None)
        coming = min((d for d in dates if d > today), default=None)
        say = ["it is today"] if today in dates else []
        say += [f"last {_say(last)}"] if last else []
        say += [f"next {_say(coming)}"] if coming else []
        out.append(f"{way}: {', '.join(say)}")
    return "; ".join(out[:3])


def _say(d: date) -> str:
    return f"{d:%A} {d.day} {d:%B %Y}"
