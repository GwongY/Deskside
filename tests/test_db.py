from secretary.store.db import connect

SPEC_TABLES = {
    "source", "raw_item", "item", "opportunity", "profile", "setting",
    "action", "portfolio_entry", "run_log", "audit",
}


def test_connect_creates_every_table(tmp_path):
    conn = connect(tmp_path / "data" / "t.db")  # parent folder is created too
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert SPEC_TABLES <= names
    conn.close()


def test_connect_twice_is_safe(tmp_path):
    connect(tmp_path / "t.db").close()
    connect(tmp_path / "t.db").close()


def test_item_type_is_checked(tmp_path):
    conn = connect(":memory:")
    conn.execute("INSERT INTO source(kind, name) VALUES ('ics', 's')")
    conn.execute(
        "INSERT INTO raw_item(source_id, external_id, fetched_at, title, hash, label) "
        "VALUES (1, 'e', '2026-11-18T01:00:00+00:00', 't', 'h', 'real')"
    )
    try:
        conn.execute(
            "INSERT INTO item(raw_item_id, type, title, evidence_quote, created_at) "
            "VALUES (1, 'gossip', 't', 'q', '2026-11-18T01:00:00+00:00')"
        )
    except Exception as e:
        assert "CHECK" in str(e)
    else:
        raise AssertionError("bad item type was accepted")


def test_connect_migrates_old_raw_item_without_extracted_at(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(str(path))
    old.executescript(
        """CREATE TABLE source (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL UNIQUE,
                               last_run TEXT, status TEXT NOT NULL DEFAULT 'new');
           CREATE TABLE raw_item (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL,
             external_id TEXT NOT NULL, fetched_at TEXT NOT NULL, title TEXT NOT NULL,
             body_text TEXT NOT NULL DEFAULT '', url TEXT, hash TEXT NOT NULL, label TEXT NOT NULL);"""
    )
    old.close()

    conn = connect(path)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(raw_item)")}
    assert "extracted_at" in cols
    conn.close()
    connect(path).close()  # migrating twice is safe


def test_migration_backfills_extracted_at_for_raw_items_that_already_have_items(tmp_path):
    import sqlite3
    from secretary.store import repo

    path = tmp_path / "old.db"
    old = sqlite3.connect(str(path))
    old.executescript(
        """CREATE TABLE source (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL UNIQUE,
                               last_run TEXT, status TEXT NOT NULL DEFAULT 'new');
           CREATE TABLE raw_item (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL,
             external_id TEXT NOT NULL, fetched_at TEXT NOT NULL, title TEXT NOT NULL,
             body_text TEXT NOT NULL DEFAULT '', url TEXT, hash TEXT NOT NULL, label TEXT NOT NULL);
           CREATE TABLE item (id INTEGER PRIMARY KEY, raw_item_id INTEGER NOT NULL, type TEXT NOT NULL,
             title TEXT NOT NULL, course TEXT, due_at TEXT, time_known INTEGER NOT NULL DEFAULT 1,
             weight TEXT, confidence REAL NOT NULL DEFAULT 1.0, evidence_quote TEXT NOT NULL,
             suspicious INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active',
             alerted_at TEXT, created_at TEXT NOT NULL);
           INSERT INTO source(id, kind, name) VALUES (1, 'ics', 's');
           INSERT INTO raw_item(id, source_id, external_id, fetched_at, title, hash, label)
             VALUES (1, 1, 'done', '2026-11-18T01:00:00+00:00', 'has item', 'h1', 'real'),
                    (2, 1, 'todo', '2026-11-18T01:00:00+00:00', 'no item yet', 'h2', 'real');
           INSERT INTO item(raw_item_id, type, title, evidence_quote, created_at)
             VALUES (1, 'deadline', 't', 'q', '2026-11-18T01:00:00+00:00');"""
    )
    old.commit()
    old.close()

    conn = connect(path)
    try:
        assert [r["id"] for r in repo.pending_raw_items(conn)] == [2]
        row = conn.execute("SELECT extracted_at FROM raw_item WHERE id = 1").fetchone()
        assert row["extracted_at"] == "2026-11-18T01:00:00+00:00"
    finally:
        conn.close()
