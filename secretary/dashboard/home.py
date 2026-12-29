"""Data for the dashboard home screen (`GET /api/home`): this week, the next deadline, a short briefing.

No model is involved. The week list uses the same query and visibility rules as the Discord digest
(`repo.items_due_between` + `messages.visible`), and the briefing sentence is built from those rows.
Every digit in it comes from an item title, and `briefing.grounded` double-checks that.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from secretary.bot.messages import visible
from secretary.config import Settings
from secretary.dashboard.setup_status import connected
from secretary.pipeline import briefing, calendar_book, deadlines, item_care, mail_warn, proactive, reminders, uncertainty
from secretary.prefs import load_interests
from secretary.store import repo

WEEK_DAYS = 7
DEADLINE_LOOKAHEAD_DAYS = 365
_CLASS_WORDS = re.compile(r"\b(lecture|lab|laboratory|tutorial|class|seminar|practical|workshop|clinic|studio)\b",
                          re.IGNORECASE)
_NUMBER_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_UNSAFE_TITLE = re.compile(r"[<>@`\r\n]|https?://|www\.", re.IGNORECASE)


def _kind(row: sqlite3.Row) -> str:
    if row["type"] == "deadline":
        return "deadline"
    return "class" if _CLASS_WORDS.search(row["title"] or "") else "event"


def _local(iso: str, settings: Settings) -> datetime:
    return datetime.fromisoformat(iso).astimezone(settings.tz)


def _day_part(dt: datetime) -> str:
    h = dt.hour
    return "morning" if h < 12 else "afternoon" if h < 17 else "evening" if h < 21 else "night"


def _when(dt: datetime, now: datetime, *, with_part: bool) -> str:
    days = (dt.date() - now.date()).days
    day = "today" if days == 0 else "tomorrow" if days == 1 else f"on {dt:%A}"
    if not with_part:
        return day
    if days == 0:
        return "tonight" if _day_part(dt) == "night" else f"this {_day_part(dt)}"
    return f"{day} {_day_part(dt)}"


def _count_word(n: int) -> str:
    return _NUMBER_WORDS[n] if n < len(_NUMBER_WORDS) else str(n)


def _title_for_sentence(title: str) -> str:
    t = re.sub(r"\s+", " ", title or "").strip()
    t = re.sub(r"\s+due$", "", t, flags=re.IGNORECASE)
    return "" if _UNSAFE_TITLE.search(t) else t[:60]


def build_briefing(rows: list[sqlite3.Row], next_deadline: sqlite3.Row | None, *, now: datetime,
                   settings: Settings) -> str | None:
    """A deterministic one or two sentence summary, or None when there is nothing to say."""
    sentences: list[str] = []
    facts: list[str] = []  # everything a digit in the text may come from

    sessions = [r for r in rows if _kind(r) != "deadline"]
    if sessions:
        first_day = _local(sessions[0]["due_at"], settings).date()
        same_day = [r for r in sessions if _local(r["due_at"], settings).date() == first_day]
        local = [_local(r["due_at"], settings) for r in same_day]
        n = len(same_day)
        noun = "class" if all(_kind(r) == "class" for r in same_day) else "event"
        noun = noun if n == 1 else ("classes" if noun == "class" else "events")
        parts = {_day_part(d) for d, r in zip(local, same_day) if r["time_known"]}
        part_text = next(iter(parts)) if len(parts) == 1 else ""
        days = (first_day - now.date()).days
        day = "today" if days == 0 else "tomorrow" if days == 1 else f"on {local[0]:%A}"
        words = f"{_count_word(n).capitalize()} {noun} {day}" + (f" {part_text}" if part_text else "")
        sentences.append(words + ".")
        facts.append(str(n))

    deadline_sentence = ""
    title = ""
    if next_deadline is not None:
        when = _when(_local(next_deadline["due_at"], settings), now, with_part=bool(next_deadline["time_known"]))
        title = _title_for_sentence(next_deadline["title"])
        due = "is" if "life_kind" in next_deadline.keys() and next_deadline["life_kind"] == "appointment" else "is due"
        deadline_sentence = f"{title} {due} {when}." if title else f"Your next deadline is due {when}."
        sentences.append(deadline_sentence)
        facts.append(title)

    moved = [r for r in rows if "previous_due_at" in r.keys() and r["previous_due_at"]]
    if moved:
        sentences.append(f"{_count_word(len(moved)).capitalize()} item{'s' if len(moved) != 1 else ''} moved this week.")
        facts.append(str(len(moved)))

    if not sentences:
        return None
    text = " ".join(sentences)
    if briefing.grounded(text, facts):
        return text
    # a title carried something the check refuses: say it without the title instead
    if deadline_sentence and title:
        when = _when(_local(next_deadline["due_at"], settings), now, with_part=False)
        sentences[sentences.index(deadline_sentence)] = f"Your next deadline is due {when}."
        text = " ".join(sentences)
        return text if briefing.grounded(text, [f for f in facts if f != title]) else None
    return None


def source_brief(conn: sqlite3.Connection, item_id: int, settings: Settings) -> dict[str, Any]:
    """The "from: Blackboard, 3 Dec" line and the disagreement badge for one row (SQLite only).
    The label can hold a sender name from a mail: the page shows it with textContent only."""
    prov = repo.item_provenance(conn, item_id)
    if prov is None:
        return {"source_label": None, "source_group": None, "received_at": None, "conflict_count": 0,
                "uncertainty": {"level": "sure", "reasons": [], "codes": []}}
    return {
        "source_label": prov["source_label"], "source_group": prov["source_group"],
        "received_at": _local(prov["received_at"], settings).isoformat() if prov["received_at"] else None,
        "conflict_count": len(deadlines.find_conflicts(conn, item_id, tz=settings.tz)),
        "uncertainty": uncertainty.assess(conn, item_id, tz=settings.tz).as_dict(),  # fixed sentences, no mail text
    }


def build_home(conn: sqlite3.Connection, settings: Settings, *, now: datetime,
               quarantine_count: int,
               health_suggestion: dict[str, Any] | None = None) -> dict[str, Any]:
    interests = load_interests(conn)
    rows, also = item_care.one_each(conn, visible(repo.items_due_between(conn, now, now + timedelta(days=WEEK_DAYS)), interests),
                                    tz=settings.tz)
    upcoming = visible(repo.items_due_between(conn, now, now + timedelta(days=DEADLINE_LOOKAHEAD_DAYS)), interests)
    deadline_row = next((r for r in upcoming if r["type"] == "deadline"), None)

    next_deadline = None
    if deadline_row is not None:
        source = repo.item_with_source(conn, deadline_row["id"])
        quote = (deadline_row["evidence_quote"] or "").strip()
        next_deadline = {
            "item_id": deadline_row["id"],
            "title": deadline_row["title"],
            "course": deadline_row["course"],
            "due_at": _local(deadline_row["due_at"], settings).isoformat(),
            "quote": quote or None,
            "source": source["source_name"] if source else None,
            "note": item_care.extra(conn, int(deadline_row["id"]))["note"],
            "remind": reminders.of_item(conn, int(deadline_row["id"])),
            **source_brief(conn, int(deadline_row["id"]), settings),
        }
    week = [{
        "item_id": r["id"], "title": r["title"], "kind": _kind(r),
        "start": _local(r["due_at"], settings).isoformat(),
        "moved_from": _local(r["previous_due_at"], settings).isoformat() if r["previous_due_at"] else None,
        "also_in": also.get(int(r["id"]), []), "note": item_care.extra(conn, int(r["id"]))["note"],
        "remind": reminders.of_item(conn, int(r["id"])),
        **source_brief(conn, int(r["id"]), settings),
    } for r in rows]
    local = now.astimezone(settings.tz)
    listed = {(w["title"].casefold(), w["start"]) for w in week}
    week += [{"title": o.title, "kind": "event", "start": o.start.isoformat(), "all_day": o.all_day, "moved_from": None}
             for o in calendar_book.expand(conn, start=local, end=local + timedelta(days=WEEK_DAYS))
             if not o.suspicious and (o.title.casefold(), o.start.isoformat()) not in listed]
    week.sort(key=lambda w: datetime.fromisoformat(w["start"]))
    week_counts = repo.week_fact_counts(conn, since=now - timedelta(days=WEEK_DAYS))
    week_counts["clashes_found"] = len(calendar_book.clashes(conn, now=now, tz=settings.tz, days=WEEK_DAYS))
    return {
        "now": now.astimezone(settings.tz).isoformat(timespec="seconds"),
        "data_label": settings.data_label,
        "page_width": settings.page_width,  # wide | normal: the middle column
        "look": {"theme": settings.theme, "water": settings.water},
        "briefing": build_briefing(rows, deadline_row, now=now.astimezone(settings.tz), settings=settings),
        "next_deadline": next_deadline,
        "week": week,
        "quarantine_count": quarantine_count,
        # off | drafts | send: what the Trust pane says about outgoing email (never the account name)
        "email_send_mode": settings.email_send_mode,
        "offline_mode": bool(getattr(settings, "offline_mode", False)),
        "connected": connected(settings, conn),  # false: Home says what to connect, not "Nothing due soon"
        # what was removed from mail before the model read it, last 7 days (counts only)
        "cleaned_week": repo.cleaning_totals(conn, since=now - timedelta(days=7)),
        "week_facts": week_counts,  # messages read, things to do found, warnings shown, clashes found
        "proactive": proactive.home_proactive(conn, settings, now=now),
        "questions": mail_warn.open_questions(conn),  # held messages that need the owner's yes or no
        "careful_lines": mail_warn.open_careful_lines(conn),  # one-line AI careful notices
        "health_suggestion": health_suggestion,
    }
