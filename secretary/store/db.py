"""Open the SQLite database. Every connection applies the (idempotent) schema and migrations."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from secretary.store.schema import MIGRATIONS, SCHEMA


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, definition in MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column in cols:
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        if (table, column) == ("raw_item", "extracted_at"):
            # Rows that already produced items were extracted before this column existed.
            conn.execute("UPDATE raw_item SET extracted_at = fetched_at "
                         "WHERE id IN (SELECT raw_item_id FROM item)")
    # Ensure FTS5 index matches existing items when upgrading an older database
    item_cnt = conn.execute("SELECT COUNT(*) FROM item").fetchone()[0]
    fts_cnt = conn.execute("SELECT COUNT(*) FROM item_fts").fetchone()[0]
    if item_cnt and fts_cnt != item_cnt:
        conn.execute("INSERT INTO item_fts(item_fts) VALUES ('rebuild')")
    conn.commit()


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
    _migrate(conn)
    return conn
