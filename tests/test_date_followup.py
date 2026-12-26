"""Tasks announced without a date: no made-up date, and every collection looks for the real one. Simulated data."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from secretary.bot.messages import build_digest
from secretary.collectors.base import FetchedPage
from secretary.config import Settings
from secretary.domain import ItemRow
from secretary.pipeline import date_followup
from secretary.pipeline.collect import ingest
from secretary.pipeline.extract import ExtractedItem, ExtractResult, extract_from_text
from secretary.store import repo
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
POSTED = datetime(2026, 11, 25, 16, 4, tzinfo=HK)
NOW = datetime(2026, 11, 25, 18, 0, tzinfo=HK)
QUIZ = datetime(2026, 11, 28, 9, 30, tzinfo=HK)
HEAD = "Course: INTRODUCTION TO TESTING\nAnnouncement posted: Wed 25 Nov 2026 16:04 (Asia/Hong_Kong)"
BODY = f"Final quiz\n\n{HEAD}\n\nDear all,\n\nThe final quiz will be on Canvas. Read the instructions first."


class _LLM:
    def __init__(self, by_word: dict[str, ExtractedItem]):
        self.by_word = by_word

    def complete_json(self, *, user, **_):
        return ExtractResult(items=[i for w, i in self.by_word.items() if w in user][:1])


@pytest.fixture
def conn():
    c = connect(":memory:")
    yield c
    c.close()


def _add(conn, title, due=None, *, kind="canvas", name="canvas:INTRODUCTION TO TESTING", course=None, type_="deadline",
         seen=POSTED, quote="see Canvas", suspicious=False):
    src = repo.upsert_source(conn, kind, name)
    n = conn.execute("SELECT COUNT(*) FROM raw_item").fetchone()[0]
    raw, _ = repo.insert_raw_item(conn, source_id=src, external_id=f"x{n}", title=title, body_text=f"b{n}", url=None,
                                  fetched_at=seen, label="simulated", received_at=seen)
    return repo.insert_item(conn, raw, ItemRow(type=type_, title=title, evidence_quote=quote, course=course, due_at=due,
                                               suspicious=suspicious), now=seen)


def _status(conn, item_id):
    return conn.execute("SELECT status FROM item WHERE id = ?", (item_id,)).fetchone()[0]


def _read(text, due, quote, *, received=POSTED, now=NOW):
    item = ExtractedItem(type="deadline", title="Final quiz", due_at=due, evidence_quote=quote)
    (got,), _ = extract_from_text(_LLM({"": item}), text=text, source="canvas:t", received=received, now=now, tz=HK)
    return got


# --- the day a message was posted or read is not a deadline ---

def test_the_posted_day_is_not_the_deadline():
    got = _read(BODY, "2026-11-25", HEAD)
    assert (got.due_at, got.due_date, got.time_known) == (None, None, False)


def test_the_day_it_is_read_is_not_the_deadline():
    got = _read(BODY, "2026-12-20", "The final quiz will be on Canvas", now=datetime(2026, 12, 20, 22, 0, tzinfo=HK))
    assert got.due_at is None


@pytest.mark.parametrize("line", ["Submit it today.", "Submit it by 25 Nov 2026.", "Submit it this Wednesday."])
def test_a_deadline_on_the_posted_day_is_kept(line):
    assert _read(f"{BODY}\n{line}", "2026-11-25", line).due_at is not None


def test_a_relative_date_that_falls_on_the_reading_day_is_kept():
    line = "Submit it tomorrow."
    assert _read(f"{BODY}\n{line}", "2026-11-26", line, now=NOW + timedelta(days=1)).due_date == "2026-11-26"


# --- the follow-up ---

def test_the_date_is_found_on_a_later_collection(conn, tmp_path):
    settings = Settings(_env_file=None, db_path=tmp_path / "t.db", data_label="simulated")
    due_line = "Due: Sat 28 Nov 2026 09:30 (Asia/Hong_Kong)"
    llm = _LLM({
        "Announcement posted": ExtractedItem(type="deadline", title="Final quiz", due_at="2026-11-25", evidence_quote=HEAD),
        "Assignment:": ExtractedItem(type="deadline", title="Final Quiz (Online)", due_at="2026-11-28T09:30",
                                     time_known=True, evidence_quote=due_line)})
    page = dict(kind="canvas", source_name="canvas:INTRODUCTION TO TESTING", url=None, received=POSTED)
    first = ingest(conn, llm, settings, [FetchedPage(external_id="topic", title="Final quiz", body_text=BODY, **page)], now=NOW)
    assert first["dates"] == {"waiting": 1, "found": 0}
    text = build_digest(conn, now=NOW, tz=HK, paused=False)
    assert "No date yet" in text and "Final quiz" in text

    again = ingest(conn, llm, settings, [], now=NOW + timedelta(hours=1))
    assert again["dates"] == {"waiting": 1, "found": 0}  # it keeps looking

    body = f"Course: INTRODUCTION TO TESTING\nAssignment: Final Quiz (Online)\n{due_line}"
    last = ingest(conn, llm, settings, [FetchedPage(external_id="a1", title="Final Quiz (Online)", body_text=body, **page)],
                  now=NOW + timedelta(hours=2))
    assert last["dates"] == {"waiting": 0, "found": 1}
    (left,) = conn.execute("SELECT * FROM item WHERE status = 'active'").fetchall()
    assert datetime.fromisoformat(left["due_at"]) == QUIZ
    assert "No date yet" not in build_digest(conn, now=NOW, tz=HK, paused=False)


def test_mail_that_names_canvas_is_matched_by_course_code(conn):
    w = _add(conn, "Lab report 2", kind="outlook", name="outlook:Tutor", course="RS1010")
    _add(conn, "Lab Report 2", QUIZ, name="canvas:RS1010 Imaging")
    assert date_followup.follow_up(conn, now=NOW) == {"waiting": 0, "found": 1}
    assert _status(conn, w) == "superseded"


@pytest.mark.parametrize(("title", "due", "name"), [
    ("Final quiz", QUIZ, "canvas:ANOTHER COURSE"),
    ("Quiz 2", QUIZ, "canvas:INTRODUCTION TO TESTING"),
    ("Final quiz practice", QUIZ, "canvas:INTRODUCTION TO TESTING"),
    ("Final quiz", POSTED - timedelta(days=30), "canvas:INTRODUCTION TO TESTING"),
])
def test_a_date_that_does_not_fit_is_never_used(conn, title, due, name):
    w = _add(conn, "Final quiz")
    _add(conn, title, due, name=name)
    assert date_followup.follow_up(conn, now=NOW)["found"] == 0 and _status(conn, w) == "active"


def test_two_possible_dates_mean_no_answer_yet(conn):
    w = _add(conn, "Final quiz")
    _add(conn, "Final quiz", QUIZ)
    _add(conn, "Final quiz (Group B)", QUIZ + timedelta(days=1))
    assert date_followup.follow_up(conn, now=NOW)["found"] == 0 and _status(conn, w) == "active"


def test_a_portal_with_many_courses_needs_the_course_code(conn):
    _add(conn, "Final quiz", kind="web", name="web:portal", course="RS1010")
    _add(conn, "Final quiz", QUIZ, kind="web", name="web:portal", course="RS1020")
    assert date_followup.follow_up(conn, now=NOW)["found"] == 0


def test_only_undated_course_work_is_followed(conn):
    _add(conn, "Welcome to the course", type_="announcement")
    _add(conn, "Pay the hall fee", kind="outlook", name="outlook:Hall", quote="please pay")
    _add(conn, "Final quiz", suspicious=True)
    _add(conn, "Final quiz", seen=NOW - timedelta(days=200))
    assert date_followup.waiting_items(conn, now=NOW) == []
