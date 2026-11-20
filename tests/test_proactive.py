"""Features merged from the 9B proactive kit (20 Nov), each with the fixes found in review."""
import sqlite3
from datetime import datetime, timezone

from helpers import NOW
from secretary import prefs
from secretary.domain import RunLogEntry
from secretary.llm.factory import db_run_logger
from secretary.store.db import connect


# ---------- foundation ----------

def test_old_database_gets_new_columns_and_keeps_data(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE source (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL UNIQUE,
                             last_run TEXT, status TEXT NOT NULL DEFAULT 'new');
        CREATE TABLE raw_item (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, external_id TEXT NOT NULL,
                               fetched_at TEXT NOT NULL, title TEXT NOT NULL, body_text TEXT NOT NULL DEFAULT '',
                               url TEXT, hash TEXT NOT NULL, label TEXT NOT NULL);
        CREATE TABLE item (id INTEGER PRIMARY KEY, raw_item_id INTEGER NOT NULL, type TEXT NOT NULL,
                           title TEXT NOT NULL, course TEXT, due_at TEXT, time_known INTEGER NOT NULL DEFAULT 1,
                           weight TEXT, confidence REAL NOT NULL DEFAULT 1.0, evidence_quote TEXT NOT NULL,
                           suspicious INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active',
                           alerted_at TEXT, created_at TEXT NOT NULL);
        INSERT INTO source VALUES (1, 'outlook', 'outlook:a@b', NULL, 'ok');
        INSERT INTO raw_item VALUES (1, 1, 'e1', '2026-11-01T00:00:00+00:00', 't', '', NULL, 'h', 'real');
        INSERT INTO item (id, raw_item_id, type, title, evidence_quote, created_at)
             VALUES (1, 1, 'deadline', 't', 'q', '2026-11-01T00:00:00+00:00');
    """)
    old.commit()
    old.close()
    conn = connect(path)
    try:
        raw_cols = {r["name"] for r in conn.execute("PRAGMA table_info(raw_item)")}
        item_cols = {r["name"] for r in conn.execute("PRAGMA table_info(item)")}
        assert {"extracted_at", "filtered_reason"} <= raw_cols
        assert {"previous_due_at", "due_changed_at"} <= item_cols
        assert conn.execute("SELECT extracted_at FROM raw_item").fetchone()[0]  # had items -> extracted
        assert conn.execute("SELECT COUNT(*) FROM sender_feedback").fetchone()[0] == 0
    finally:
        conn.close()
    connect(path).close()  # second open: nothing left to migrate, no error


def test_english_terms_match_whole_words_chinese_anywhere():
    assert prefs.first_match("He said hello", ("ai",)) is None
    assert prefs.first_match("Join the AI hackathon", ("ai",)) == "ai"
    assert prefs.first_match("Gen-AI workshop", ("ai",)) == "ai"
    assert prefs.first_match("Machine learning seminar", ("machine learning",)) == "machine learning"
    assert prefs.first_match("理大黑客松", ("黑客松",)) == "黑客松"
    assert prefs.first_match("C++ club", ("c++",)) == "c++"


def test_run_logger_writes_one_row_and_never_raises(tmp_path):
    path = tmp_path / "r.db"
    on_log = db_run_logger(path)
    t = datetime(2026, 11, 20, 1, 0, tzinfo=timezone.utc)
    on_log(RunLogEntry(started=t, finished=t, step="extract", model="m", ms=1234, tokens_in=500, tokens_out=80))
    conn = connect(path)
    try:
        row = conn.execute("SELECT step, ms, tokens_in FROM run_log").fetchone()
        assert tuple(row) == ("extract", 1234, 500)
    finally:
        conn.close()
    db_run_logger(tmp_path / "missing" / "\0bad")(  # unusable path: logged as a warning, not raised
        RunLogEntry(started=t, finished=t, step="x", model=None, ms=1))


# ---------- chunked extraction ----------

def test_chunks_fit_budget_overlap_and_cover_everything():
    from secretary.textutil import chunk_by_tokens, estimate_tokens
    text = "\n".join(f"line {i} " + "word " * 20 for i in range(400))  # ~10,000 tokens
    chunks = chunk_by_tokens(text, budget=1500, overlap=150)
    assert len(chunks) > 5
    assert all(estimate_tokens(c) <= 1500 for c in chunks)
    assert "line 0 " in chunks[0] and "line 399 " in chunks[-1]
    for a, b in zip(chunks, chunks[1:]):
        assert a.splitlines()[-1] in b  # the boundary line is repeated in the next chunk
    zh = "理大" * 3000
    assert all(estimate_tokens(c) <= 1500 for c in chunk_by_tokens(zh, budget=1500, overlap=150))
    assert chunk_by_tokens("short", budget=1500, overlap=150) == ["short"]


class ChunkLLM:
    """Returns the deadline only for the chunk that contains it; the footer chunk says noise."""

    def __init__(self):
        self.users = []

    def complete_json(self, *, user, schema, **kw):
        from secretary.pipeline.extract import ExtractedItem, ExtractResult
        self.users.append(user)
        items = []
        if "Final essay is due 30 Nov 2026 23:59" in user:
            items.append(ExtractedItem(type="deadline", title="Final essay", course="RS1010",
                                       due_at="2026-11-30T23:59", weight=None,
                                       evidence_quote="Final essay is due 30 Nov 2026 23:59", suspicious=False))
        else:
            items.append(ExtractedItem(type="noise", title="Newsletter", course=None, due_at=None, weight=None,
                                       evidence_quote="Newsletter", suspicious=False))
        return ExtractResult(items=items)


def test_deadline_at_the_bottom_of_a_long_mail_is_found_once():
    from secretary.pipeline.extract import extract_from_text
    body = "Newsletter\n" + "\n".join("Club news and photos from the week. " * 8 for _ in range(300))
    text = body + "\nFinal essay is due 30 Nov 2026 23:59\n" + "Unsubscribe here.\n" * 3
    llm = ChunkLLM()
    items, dropped = extract_from_text(llm, text=text, source="outlook:x", received=NOW, now=NOW,
                                       tz=NOW.tzinfo, chunk_tokens=1500)
    assert len(llm.users) > 3
    assert "source=outlook:x_part1of" in llm.users[0]  # '#' is sanitised in the wrapper
    assert [(i.type, i.title, i.time_known) for i in items] == [("deadline", "Final essay", True)]


def test_settings_size_chunks_from_the_context_length():
    from secretary.config import Settings
    assert Settings(_env_file=None).chunk_tokens == 1496
    assert Settings(_env_file=None, llm_context_tokens=16384).chunk_tokens == 13784
    assert Settings(_env_file=None, llm_context_tokens=1000).chunk_tokens == 500
