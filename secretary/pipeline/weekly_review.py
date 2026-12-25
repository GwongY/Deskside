"""Sunday weekly review: done count, missed last 7 days, next 7 days load, and grounded local LLM recap."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from secretary.bot import messages
from secretary.config import Settings
from secretary.llm.client import JsonLLM
from secretary.pipeline import briefing
from secretary.safety.untrusted import UNTRUSTED_RULES, wrap_untrusted
from secretary.store import repo

WEEKLY_WEEKDAY = 6  # Sunday
WEEKLY_TIME = time(20, 0)
WEEKLY_GRACE = timedelta(minutes=30)


class WeeklySummary(BaseModel):
    summary: str


WEEKLY_SYSTEM_PROMPT = (
    "You write a warm, concise 2 to 3 sentence Sunday weekly review for a university student.\n"
    "Use ONLY numbers, courses, and item titles present in the verified facts below.\n"
    "Never invent numbers, never include URLs, @mentions, or backticks. Keep under 65 words.\n"
) + UNTRUSTED_RULES


def iso_week_key(now: datetime, tz: ZoneInfo) -> str:
    iso = now.astimezone(tz).isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def weekly_due(*, now: datetime, tz: ZoneInfo, last_week: str | None) -> bool:
    """True on Sundays from 20:00 to 20:30 local time, at most once per ISO week."""
    local = now.astimezone(tz)
    if local.weekday() != WEEKLY_WEEKDAY or last_week == iso_week_key(now, tz):
        return False
    scheduled = datetime.combine(local.date(), WEEKLY_TIME, tzinfo=tz)
    return scheduled <= local < scheduled + WEEKLY_GRACE


MAX_WEEKLY_GRADES = 5
WEEKLY_GRADES_SETTING = "override.weekly_grades"


def weekly_grades_enabled(conn: sqlite3.Connection, settings: object) -> bool:
    """True only when the owner turned `weekly_grades` on for Discord (off by default)."""
    raw = repo.get_setting(conn, WEEKLY_GRADES_SETTING)
    if raw is not None:
        try:
            return bool(json.loads(raw))
        except ValueError:
            return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(getattr(settings, "weekly_grades", False))


def _format_mark(row: sqlite3.Row) -> str:
    """Show the mark as the site gave it. Never computes a GPA, average, percentage, or prediction."""
    score = row["score"]
    possible = row["points_possible"]
    letter = str(row["grade"]).strip() if row["grade"] is not None else ""
    score_part = ""
    if score is not None:
        s_txt = f"{float(score):g}"
        if possible is not None:
            score_part = f"{s_txt}/{float(possible):g}"
        else:
            score_part = s_txt
        if letter and letter in (s_txt, score_part, str(score)):
            letter = ""
    if score_part and letter:
        return f"{score_part} ({letter})"
    return score_part or letter or "graded"


def _plain_summary(done_count: int, missed_count: int, next_count: int,
                   busiest_day: str | None, busiest_count: int, skipped_count: int) -> str:
    parts = [f"Done this week: {done_count}"]
    if missed_count:
        parts.append(f"{missed_count} deadline(s) passed in the last 7 days without being marked done")
    if next_count:
        peak = f" (busiest: {busiest_day}, {busiest_count})" if busiest_day else ""
        parts.append(f"{next_count} item(s) due in the next 7 days{peak}")
    else:
        parts.append("nothing due in the next 7 days")
    if skipped_count:
        parts.append(f"{skipped_count} mail(s) skipped")
    return ". ".join(parts) + "."


def build_weekly_review(
    conn: sqlite3.Connection,
    *,
    now: datetime,
    tz: ZoneInfo,
    llm: JsonLLM | None = None,
    show_grades: bool = True,
) -> str:
    """Build the weekly review message using UTC DB comparisons and local-time grouping."""
    week_ago = now - timedelta(days=7)
    week_ahead = now + timedelta(days=7)

    done_count = repo.done_count_since(conn, week_ago)
    missed = repo.missed_deadlines(conn, since=week_ago, until=now)
    upcoming = repo.items_due_between(conn, now, week_ahead)
    skipped_count = len(repo.filtered_raw_items(conn, since=week_ago))

    day_counts: Counter[str] = Counter()
    for r in upcoming:
        local_day = datetime.fromisoformat(r["due_at"]).astimezone(tz).strftime("%a %d %b")
        day_counts[local_day] += 1
    busiest_day, busiest_count = day_counts.most_common(1)[0] if day_counts else (None, 0)

    facts: list[str] = [
        f"Done this week: {done_count}",
        f"Past due, not marked done (last 7 days): {len(missed)}",
        f"Due in next 7 days: {len(upcoming)}",
        f"Busiest day: {busiest_day or 'none'} ({busiest_count})",
        f"Mail skipped this week: {skipped_count}",
    ]
    for r in missed[:5]:
        c = f"[{r['course']}] " if r["course"] else ""
        facts.append(f"Past due, not marked done: {c}{r['title']}")
    for r in upcoming[:6]:
        c = f"[{r['course']}] " if r["course"] else ""
        d = datetime.fromisoformat(r["due_at"]).astimezone(tz).strftime("%a %d %b")
        facts.append(f"Upcoming: {c}{r['title']} ({d})")

    opening = _plain_summary(done_count, len(missed), len(upcoming), busiest_day, busiest_count, skipped_count)
    if llm is not None:
        try:
            res = llm.complete_json(
                system=WEEKLY_SYSTEM_PROMPT,
                user=wrap_untrusted("\n".join(facts), "weekly:facts"),
                schema=WeeklySummary,
                step="weekly",
                private=True,
            )
            cand = res.summary.strip()
            if cand and briefing.grounded(cand, facts):
                opening = cand
        except Exception:  # noqa: BLE001 - fall back to plain deterministic sentence
            pass

    lines = ["**Weekly Review**", f"🧠 {messages.esc(opening)}"]
    if missed:
        lines.append("\n**Past due, not marked done (last 7 days)**")
        for r in missed[:5]:
            c = f"[{messages.esc(r['course'])}] " if r["course"] else ""
            d = datetime.fromisoformat(r["due_at"]).astimezone(tz).strftime("%a %d %b")
            lines.append(f"• `#{r['id']}` {c}{messages.esc(r['title'])} — {d}")
    if upcoming:
        lines.append("\n**Next 7 days**")
        for r in upcoming[:6]:
            c = f"[{messages.esc(r['course'])}] " if r["course"] else ""
            d = datetime.fromisoformat(r["due_at"]).astimezone(tz).strftime("%a %d %b")
            lines.append(f"• `#{r['id']}` {c}{messages.esc(r['title'])} — {d}")
        if busiest_day:
            lines.append(f"• Busiest day: **{busiest_day}** ({busiest_count})")
    if show_grades:
        # Written strictly by code and never included in `facts` sent to the model.
        new_grades = repo.new_grades_between(conn, week_ago, now)
        if new_grades:
            lines.append("\n**New grades this week**")
            for g in new_grades[:MAX_WEEKLY_GRADES]:
                course = messages.esc(g["course_name"])
                title = messages.esc(g["title"])
                mark = messages.esc(_format_mark(g))
                lines.append(f"• [{course}] {title}: {mark}")
            if len(new_grades) > MAX_WEEKLY_GRADES:
                lines.append(f"• …and {len(new_grades) - MAX_WEEKLY_GRADES} more.")
    lines.append(f"\n_Done this week: {done_count} · Mail skipped: {skipped_count}_")
    return messages.fit_message("\n".join(lines))


def scheduled_weekly(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime,
    llm: JsonLLM | None = None,
) -> str | None:
    """Return weekly review text if due now and not paused (recording this ISO week), else None."""
    if repo.is_paused(conn):
        return None
    if not weekly_due(now=now, tz=settings.tz, last_week=repo.get_setting(conn, "last_weekly_review")):
        return None
    text = build_weekly_review(
        conn, now=now, tz=settings.tz, llm=llm, show_grades=weekly_grades_enabled(conn, settings)
    )
    repo.set_setting(conn, "last_weekly_review", iso_week_key(now, settings.tz))
    return text
