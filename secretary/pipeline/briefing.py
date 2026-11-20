"""A 2-3 sentence opening line for the daily digest, written by the local model from checked facts.

The facts are rows already in SQLite (deadlines due within 72 hours, moved deadlines, flagged
messages, new opportunities, skipped mail). Titles come from mail, so the fact list is wrapped as
untrusted data. The reply is rejected, and the digest simply has no summary, when it:
- names a number that is not in the facts (a date, time or course code it made up),
- holds a link, a mention, a code mark or a marker, or is too long.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from secretary.llm.client import JsonLLM
from secretary.safety.untrusted import UNTRUSTED_RULES, wrap_untrusted
from secretary.store import repo

SOON = timedelta(hours=72)
MAX_CHARS = 400
_NUMBER = re.compile(r"\d+")
_FORBIDDEN = re.compile(r"https?://|www\.|@|`|<<<|>>>", re.IGNORECASE)


class Brief(BaseModel):
    summary: str


SYSTEM = (
    "You write a 2 to 3 sentence morning briefing for a university student.\n"
    "Use ONLY the facts given. Never add a date, time, course or task that is not in them.\n"
    "Lead with the most urgent deadline or a moved deadline; mention flagged messages if any.\n"
    "Under 60 words, plain sentences, no lists, no links, no markdown.\n"
) + UNTRUSTED_RULES


def _when(iso: str, time_known: int, tz: ZoneInfo) -> str:
    dt = datetime.fromisoformat(iso).astimezone(tz)
    return dt.strftime("%a %d %b %H:%M") if time_known else dt.strftime("%a %d %b")


def _label(row: sqlite3.Row) -> str:
    course = f" ({row['course']})" if row["course"] else ""
    return f"{row['title'][:80]}{course}"


def collect_facts(conn: sqlite3.Connection, *, now: datetime, tz: ZoneInfo) -> list[str]:
    """Fact lines, or [] when there is nothing worth a summary (no urgent or changed item)."""
    day_ago = now - timedelta(days=1)
    soon = [r for r in repo.items_due_between(conn, now, now + SOON) if r["type"] == "deadline"]
    moved = repo.recently_moved(conn, since=day_ago)
    flagged = repo.suspicious_items(conn, since=day_ago)
    if not (soon or moved or flagged):
        return []
    lines = [f"Today is {now.astimezone(tz):%a %d %b}."]
    lines += [f"Due soon: {_label(r)}, due {_when(r['due_at'], r['time_known'], tz)}." for r in soon[:5]]
    if len(soon) > 5:
        lines.append(f"Plus {len(soon) - 5} more deadlines due within 72 hours.")
    lines += [f"Moved: {_label(r)}, was {_when(r['previous_due_at'], r['time_known'], tz)}, "
              f"now {_when(r['due_at'], r['time_known'], tz)}." for r in moved[:3]]
    if flagged:
        lines.append(f"{len(flagged)} message(s) looked like an attack on the assistant and were not acted on.")
    if opps := repo.recent_items(conn, "opportunity", since=day_ago):
        lines.append(f"{len(opps)} new opportunity item(s).")
    return lines


def grounded(summary: str, facts: list[str]) -> bool:
    text = summary.strip()
    if not text or len(text) > MAX_CHARS or _FORBIDDEN.search(text):
        return False
    known = set(_NUMBER.findall("\n".join(facts)))
    return all(n in known for n in _NUMBER.findall(text))


def write_summary(llm: JsonLLM, facts: list[str]) -> str | None:
    """The checked summary, or None (no facts, model error, or a reply that failed the check)."""
    if not facts:
        return None
    try:
        reply = llm.complete_json(system=SYSTEM, user=wrap_untrusted("\n".join(facts), "digest:facts"),
                                  schema=Brief, step="briefing", max_tokens=300)
        text = " ".join(str(reply.summary).split())
    except Exception:  # noqa: BLE001 - the digest is sent without a summary instead
        return None
    return text if grounded(text, facts) else None
