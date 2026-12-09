"""Plain data passed between collectors, pipeline and store."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

ItemType = Literal[
    "academic_deadline",
    "admin_action",
    "schedule_change",
    "optional_event",
    "opportunity",
]

COURSE_CODE_RE = re.compile(r"^[A-Z]{2,5}\d{3,4}[A-Z]?$")


def normalize_course_code(value: str | None) -> str | None:
    """Normalize a course code (e.g. ' comp 2011 ') to uppercase or return None if invalid."""
    if not value:
        return None
    cleaned = re.sub(r"\s+", "", value).strip().upper()
    if COURSE_CODE_RE.fullmatch(cleaned):
        return cleaned
    return None


@dataclass(frozen=True)
class Opportunity:
    name: str
    organiser: str | None = None
    official_url: str | None = None
    deadline: datetime | None = None
    deadline_time_known: bool = False
    eligibility: list[str] = field(default_factory=list)
    deliverables: list[str] = field(default_factory=list)
    prizes: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    missing_items: list[str] = field(default_factory=list)
    fit_score: float | None = None
    fit_reason: str | None = None
    status: str = "new"  # new | interested | registered | submitted | result | dropped
    id: int | None = None
    item_id: int | None = None


@dataclass(frozen=True)
class ItemRow:
    """One extracted fact, ready to store. due_at must be timezone-aware."""

    type: str  # deadline | event | mark | announcement | opportunity | noise
    title: str
    evidence_quote: str
    course: str | None = None
    due_at: datetime | None = None
    time_known: bool = True
    weight: str | None = None
    confidence: float = 1.0
    suspicious: bool = False
    item_type: ItemType = "academic_deadline"
    is_mandatory: bool = True
    due_date: str | None = None
    due_time: str | None = None


@dataclass(frozen=True)
class RunLogEntry:
    started: datetime
    finished: datetime
    step: str
    model: str | None
    ms: int
    tokens_in: int | None = None
    tokens_out: int | None = None
    error: str | None = None
