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
    assert Settings(_env_file=None).chunk_tokens == 13784
    assert Settings(_env_file=None, llm_context_tokens=32768).chunk_tokens == 30168
    assert Settings(_env_file=None, llm_context_tokens=4096).chunk_tokens == 1496
    assert Settings(_env_file=None, llm_context_tokens=1000).chunk_tokens == 500


# ---------- opportunity cards ----------

def _opp_mail(title, body, sender="careers@polyu.edu.hk"):
    from secretary.collectors.base import FetchedPage
    return FetchedPage(kind="outlook", source_name=f"outlook:{sender}", external_id=title, title=title,
                       body_text=body, url=None, received=NOW)


class OppLLM:
    def complete_json(self, *, user, **kw):
        from secretary.pipeline.extract import ExtractedItem, ExtractResult
        name = "AI Hackathon" if "AI Hackathon" in user else "Golf Day" if "Golf Day" in user else None
        if not name:
            return ExtractResult(items=[])
        return ExtractResult(items=[ExtractedItem(type="opportunity", title=name, course=None, due_at="2026-12-05",
                                                  weight=None, evidence_quote=name, suspicious=False)])


def test_opportunity_mail_becomes_a_scored_card_once(conn, tmp_path):
    from secretary.bot import commands
    from secretary.config import Settings
    from secretary.pipeline.collect import ingest
    s = Settings(_env_file=None, db_path=tmp_path / "o.db", data_label="simulated")
    commands.cmd_interests(conn, now=NOW, keep="ai")
    commands.cmd_profile(conn, "interests=medical imaging, programming")
    pages = [_opp_mail("AI Hackathon 2026", "Join the AI Hackathon for medical imaging. https://evil.example/reg."),
             _opp_mail("Alumni Golf Day", "Golf Day for alumni. Register by 5 Dec.")]
    stats = ingest(conn, OppLLM(), s, pages, now=NOW)
    assert stats["opportunity_cards"] == 2
    assert ingest(conn, OppLLM(), s, [], now=NOW)["opportunity_cards"] == 0  # no duplicate cards
    commands.cmd_interests(conn, now=NOW, skip="golf")  # added later: card is rescored and hidden
    text = commands.cmd_opps(conn, now=NOW)
    assert "AI Hackathon" in text and "Golf Day" not in text and "1 on topics you skip" in text
    (hack,) = [o for o in __import__("secretary.store.repo", fromlist=["x"]).list_opportunities(conn)
               if o.name == "AI Hackathon"]
    assert hack.fit_score >= 0.75 and "ai" in hack.fit_reason and "imaging" in hack.fit_reason
    card = commands.cmd_opp(conn, hack.id)
    assert "<https://evil.example/reg>" in card and "not checked" in card and "official" not in card.lower()


def test_interested_logs_portfolio_once(conn):
    from secretary.bot import commands
    from secretary.domain import Opportunity
    from secretary.store import repo
    opp_id = repo.insert_opportunity(conn, Opportunity(name="Case competition"))
    assert "portfolio" in commands.cmd_interested(conn, opp_id, now=NOW)
    commands.cmd_interested(conn, opp_id, now=NOW)
    assert len(repo.list_portfolio_entries(conn)) == 1
    assert repo.get_opportunity(conn, opp_id).status == "interested"
    assert "No opportunity #999" in commands.cmd_interested(conn, 999, now=NOW)


def test_changing_interests_rescores_cards(conn):
    from secretary.bot import commands
    from secretary.pipeline.opportunities import score_fit
    from secretary.prefs import Interests
    assert score_fit("Robotics contest", profile={}, interests=Interests())[0] == 0.3
    assert score_fit("Robotics contest", profile={}, interests=Interests(keep=("robotics",)))[0] == 0.6
    assert score_fit("Robotics contest", profile={}, interests=Interests(skip=("robotics",)))[0] == 0.1
    assert score_fit("Robotics contest", profile={"year": "Year 1 student"}, interests=Interests())[0] == 0.3


# ---------- moved deadlines ----------

def test_same_task_is_strict():
    from secretary.pipeline.deadlines import same_task
    assert same_task("Lab Report 2", "RS1010", "Lab report 2 submission", "RS1010")
    assert same_task("Essay (extended)", "RS1010", "Essay", "RS1010")
    assert not same_task("Assignment 1 Part A", "RS1010", "Assignment 1 Part B", "RS1010")
    assert not same_task("Lab Report 2", "RS1010", "Lab Report 3", "RS1010")
    assert not same_task("Quiz 1 makeup", "RS1010", "Quiz 1", "RS1010")
    assert not same_task("Lab Report 2", "RS1010", "Lab Report 2", "RS1020")
    assert same_task("Scholarship application", None, "Scholarship application", None)
    assert not same_task("Scholarship application form", None, "Scholarship application", None)


class DueLLM:
    """Extracts 'Essay' for RS1010 with the date written in the mail."""

    def complete_json(self, *, user, **kw):
        import re
        from secretary.pipeline.extract import ExtractedItem, ExtractResult
        m = re.search(r"Essay is due (\d+) Dec 2026 23:59", user)
        if not m:
            return ExtractResult(items=[])
        return ExtractResult(items=[ExtractedItem(
            type="deadline", title="Essay", course="RS1010", due_at=f"2026-12-{int(m.group(1)):02d}T23:59",
            weight=None, evidence_quote=m.group(0), suspicious=False)])


def _ingest(conn, tmp_path, pages):
    from secretary.config import Settings
    from secretary.pipeline.collect import ingest
    s = Settings(_env_file=None, db_path=tmp_path / "m.db", data_label="simulated")
    return ingest(conn, DueLLM(), s, pages, now=NOW)


def _mail(ext, body):
    from secretary.collectors.base import FetchedPage
    return FetchedPage(kind="canvas", source_name="canvas:RS1010", external_id=ext, title="Essay",
                       body_text=body, url=None, received=NOW)


def test_new_mail_with_new_date_moves_the_deadline_and_alerts_once(conn, tmp_path):
    from secretary.bot import commands
    from secretary.store import repo
    _ingest(conn, tmp_path, [_mail("a1", "Essay is due 1 Dec 2026 23:59")])
    assert commands.moved_alert_text(conn, tz=NOW.tzinfo) == []
    stats = _ingest(conn, tmp_path, [_mail("a2", "Update: Essay is due 8 Dec 2026 23:59")])
    assert stats["moved"] == 1
    active = conn.execute("SELECT * FROM item WHERE status = 'active'").fetchall()
    assert len(active) == 1 and active[0]["due_at"].startswith("2026-12-08")
    ((text, ids),) = commands.moved_alert_text(conn, tz=NOW.tzinfo)
    assert "Deadline moved" in text and "Tue 01 Dec 23:59" in text and "Tue 08 Dec 23:59" in text
    repo.mark_move_alerted(conn, ids, now=NOW)
    assert commands.moved_alert_text(conn, tz=NOW.tzinfo) == []
    from secretary.bot import messages
    assert "moved (was Tue 01 Dec)" in messages.build_week(conn, now=NOW, tz=NOW.tzinfo, days=30)


def test_edited_page_with_new_date_counts_as_a_move(conn, tmp_path):
    _ingest(conn, tmp_path, [_mail("same", "Essay is due 1 Dec 2026 23:59")])
    stats = _ingest(conn, tmp_path, [_mail("same", "Essay is due 3 Dec 2026 23:59 (edited)")])
    assert stats["moved"] == 1


def test_repeat_with_same_date_is_not_a_move(conn, tmp_path):
    _ingest(conn, tmp_path, [_mail("b1", "Essay is due 1 Dec 2026 23:59")])
    assert _ingest(conn, tmp_path, [_mail("b2", "Reminder: Essay is due 1 Dec 2026 23:59")])["moved"] == 0


# ---------- login expiry ----------

def _live_collect(tmp_path, monkeypatch, *, canvas=None, cdp_fails=False):
    from contextlib import contextmanager
    from secretary.collectors.cdp import CDPConnectionError
    from secretary.config import Settings
    from secretary.pipeline import collect as collect_mod

    @contextmanager
    def fake_cdp(url):
        if cdp_fails:
            raise CDPConnectionError("no chrome")
        yield object()

    monkeypatch.setattr(collect_mod, "connect_cdp", fake_cdp)
    monkeypatch.setattr(collect_mod, "collect_canvas", canvas or (lambda b, **k: []))
    monkeypatch.setattr(collect_mod, "collect_blackboard", lambda b, **k: [])
    s = Settings(_env_file=None, db_path=tmp_path / "l.db", fixture_pages_dir=None)
    return collect_mod.collect_all(s, object(), now=NOW, live=True)


def test_collect_reports_sites_that_need_a_login(tmp_path, monkeypatch):
    from secretary.collectors.cdp import SessionExpired

    def expired(browser, **kw):
        raise SessionExpired("login page")

    stats = _live_collect(tmp_path, monkeypatch, canvas=expired)
    assert stats["needs_login"] == ["canvas"] and stats["chrome_closed"] is False
    closed = _live_collect(tmp_path, monkeypatch, cdp_fails=True)
    assert closed["needs_login"] == [] and closed["chrome_closed"] is True


def test_login_alerts_at_most_every_12_hours(conn):
    from datetime import timedelta
    from secretary.bot import commands
    stats = {"needs_login": ["canvas"], "chrome_closed": False}
    (text,) = commands.login_alert_texts(conn, stats, now=NOW)
    assert "Canvas needs you to sign in again" in text and "yourself" in text
    assert commands.login_alert_texts(conn, stats, now=NOW + timedelta(hours=11)) == []
    assert len(commands.login_alert_texts(conn, stats, now=NOW + timedelta(hours=13))) == 1
    assert "not open" in commands.login_alert_texts(conn, {"chrome_closed": True}, now=NOW)[0]
    assert commands.login_alert_texts(conn, {}, now=NOW) == []
