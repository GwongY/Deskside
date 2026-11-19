import json
from datetime import datetime, timedelta

import pytest

from helpers import NOW, TZ
from secretary.domain import RunLogEntry
from secretary.store import repo

WEEK = timedelta(days=7)


def test_upsert_source_returns_same_id(conn):
    assert repo.upsert_source(conn, "ics", "canvas") == repo.upsert_source(conn, "ics", "canvas")


def test_same_content_is_not_stored_twice(conn):
    sid = repo.upsert_source(conn, "ics", "canvas")
    args = dict(source_id=sid, external_id="a1", title="Lab", body_text="v1", url=None,
                fetched_at=NOW, label="simulated")
    first = repo.insert_raw_item(conn, **args)
    second = repo.insert_raw_item(conn, **args)
    assert first[1] is True
    assert second == (first[0], False)


def test_new_version_supersedes_and_moving_back_reactivates(conn, add_item):
    v1 = add_item(ext="a1", body="DTSTART:27")
    v2 = add_item(ext="a1", body="DTSTART:30")
    v1_again = add_item(ext="a1", body="DTSTART:27")
    status = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM item")}
    assert status == {v1: "superseded", v2: "superseded", v1_again: "active"}


def test_naive_datetime_is_rejected(add_item):
    with pytest.raises(ValueError):
        add_item(due=datetime(2026, 11, 20, 9, 0))


def test_due_between_orders_and_filters(conn, add_item):
    add_item(title="late", due=NOW + timedelta(days=5))
    add_item(title="early", due=NOW + timedelta(days=1))
    add_item(title="far", due=NOW + timedelta(days=30))
    add_item(title="noise", type_="noise")
    add_item(title="flagged", suspicious=True)
    done = add_item(title="done")
    repo.mark_done(conn, done)
    rows = repo.items_due_between(conn, NOW, NOW + WEEK)
    assert [r["title"] for r in rows] == ["early", "late"]


def test_mark_done_only_once(conn, add_item):
    i = add_item()
    assert repo.mark_done(conn, i) is True
    assert repo.mark_done(conn, i) is False
    assert repo.mark_done(conn, 999) is False


def test_urgent_unalerted_then_marked(conn, add_item):
    soon = add_item(title="soon", due=NOW + timedelta(hours=10))
    add_item(title="later", due=NOW + timedelta(hours=60))
    add_item(title="talk", type_="event", due=NOW + timedelta(hours=5))
    rows = repo.urgent_unalerted(conn, now=NOW, within=timedelta(hours=48))
    assert [r["id"] for r in rows] == [soon]
    repo.mark_alerted(conn, [soon], now=NOW)
    assert repo.urgent_unalerted(conn, now=NOW, within=timedelta(hours=48)) == []


def test_suspicious_items_listed_separately(conn, add_item):
    s = add_item(title="register me", suspicious=True)
    assert [r["id"] for r in repo.suspicious_items(conn, since=NOW - timedelta(days=1))] == [s]


def test_stored_times_are_utc(conn, add_item):
    i = add_item(due=datetime(2026, 11, 27, 23, 59, tzinfo=TZ))
    row = conn.execute("SELECT due_at FROM item WHERE id = ?", (i,)).fetchone()
    assert row["due_at"] == "2026-11-27T15:59:00+00:00"


def test_pause_flag_round_trip(conn):
    assert repo.is_paused(conn) is False
    repo.set_paused(conn, True)
    assert repo.is_paused(conn) is True
    repo.set_paused(conn, False)
    assert repo.is_paused(conn) is False


def test_audit_and_run_log(conn):
    repo.audit(conn, "owner", "pause", {"via": "telegram"}, now=NOW)
    repo.log_run(conn, RunLogEntry(started=NOW, finished=NOW, step="extract", model="m", ms=5,
                                   tokens_in=1, tokens_out=2))
    a = conn.execute("SELECT * FROM audit").fetchone()
    assert (a["actor"], a["event"], json.loads(a["detail"])) == ("owner", "pause", {"via": "telegram"})
    r = conn.execute("SELECT * FROM run_log").fetchone()
    assert (r["step"], r["model"], r["tokens_out"], r["error"]) == ("extract", "m", 2, None)


def test_list_sources_and_mark_run(conn):
    sid = repo.upsert_source(conn, "ics", "canvas")
    repo.mark_source_run(conn, sid, status="ok", when=NOW)
    (row,) = repo.list_sources(conn)
    assert (row["name"], row["status"], row["last_run"]) == ("canvas", "ok", "2026-11-18T01:00:00+00:00")


def _raw(conn, *, ext="p1", body="v1", kind="canvas", name="RS1010 site", fetched=NOW):
    sid = repo.upsert_source(conn, kind, name)
    return repo.insert_raw_item(conn, source_id=sid, external_id=ext, title="T", body_text=body,
                                url=None, fetched_at=fetched, label="simulated")


def test_new_raw_item_is_pending_until_marked_extracted(conn):
    rid, _ = _raw(conn)
    (row,) = repo.pending_raw_items(conn)
    assert (row["id"], row["kind"], row["name"]) == (rid, "canvas", "RS1010 site")
    repo.mark_extracted(conn, rid, now=NOW)
    assert repo.pending_raw_items(conn) == []


def test_only_latest_version_of_a_raw_item_is_pending(conn):
    _raw(conn, body="v1")
    v2, _ = _raw(conn, body="v2")
    assert [r["id"] for r in repo.pending_raw_items(conn)] == [v2]


def test_pending_is_oldest_first_and_limited(conn):
    ids = [_raw(conn, ext=f"e{i}")[0] for i in range(3)]
    assert [r["id"] for r in repo.pending_raw_items(conn)] == ids
    assert [r["id"] for r in repo.pending_raw_items(conn, limit=2)] == ids[:2]
