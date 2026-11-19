"""Simulated pages from JSON files, for demos and tests (Plan 2 adds Chrome collectors)."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from secretary.collectors.base import FetchedPage

_KEYS = ("kind", "source", "external_id", "title", "body", "url", "received")


def load_fixture_pages(directory: Path) -> list[FetchedPage]:
    pages: list[FetchedPage] = []
    for path in sorted(Path(directory).glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        missing = [k for k in _KEYS if k not in data]
        if missing:
            raise ValueError(f"{path.name}: missing key(s) {', '.join(missing)}")
        try:
            received = datetime.fromisoformat(data["received"])
        except (TypeError, ValueError):
            raise ValueError(f"{path.name}: received is not an ISO datetime") from None
        if received.tzinfo is None:
            raise ValueError(f"{path.name}: received must include a UTC offset")
        pages.append(FetchedPage(
            kind=data["kind"], source_name=data["source"], external_id=data["external_id"],
            title=data["title"], body_text=data["body"], url=data["url"], received=received,
        ))
    return pages
