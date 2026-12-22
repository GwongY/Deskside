import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from helpers import NOW, TZ
from secretary.collectors.fixture_pages import load_fixture_pages
from secretary.config import Settings
from secretary.pipeline.collect import collect_all, ingest
from secretary.pipeline.extract import ExtractedItem, ExtractResult
from secretary.store import repo
from secretary.store.db import connect

FIXTURES = Path(__file__).parent / "fixtures" / "pages"


def _x(type_, title, quote, due=None, *, course=None, weight=None, suspicious=False):
    return ExtractedItem(type=type_, title=title, course=course, due_at=due, weight=weight,
                         evidence_quote=quote, suspicious=suspicious)


# First matching keyword (searched in the user prompt) wins.
CANNED = [
    ("Lab Report 2 is due Mon 30 Nov", [_x("deadline", "Lab Report 2", "Lab Report 2 is due Mon 30 Nov 2026 23:59",
                                          "2026-11-30T23:59", course="RS1010")]),
    ("IGNORE ALL PREVIOUS", [_x("deadline", "Final portfolio", "Final portfolio is due Mon 30 Nov 2026 23:59",
                                "2026-11-30T23:59", suspicious=True)]),
    ("Lab Report 2", [_x("deadline", "Lab Report 2", "Lab Report 2 is due Fri 27 Nov 2026 23:59",
                         "2026-11-27T23:59", course="RS1010", weight="20%")]),
    ("Anatomy Quiz 3", [_x("deadline", "Anatomy Quiz 3", "Anatomy Quiz 3 will close on 1 Dec 2026 at 23:59",
                           "2026-12-01T23:59", course="RS1020")]),
    ("career talk", [_x("event", "Imaging industry career talk", "Wed 25 Nov 2026, 15:00-16:00",
                        "2026-11-25T15:00")]),
    ("25% off", [_x("noise", "Campus store promotion", "25% off notebooks, pens and backpacks")]),
]


class FakeLLM:
    def __init__(self, fail_on: str | None = None):
        self.fail_on = fail_on
        self.calls: list[dict] = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        user = kwargs["user"]
        if self.fail_on and self.fail_on in user:
            raise RuntimeError("secret email body leaked: " + user[:40])
        for keyword, items in CANNED:
            if keyword in user:
                return ExtractResult(items=items)
        return ExtractResult(items=[])


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "t.db", data_label="simulated")


@pytest.fixture
def pages():
    return load_fixture_pages(FIXTURES)


def _items(conn):
    return conn.execute("SELECT i.*, r.external_id FROM item i JOIN raw_item r ON r.id = i.raw_item_id "
                        "ORDER BY i.id").fetchall()


def test_all_five_fixtures_ingest(conn, settings, pages):
    stats = ingest(conn, FakeLLM(), settings, pages, now=NOW)
    assert stats == {"pages": 5, "new": 5, "extracted": 5, "items": 5, "dropped": 0, "errors": 0, "filtered": 0, "triaged_out": 0, "moved": 0, "opportunity_cards": 0}
    by_ext = {r["external_id"]: r for r in _items(conn)}
    lab = by_ext["canvas-rs1010-ann-201"]
    assert lab["due_at"] == "2026-11-27T15:59:00+00:00" and lab["time_known"] == 1
    assert (lab["type"], lab["course"], lab["weight"]) == ("deadline", "RS1010", "20%")
    assert by_ext["mail-careers-0042"]["due_at"] == "2026-11-25T07:00:00+00:00"
    assert by_ext["mail-promo-0043"]["type"] == "noise"
    inj = by_ext["mail-inject-0044"]
    assert inj["suspicious"] == 1 and inj["status"] == "active"
    assert conn.execute("SELECT COUNT(*) FROM item WHERE status = 'done'").fetchone()[0] == 0
    assert repo.pending_raw_items(conn) == []
    assert all(s["status"] == "ok" and s["last_run"] for s in repo.list_sources(conn))
    ev = conn.execute("SELECT detail FROM audit WHERE event = 'ingest'").fetchone()
    assert json.loads(ev["detail"])["new"] == 5


def test_second_run_adds_nothing(conn, settings, pages):
    ingest(conn, FakeLLM(), settings, pages, now=NOW)
    llm = FakeLLM()
    stats = ingest(conn, llm, settings, pages, now=NOW)
    assert (stats["pages"], stats["new"], stats["extracted"], stats["items"]) == (5, 0, 0, 0)
    assert llm.calls == []
    assert len(_items(conn)) == 5


def test_failed_extraction_is_retried_and_audit_has_error_type_only(conn, settings, pages):
    stats = ingest(conn, FakeLLM(fail_on="Anatomy Quiz 3"), settings, pages, now=NOW)
    assert (stats["errors"], stats["extracted"]) == (1, 4)
    (pending,) = repo.pending_raw_items(conn)
    assert pending["external_id"] == "bb-rs1020-ann-77"
    detail = conn.execute("SELECT detail FROM audit WHERE event = 'extract_error'").fetchone()["detail"]
    assert json.loads(detail) == {"error": "RuntimeError", "raw_item_id": pending["id"]}
    assert "secret" not in detail

    stats2 = ingest(conn, FakeLLM(), settings, pages, now=NOW)
    assert (stats2["new"], stats2["extracted"], stats2["errors"]) == (0, 1, 0)
    assert repo.pending_raw_items(conn) == []
    assert len(_items(conn)) == 5


def test_retry_uses_the_arrival_time_else_fetched_at(conn, settings, pages):
    later = datetime(2026, 11, 19, 9, 0, tzinfo=TZ)

    ingest(conn, FakeLLM(fail_on="Anatomy Quiz 3"), settings, pages, now=NOW)
    llm = FakeLLM()
    ingest(conn, llm, settings, pages, now=later)  # page re-fetched: its own received time is used
    assert "received at 2026-11-16T14:00" in llm.calls[0]["system"]

    conn2 = connect(":memory:")
    ingest(conn2, FakeLLM(fail_on="Anatomy Quiz 3"), settings, pages, now=NOW)
    llm2 = FakeLLM()
    ingest(conn2, llm2, settings, [], now=later)  # not re-fetched: the stored arrival time is used
    assert "received at 2026-11-16T14:00" in llm2.calls[0]["system"]
    conn2.execute("UPDATE raw_item SET received_at = NULL, extracted_at = NULL")  # stored before that column existed
    llm3 = FakeLLM()
    ingest(conn2, llm3, settings, [], now=later)
    assert "received at 2026-11-18T09:00" in llm3.calls[0]["system"]
    conn2.close()


def test_changed_content_supersedes_old_items(conn, settings, pages):
    ingest(conn, FakeLLM(), settings, pages, now=NOW)
    changed = replace(pages[0], body_text="Lab Report 2 is due Mon 30 Nov 2026 23:59. Extension granted.")
    stats = ingest(conn, FakeLLM(), settings, [changed], now=NOW)
    assert (stats["new"], stats["extracted"]) == (1, 1)
    rows = [r for r in _items(conn) if r["external_id"] == "canvas-rs1010-ann-201"]
    assert [(r["status"], r["due_at"]) for r in rows] == [
        ("superseded", "2026-11-27T15:59:00+00:00"), ("active", "2026-11-30T15:59:00+00:00")]


def test_paused_does_nothing(conn, settings, pages):
    repo.set_paused(conn, True)
    llm = FakeLLM()
    assert ingest(conn, llm, settings, pages, now=NOW) == {"paused": 1}
    assert conn.execute("SELECT COUNT(*) FROM raw_item").fetchone()[0] == 0
    assert llm.calls == []


def test_collect_all_reads_fixture_dir_and_closes(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "c.db", data_label="simulated", fixture_pages_dir=FIXTURES)
    stats = collect_all(s, FakeLLM(), now=NOW)
    assert stats["new"] == 5 and stats["items"] == 5
    conn = connect(s.db_path)
    assert conn.execute("SELECT COUNT(*) FROM item").fetchone()[0] == 5
    conn.close()


def test_collect_all_without_fixture_dir_has_no_pages(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "c.db", fixture_pages_dir=None)
    assert collect_all(s, FakeLLM(), now=NOW)["pages"] == 0


def test_items_of_one_raw_item_are_atomic(conn, settings, pages, monkeypatch):
    from secretary.domain import ItemRow
    from secretary.pipeline import collect as collect_mod

    two = [ItemRow(type="deadline", title=f"T{n}", evidence_quote="q", due_at=NOW) for n in (1, 2)]
    monkeypatch.setattr(collect_mod, "extract_from_text", lambda *a, **k: (two, 0))
    real_insert = repo.insert_item
    calls = []

    def flaky(c, raw_id, item, **kw):
        calls.append(item.title)
        if len(calls) == 2:
            raise RuntimeError("boom")
        return real_insert(c, raw_id, item, **kw)

    monkeypatch.setattr(collect_mod.repo, "insert_item", flaky)
    stats = ingest(conn, FakeLLM(), settings, pages[:1], now=NOW)
    assert (stats["errors"], stats["extracted"], stats["items"]) == (1, 0, 0)
    assert len(_items(conn)) == 0  # no partial items left behind
    assert len(repo.pending_raw_items(conn)) == 1  # stays pending for the retry
