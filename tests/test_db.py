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
