"""Date fact-checking patterns and post-extraction deduplication. No model, no database.

Word-list post-rules (`period`, `event`, `invitation`) were removed after dev ablation showed
they cost 0 correct answers when disabled; the AI's own judgment (guided by `extract.py`'s
prompt and schema) now stands, while code keeps date fact-checking (`date_patterns`) and
deduplication (`apply_item_rules`).
"""
from __future__ import annotations

from calendar import month_abbr, month_name
from collections.abc import Callable
from datetime import date
from zoneinfo import ZoneInfo

from secretary.domain import ItemRow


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
