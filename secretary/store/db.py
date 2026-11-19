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
    return conn
