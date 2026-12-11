"""What every collector returns: one fetched page or message as plain text."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class FetchedPage:
    kind: str  # outlook | blackboard | canvas | web
    source_name: str
    external_id: str
    title: str
    body_text: str
    url: str | None
    received: datetime  # timezone-aware
    meta: dict | None = None  # mail only: link hosts, Reply-To domain, attachment names (see safety/phishing.py)

    def __post_init__(self) -> None:
        if self.received.tzinfo is None:
            raise ValueError("received must be timezone-aware")
