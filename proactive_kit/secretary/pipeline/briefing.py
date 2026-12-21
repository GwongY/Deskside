"""Proactive briefing engine: deadline-move detection, delta partitioning, grounded summaries,
and Discord-safe 3-section digest formatting.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from secretary.llm.client import JsonLLM

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_STOPWORDS = frozenset({"the", "a", "an", "of", "for", "to", "in", "on", "due", "deadline", "submission"})


class ExecutiveBrief(BaseModel):
    summary: str


@dataclass(frozen=True)
class DeadlineMove:
    old_item_id: int
    title: str
    course: str | None
    old_due_at: datetime
    new_due_at: datetime


@dataclass(frozen=True)
class DigestSections:
    attention: list[Mapping[str, Any]]        # 72h deadlines + moved deadlines + suspicious items
    new_since_last: list[Mapping[str, Any]]   # items created after last_digest_at (not in attention)
    opportunities: list[Mapping[str, Any]]    # active opportunities
    upcoming: list[Mapping[str, Any]]         # remaining active items in window


BRIEF_SYSTEM_PROMPT = (
    "You are a concise personal secretary writing a 2 to 3 sentence morning briefing for a university student.\n"
    "Rules:\n"
    "- Mention ONLY facts present in the verified JSON summary below. Never invent dates, times, or courses.\n"
    "- Lead with the most urgent deadline, moved deadline, or suspicious alert if any exists.\n"
    "- Keep it under 65 words, warm and direct, with no bullet points or markdown headers."
)


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(text.casefold()) if t not in _STOPWORDS}


def _parse_iso(val: str | datetime | None) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val
    return datetime.fromisoformat(val)


def _esc_discord(text: str) -> str:
    return (
        (text or "")
        .replace("@everyone", "@\u200beveryone")
        .replace("@here", "@\u200bhere")
        .replace("`", "'")
        .replace("*", "")
    )


def detect_deadline_change(
    *,
    title: str,
    course: str | None,
    due_at: datetime | None,
    existing_active: Sequence[Mapping[str, Any]],
) -> DeadlineMove | None:
    """Return a DeadlineMove if an active deadline for the same task now has a different due_at."""
    if due_at is None:
        return None
    new_toks = _tokens(title)
    if not new_toks:
        return None
    norm_course = (course or "").strip().casefold()

    for row in existing_active:
        if row.get("type") != "deadline" or row.get("status", "active") != "active":
            continue
        old_due = _parse_iso(row.get("due_at"))
        if old_due is None or old_due == due_at:
            continue
        old_course = str(row.get("course") or "").strip().casefold()
        if norm_course != old_course:
            continue
        old_toks = _tokens(str(row.get("title", "")))
        if not old_toks:
            continue
        overlap = len(new_toks & old_toks) / min(len(new_toks), len(old_toks))
        exact_match = new_toks == old_toks
        if exact_match or (norm_course and overlap >= 0.75):
            return DeadlineMove(
                old_item_id=int(row["id"]),
                title=title,
                course=course,
                old_due_at=old_due,
                new_due_at=due_at,
            )
    return None


def partition_digest_items(
    items: Sequence[Mapping[str, Any]],
    *,
    now: datetime,
    tz: ZoneInfo,
    last_digest_at: datetime | None = None,
    urgent_hours: int = 72,
) -> DigestSections:
    """Split active items into Dots/Duet-style priority sections."""
    horizon = now.astimezone(tz) + timedelta(hours=urgent_hours)
    last_ts = last_digest_at.astimezone(tz) if last_digest_at else None

    attention: list[Mapping[str, Any]] = []
    new_since_last: list[Mapping[str, Any]] = []
    opportunities: list[Mapping[str, Any]] = []
    upcoming: list[Mapping[str, Any]] = []

    for row in items:
        if row.get("type") == "noise" or row.get("status", "active") != "active":
            continue
        due = _parse_iso(row.get("due_at"))
        due_local = due.astimezone(tz) if due else None
        changed = _parse_iso(row.get("due_changed_at"))
        created = _parse_iso(row.get("created_at"))
        is_suspicious = bool(row.get("suspicious"))

        moved_recently = bool(changed and (last_ts is None or changed.astimezone(tz) > last_ts))
        due_soon = bool(
            row.get("type") == "deadline"
            and due_local is not None
            and now.astimezone(tz) <= due_local <= horizon
        )

        if is_suspicious or moved_recently or due_soon:
            attention.append(row)
        elif row.get("type") == "opportunity":
            opportunities.append(row)
        elif last_ts is not None and created is not None and created.astimezone(tz) > last_ts:
            new_since_last.append(row)
        else:
            upcoming.append(row)

    return DigestSections(
        attention=attention,
        new_since_last=new_since_last,
        opportunities=opportunities,
        upcoming=upcoming,
    )


def deterministic_summary(sections: DigestSections, *, filtered_count: int) -> str:
    """Zero-LLM fallback summary when LM Studio is busy or offline."""
    parts: list[str] = []
    if sections.attention:
        parts.append(f"{len(sections.attention)} item(s) need attention within 72 hours or changed recently")
    else:
        parts.append("No urgent deadlines in the next 72 hours")
    if sections.new_since_last:
        parts.append(f"{len(sections.new_since_last)} new item(s) arrived since your last brief")
    if sections.opportunities:
        parts.append(f"{len(sections.opportunities)} active opportunity item(s) to review")
    if filtered_count:
        parts.append(f"{filtered_count} promo mail(s) filtered out")
    return ". ".join(parts) + "."


def generate_executive_summary(
    llm: JsonLLM | None,
    sections: DigestSections,
    *,
    filtered_count: int,
    now: datetime,
    tz: ZoneInfo,
    private: bool = True,
) -> str:
    """Generate a grounded 2-3 sentence opening brief over verified SQLite rows only."""
    fallback = deterministic_summary(sections, filtered_count=filtered_count)
    if llm is None:
        return fallback
    if not (sections.attention or sections.new_since_last or sections.opportunities):
        return fallback

    def _compact(rows: Sequence[Mapping[str, Any]], limit: int = 5) -> list[str]:
        out = []
        for r in rows[:limit]:
            course = f"[{r['course']}] " if r.get("course") else ""
            due = f" (due {r['due_at']})" if r.get("due_at") else ""
            moved = " [MOVED]" if r.get("due_changed_at") else ""
            susp = " [SUSPICIOUS]" if r.get("suspicious") else ""
            out.append(f"{course}{r.get('title', '')}{due}{moved}{susp}")
        return out

    lines = [
        f"Today: {now.astimezone(tz).strftime('%Y-%m-%d %H:%M %Z')}",
        f"Needs attention ({len(sections.attention)}): " + "; ".join(_compact(sections.attention)),
        f"New since last brief ({len(sections.new_since_last)}): " + "; ".join(_compact(sections.new_since_last)),
        f"Opportunities ({len(sections.opportunities)}): " + "; ".join(_compact(sections.opportunities, 3)),
        f"Filtered promos: {filtered_count}",
    ]
    try:
        res = llm.complete_json(
            system=BRIEF_SYSTEM_PROMPT,
            user="\n".join(lines),
            schema=ExecutiveBrief,
            step="briefing",
            private=private,
        )
        text = res.summary.strip()
        if text and len(text) <= 450:
            return text
    except Exception:  # noqa: BLE001 - graceful deterministic fallback
        pass
    return fallback


def _fmt_due(row: Mapping[str, Any], tz: ZoneInfo) -> str:
    due = _parse_iso(row.get("due_at"))
    if not due:
        return ""
    local = due.astimezone(tz)
    return local.strftime("%a %d %b %H:%M") if row.get("time_known") else local.strftime("%a %d %b")


def format_delta_digest(
    sections: DigestSections,
    summary: str,
    *,
    tz: ZoneInfo,
    filtered_count: int,
    paused: bool = False,
    max_chars: int = 1950,
) -> str:
    """Render a Discord-safe 3-section delta brief within Discord's 2000-char limit."""
    lines: list[str] = ["**Morning Brief**"]
    if paused:
        lines.append("⏸ Collection is currently paused (`/resume` to restart).")
    lines.append(_esc_discord(summary))

    def _add_block(header: str, rows: Sequence[Mapping[str, Any]], limit: int) -> None:
        if not rows:
            return
        lines.append(f"\n**{header}**")
        for r in rows[:limit]:
            course = f"[{_esc_discord(str(r['course']))}] " if r.get("course") else ""
            due = _fmt_due(r, tz)
            due_part = f" — {due}" if due else ""
            tag = ""
            if r.get("suspicious"):
                tag = " ⚠️ SUSPICIOUS"
            elif r.get("due_changed_at"):
                tag = " 🔄 MOVED"
            lines.append(f"• `#{r['id']}` {course}{_esc_discord(str(r['title']))}{due_part}{tag}")
        if len(rows) > limit:
            lines.append(f"• …and {len(rows) - limit} more (`/week`)")

    _add_block("Needs Attention (72h & Changes)", sections.attention, 6)
    _add_block("New Since Last Brief", sections.new_since_last, 6)
    _add_block("Worth a Look (Opportunities)", sections.opportunities, 4)

    if filtered_count:
        lines.append(f"\n_Filtered {filtered_count} promo/noise mail(s) — `/skipped` to inspect._")

    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 24].rstrip() + "\n…(truncated, use `/week`)"
    return text
