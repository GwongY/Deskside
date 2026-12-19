"""Open the SQLite database. Every connection applies the (idempotent) schema and migrations."""
from __future__ import annotations

import sqlite3
import time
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


def _enable_wal(conn: sqlite3.Connection, *, attempts: int = 50, delay_s: float = 0.1) -> None:
    """Switching a brand-new file to WAL needs an exclusive lock and SQLite does not wait on the busy
    timeout for it: two threads opening a fresh database at once (dashboard start-up indexing plus the
    first request) would get 'database is locked'. Retry for up to ~5 s instead."""
    for i in range(attempts):
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or i == attempts - 1:
                raise
            time.sleep(delay_s)


def connect(path: Path | str) -> sqlite3.Connection:
    in_memory = str(path) == ":memory:"
    if not in_memory:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    from secretary.store import account_vault  # vault_body(id, body_text): bodies kept in per-account vaults
    account_vault.register(conn, path)
    conn.execute("PRAGMA foreign_keys = ON")
    if not in_memory:
        _enable_wal(conn)  # bot thread and collector thread can share the file
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn
