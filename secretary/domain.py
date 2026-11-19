"""Plain data passed between collectors, pipeline and store."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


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
