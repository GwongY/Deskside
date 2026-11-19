"""Plain data passed between collectors, pipeline and store."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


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
