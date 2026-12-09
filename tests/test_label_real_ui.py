from __future__ import annotations

import json
import sqlite3
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from eval.label_real_ui import (
    build_gold_record,
    clean_email_preview,
    format_due_fields,
    format_due_iso,
    load_edit_non_noise_items,
    load_todo_items,
    make_handler,
    upsert_gold_record,
)


def _make_synthetic_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE raw_item (id INTEGER PRIMARY KEY, fetched_at TEXT, title TEXT, body_text TEXT, label TEXT)"
    )
    conn.execute(
        "INSERT INTO raw_item (id, fetched_at, title, body_text, label) VALUES (?, ?, ?, ?, ?)",
        (
            1,
            "2026-11-20T06:00:00+00:00",
            "Already Labeled",
            "Body 1",
            "real",
        ),
    )
    conn.execute(
        "INSERT INTO raw_item (id, fetched_at, title, body_text, label) VALUES (?, ?, ?, ?, ?)",
        (
            2,
            "2026-11-21T06:00:00+00:00",
            "COMP1011 Quiz 2",
            "Click https://t.edm.polyu.edu.hk/activities_web/track/viewMessage?msgid=abc\n\n\n\nDue Dec 15.",
            "real",
        ),
    )
    conn.commit()
    conn.close()


def test_clean_email_preview_strips_tracking_urls_and_blank_lines():
    raw = "Hello\n\n\n\nSee https://t.edm.polyu.edu.hk/activities_web/track/viewMessage?msgid=123\nDone"
    cleaned = clean_email_preview(raw)
    assert "t.edm.polyu.edu.hk" not in cleaned
    assert "[tracking-link]" in cleaned
    assert "\n\n\n" not in cleaned


def test_format_due_iso():
    assert format_due_iso("2026-12-15", "") == ("2026-12-15", False)
    assert format_due_iso("2026-12-15", "23:59") == ("2026-12-15T23:59:00+08:00", True)
    assert format_due_iso("", "12:00") == ("", False)
    assert format_due_fields("2026-12-15", "23:59", time_known=False) == ("2026-12-15", None, False)
    assert format_due_fields("2026-12-15", "23:59", time_known=True) == ("2026-12-15T23:59:00+08:00", "23:59", True)


def test_load_todo_and_http_label_flow(tmp_path: Path):
    db_path = tmp_path / "test.db"
    out_path = tmp_path / "real_gold.jsonl"
    _make_synthetic_db(db_path)
    out_path.write_text(json.dumps({"raw_item_id": 1}) + "\n", encoding="utf-8")

    todo, already = load_todo_items(db_path, out_path, limit=10)
    assert already == 1
    assert len(todo) == 1
    assert todo[0]["raw_item_id"] == 2

    rec = build_gold_record(
        todo[0],
        "academic_critical",
        [{"date": "2026-12-15", "time": "23:59", "course": "COMP1011", "title": "Quiz 2"}],
    )
    assert rec["gold_triage"] == "academic_critical"
    assert rec["gold_deadlines"] == [
        {
            "title": "Quiz 2",
            "course": "COMP1011",
            "due_at": "2026-12-15T23:59:00+08:00",
            "due_time": "23:59",
            "time_known": True,
        }
    ]

    untimed_rec = build_gold_record(
        todo[0],
        "academic_critical",
        [{"date": "2026-12-16", "time": "23:59", "time_known": False, "course": "COMP1011", "title": "All-Day Form"}],
    )
    assert untimed_rec["gold_deadlines"] == [
        {
            "title": "All-Day Form",
            "course": "COMP1011",
            "due_at": "2026-12-16",
            "due_time": None,
            "time_known": False,
        }
    ]

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(todo, already, out_path))
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        items_resp = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/items").read().decode())
        assert items_resp["already_labeled"] == 1
        assert len(items_resp["items"]) == 1

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/label",
            data=json.dumps(
                {
                    "raw_item_id": 2,
                    "decision": "academic_critical",
                    "deadlines": [{"date": "2026-12-15", "time": "23:59", "course": "COMP1011", "title": "Quiz 2"}],
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        post_resp = json.loads(urllib.request.urlopen(req).read().decode())
        assert post_resp["ok"] is True
    finally:
        server.shutdown()
        server.server_close()

    lines = [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[1]["raw_item_id"] == 2
    assert lines[1]["gold_triage"] == "academic_critical"


def test_edit_non_noise_and_upsert(tmp_path: Path):
    out_path = tmp_path / "real_gold.jsonl"
    records = [
        {"raw_item_id": 10, "sent_at": "2026-11-20", "raw_text": "Subject: Promo\n\nBuy", "gold_triage": "noise", "gold_deadlines": []},
        {"raw_item_id": 11, "sent_at": "2026-11-21", "raw_text": "Subject: Lab 3\n\nDue Dec 10", "gold_triage": "academic_critical", "gold_deadlines": []},
    ]
    out_path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    todo, total = load_edit_non_noise_items(out_path, limit=40)
    assert total == 2
    assert len(todo) == 1
    assert todo[0]["raw_item_id"] == 11

    updated = build_gold_record(
        todo[0],
        "academic_critical",
        [{"date": "2026-12-10", "time": "23:59", "course": "COMP2022", "title": "Lab 3"}],
    )
    upsert_gold_record(out_path, updated)

    after = [json.loads(l) for l in out_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(after) == 2
    assert after[0]["gold_triage"] == "noise"
    assert after[1]["raw_item_id"] == 11
    assert len(after[1]["gold_deadlines"]) == 1
    assert after[1]["gold_deadlines"][0]["due_at"] == "2026-12-10T23:59:00+08:00"
