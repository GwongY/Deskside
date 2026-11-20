"""Notice when a deadline moves: a new item for the same task with a different due time.

Deliberately strict, because a false "moved" hides a real deadline:
- both items must have the same course code, or, with no course, exactly the same title words;
- identifiers must match exactly: numbers ("Lab 2", "Week 10") and the label after words like
  "part" or "section" ("Part A" vs "Part B"), so two parts of one assignment are never merged;
- with a course, at least 75% of the longer title's remaining words must be shared;
- items from the same message are never compared with each other.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime

from secretary.domain import ItemRow
from secretary.store import repo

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


def record_move_if_any(conn: sqlite3.Connection, *, raw_item_id: int, new_item_id: int, item: ItemRow,
                       now: datetime) -> bool:
    """If `item` is an earlier deadline with a new due time, link them (no commit). Returns True if moved."""
    if item.type != "deadline" or item.due_at is None:
        return False
    for old in repo.deadline_candidates(conn, raw_item_id=raw_item_id, exclude_item_id=new_item_id):
        if not same_task(item.title, item.course, old["title"], old["course"]):
            continue
        old_due = datetime.fromisoformat(old["due_at"])
        if old_due == item.due_at:
            return False  # same task, same time: a repeat, not a move
        repo.mark_deadline_moved(conn, new_item_id=new_item_id, old_item_id=old["id"],
                                 old_due_iso=old["due_at"], now=now)
        return True
    return False
