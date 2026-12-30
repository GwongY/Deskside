"""Open the SQLite database. Every connection applies the (idempotent) schema and migrations."""
from __future__ import annotations

import sqlite3
import time
from contextvars import ContextVar
from pathlib import Path

from secretary.store.schema import MIGRATIONS, SCHEMA


def _widen_site_kinds(conn: sqlite3.Connection) -> None:
    """Databases made before the "outlook" site kind (21 Dec 2026) have a CHECK that refuses it. SQLite cannot
    change a CHECK, so the site table is rebuilt once with the same rows (SQLite's documented 12-step way:
    foreign keys off, copy, drop, rename, check, foreign keys on)."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'site'").fetchone()
    if row is None or "'outlook'" in (row[0] or ""):
        return
    new_sql = row[0].replace("'brightspace','generic')", "'brightspace','generic','outlook')", 1)
    if new_sql == row[0]:
        return  # not the shape we know: leave it alone
    new_sql = new_sql.replace("CREATE TABLE site", "CREATE TABLE site_widen_tmp", 1).replace(
        "CREATE TABLE IF NOT EXISTS site", "CREATE TABLE site_widen_tmp", 1)
    cols = ", ".join(r[1] for r in conn.execute("PRAGMA table_info(site)"))
    conn.commit()
    before = {tuple(r) for r in conn.execute("PRAGMA foreign_key_check")}  # only new breaks count
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN")
        conn.execute(new_sql)
        conn.execute(f"INSERT INTO site_widen_tmp ({cols}) SELECT {cols} FROM site")
        conn.execute("DROP TABLE site")
        conn.execute("ALTER TABLE site_widen_tmp RENAME TO site")
        if {tuple(r) for r in conn.execute("PRAGMA foreign_key_check")} - before:
            raise sqlite3.IntegrityError("site rebuild broke a foreign key")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _widen_friend_rule_topics(conn: sqlite3.Connection) -> None:
    """Widen friend_rule.topic CHECK constraint for opt-in topics added on 25 Dec 2026."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'friend_rule'").fetchone()
    if row is None or "'grades'" in (row[0] or ""):
        return
    new_sql = row[0].replace(
        "'course_deadlines','other')",
        "'course_deadlines','courses','grades','study_plan','profile','notes','other')",
        1,
    )
    if new_sql == row[0]:
        return
    new_sql = new_sql.replace("CREATE TABLE friend_rule", "CREATE TABLE friend_rule_widen_tmp", 1).replace(
        "CREATE TABLE IF NOT EXISTS friend_rule", "CREATE TABLE friend_rule_widen_tmp", 1)
    cols = ", ".join(r[1] for r in conn.execute("PRAGMA table_info(friend_rule)"))
    conn.commit()
    before = {tuple(r) for r in conn.execute("PRAGMA foreign_key_check")}
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN")
        conn.execute(new_sql)
        conn.execute(f"INSERT INTO friend_rule_widen_tmp ({cols}) SELECT {cols} FROM friend_rule")
        conn.execute("DROP TABLE friend_rule")
        conn.execute("ALTER TABLE friend_rule_widen_tmp RENAME TO friend_rule")
        if {tuple(r) for r in conn.execute("PRAGMA foreign_key_check")} - before:
            raise sqlite3.IntegrityError("friend_rule rebuild broke a foreign key")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _keep_usage_logs(conn: sqlite3.Connection) -> None:
    """The daily-limit logs used to be deleted with their group: rebuild them without that foreign key."""
    for table, index in (("claude_call_log", "ix_claude_call_log_ts"), ("muse_wake_log", "ix_muse_wake_log_ts")):
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()[0]
        link = " REFERENCES friend_group(id) ON DELETE CASCADE"
        if link not in sql:
            continue
        new_sql = sql.replace(link, "").replace(table, f"{table}_tmp", 1)
        cols = ", ".join(r[1] for r in conn.execute(f"PRAGMA table_info({table})"))
        conn.commit()
        conn.execute("BEGIN")  # nothing references these tables, so they can be swapped with foreign keys on
        try:
            conn.execute(new_sql)
            conn.execute(f"INSERT INTO {table}_tmp ({cols}) SELECT {cols} FROM {table}")
            conn.execute(f"DROP TABLE {table}")
            conn.execute(f"ALTER TABLE {table}_tmp RENAME TO {table}")
            conn.execute(f"CREATE INDEX {index} ON {table}(ts)")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


def _migrate(conn: sqlite3.Connection) -> None:
    _widen_site_kinds(conn)
    _widen_friend_rule_topics(conn)
    _keep_usage_logs(conn)
    for table, column, definition in MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column in cols:
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        if (table, column) == ("raw_item", "extracted_at"):
            # Rows that already produced items were extracted before this column existed.
            conn.execute("UPDATE raw_item SET extracted_at = fetched_at "
                         "WHERE id IN (SELECT raw_item_id FROM item)")
        elif (table, column) == ("grade", "first_seen_at"):
            # Grades that already existed before this update must not all count as new this week.
            conn.execute("UPDATE grade SET first_seen_at = '1970-01-01T00:00:00+00:00' "
                         "WHERE first_seen_at IS NULL")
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


def is_encrypted_db(path: Path | str) -> bool:
    from secretary.store import finance_db

    p = Path(path)
    return p.is_file() and p.stat().st_size >= 16 and not finance_db.is_plaintext_sqlite(p)


# True inside a scheduled task (secretary/scheduled.py): every database opened there can be read and not written.
READ_ONLY: ContextVar[bool] = ContextVar("db_read_only", default=False)
# Set to True by tests/conftest.py to skip fsyncs on throwaway test databases.
_TEST_SYNC_OFF = False


def connect(path: Path | str) -> sqlite3.Connection:
    conn = _connect(path)
    if READ_ONLY.get():
        conn.execute("PRAGMA query_only = ON")
    return conn


def _connect(path: Path | str) -> sqlite3.Connection:
    in_memory = str(path) == ":memory:"
    p = Path(path)
    if not in_memory:
        p.parent.mkdir(parents=True, exist_ok=True)
    if not in_memory:
        from secretary.store import vault_lock

        if vault_lock.is_passphrase_mode(p.parent) and vault_lock.lock_scope(p.parent) == "full":
            from secretary.store import finance_db

            if finance_db._sqlcipher is None:
                raise vault_lock.VaultLockError("SQLCipher is not installed, so this encrypted database cannot be opened.")
            key_hex = vault_lock.require_campus_db_key(p.parent)
            conn = finance_db._sqlcipher.connect(str(p), timeout=30)
            conn.row_factory = finance_db._sqlcipher.Row
            finance_db._apply_key(conn, key_hex)
            if _TEST_SYNC_OFF:
                conn.execute("PRAGMA synchronous = OFF")
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            from secretary.store import account_vault

            account_vault.register(conn, p)
            conn.execute("PRAGMA foreign_keys = ON")
            _enable_wal(conn)
            conn.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
            _migrate(conn)
            return conn
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    if _TEST_SYNC_OFF and not in_memory:
        conn.execute("PRAGMA synchronous = OFF")
    from secretary.store import account_vault  # vault_body(id, body_text): bodies kept in per-account vaults
    account_vault.register(conn, path)
    conn.execute("PRAGMA foreign_keys = ON")
    if not in_memory:
        _enable_wal(conn)  # bot thread and collector thread can share the file
    conn.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
    _migrate(conn)
    return conn
