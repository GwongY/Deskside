"""Open the SQLite database. Every connection applies the (idempotent) schema."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from secretary.store.schema import SCHEMA


def connect(path: Path | str) -> sqlite3.Connection:
    in_memory = str(path) == ":memory:"
    if not in_memory:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if not in_memory:
        conn.execute("PRAGMA journal_mode = WAL")  # bot thread and collector thread can share the file
    conn.executescript(SCHEMA)
    # Older databases predate raw_item.extracted_at.
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(raw_item)")}
    if "extracted_at" not in cols:
        conn.execute("ALTER TABLE raw_item ADD COLUMN extracted_at TEXT")
        # Rows that already produced items were extracted before this column existed.
        conn.execute("UPDATE raw_item SET extracted_at = fetched_at "
                     "WHERE id IN (SELECT raw_item_id FROM item)")
        conn.commit()
    if "filtered_reason" not in cols:
        conn.execute("ALTER TABLE raw_item ADD COLUMN filtered_reason TEXT")
        conn.commit()
    return conn
