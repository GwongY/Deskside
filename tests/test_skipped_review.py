"""'Why was this skipped?' review: list, label, upsert, errors, public sandbox."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from secretary.dashboard.app import create_dashboard_app
from secretary.store import repo
from secretary.store.db import connect
from test_email_send import _settings

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)


def _raw(conn, ext: str, title: str, *, reason: str | None, sender: str = "promo@shop.com",
         body: str = "hello world") -> int:
    sid = repo.upsert_source(conn, "outlook", f"outlook:{sender}")
    rid, _ = repo.insert_raw_item(conn, source_id=sid, external_id=ext, title=title, body_text=body,
                                  url=None, fetched_at=NOW, label="simulated")
    if reason:
        repo.mark_filtered(conn, rid, reason)
    return rid


@pytest.fixture
def env(tmp_path: Path):
    db = tmp_path / "s.db"
    conn = connect(db)
    ids = {
        "skipped": _raw(conn, "a", "50% off sale", reason="promo_keyword_in_title", body="x" * 500),
        "kept": _raw(conn, "b", "Lab report due", reason=None, sender="prof@polyu.edu.hk"),
        "skipped2": _raw(conn, "c", "Newsletter", reason="triage:promo"),
    }
    conn.close()
    c = TestClient(create_dashboard_app(db, settings=_settings(db, tmp_path, email_send_mode="off"),
                                        llm=None, now_fn=lambda: NOW))
    c.db, c.ids = db, ids
    return c


def _row(db, rid):
    conn = connect(db)
    try:
        return conn.execute("SELECT filtered_reason FROM raw_item WHERE id = ?", (rid,)).fetchone()
    finally:
        conn.close()


def test_list_shows_only_skipped_mail(env):
    r = env.get("/api/skipped").json()
    assert {i["id"] for i in r["items"]} == {env.ids["skipped"], env.ids["skipped2"]}
    first = next(i for i in r["items"] if i["id"] == env.ids["skipped"])
    assert first["title"] == "50% off sale" and first["sender"] == "promo@shop.com"
    assert first["filtered_reason"] == "promo_keyword_in_title" and first["verdict"] is None
    assert first["reason_text"] == "promo words in the subject"
    assert len(first["preview"]) == 200 and "body_text" not in first
    assert r["counts"] == {"correct_skip": 0, "wrong_skip": 0}


def test_correct_label_keeps_the_mail_skipped(env):
    rid = env.ids["skipped"]
    assert env.post(f"/api/skipped/{rid}/correct").json()["counts"]["correct_skip"] == 1
    assert _row(env.db, rid)["filtered_reason"] == "promo_keyword_in_title"
    item = next(i for i in env.get("/api/skipped").json()["items"] if i["id"] == rid)
    assert item["verdict"] == "correct_skip"


def test_wrong_label_clears_the_filter_and_upserts(env):
    rid = env.ids["skipped"]
    env.post(f"/api/skipped/{rid}/correct")
    r = env.post(f"/api/skipped/{rid}/wrong").json()
    assert r["counts"] == {"correct_skip": 0, "wrong_skip": 1}  # replaced, not added
    assert _row(env.db, rid)["filtered_reason"] is None
    assert rid not in {i["id"] for i in env.get("/api/skipped").json()["items"]}
    # idempotent once already cleared, and a later correct re-label still works
    assert env.post(f"/api/skipped/{rid}/wrong").status_code == 200
    assert env.post(f"/api/skipped/{rid}/correct").json()["counts"] == {"correct_skip": 1, "wrong_skip": 0}
    conn = connect(env.db)
    assert conn.execute("SELECT COUNT(*) FROM triage_label WHERE raw_item_id = ?", (rid,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM audit WHERE event = 'triage_wrong_skip'").fetchone()[0] >= 1
    conn.close()


def test_bad_verdict_unknown_id_and_not_skipped(env):
    rid = env.ids["skipped"]
    assert env.post(f"/api/skipped/{rid}/maybe").status_code == 400
    assert env.post("/api/skipped/9999/correct").status_code == 404
    assert env.post(f"/api/skipped/{env.ids['kept']}/wrong").status_code == 409


def test_repo_rejects_bad_input(env):
    conn = connect(env.db)
    with pytest.raises(ValueError):
        repo.label_skip(conn, env.ids["skipped"], "nope", now=NOW)
    with pytest.raises(ValueError):
        repo.label_skip(conn, 9999, "wrong_skip", now=NOW)
    conn.close()


def test_labels_are_off_in_the_public_sandbox(tmp_path: Path):
    db = tmp_path / "sim.db"
    conn = connect(db)
    rid = _raw(conn, "a", "Sale", reason="commercial_sender")
    conn.close()
    app = create_dashboard_app(db, settings=_settings(db, tmp_path, email_send_mode="off",
                                                      outlook_send_account=""),
                               llm=None, sandbox_public=True)
    c = TestClient(app)
    assert c.post(f"/api/skipped/{rid}/wrong").status_code == 403
    assert _row(db, rid)["filtered_reason"] == "commercial_sender"
