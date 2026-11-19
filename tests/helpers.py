"""Shared test constants and helpers."""
from __future__ import annotations

import itertools
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from secretary.domain import ItemRow
from secretary.store import repo

TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 11, 18, 9, 0, tzinfo=TZ)  # Wed 18 Nov 2026, 09:00 HKT


def make_adder(conn: sqlite3.Connection):
    """Return add(...) that stores one raw item + one item and returns the item id."""
    counter = itertools.count(1)

    def add(*, title="Lab report", type_="deadline", due=NOW + timedelta(days=2),
            ext=None, body="", **fields) -> int:
        source_id = repo.upsert_source(conn, "ics", "canvas")
        raw_id, _ = repo.insert_raw_item(
            conn, source_id=source_id, external_id=ext or f"ext-{next(counter)}",
            title=title, body_text=body, url=None, fetched_at=NOW, label="simulated",
        )
        item = ItemRow(type=type_, title=title, evidence_quote="quote", due_at=due, **fields)
        return repo.insert_item(conn, raw_id, item, now=NOW)

    return add
