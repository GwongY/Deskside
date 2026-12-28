"""B2 of docs/LOYAL_UPGRADES_SPEC.md: the Memory page and 'what do you remember about me'."""
from __future__ import annotations

import pytest

from datetime import datetime, timezone

from fake_router import route_with_fake
from secretary import lessons, memory_view, prefs, undo
from secretary.chat.ai_router import ActionPick, GroupPick
from secretary.chat.intents import ShowLessonsIntent
from secretary.config import Settings
from secretary.pipeline.triage import build_triage_messages
from secretary.store import repo
from secretary.store.db import connect

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


def _setup(tmp_path):
    conn = connect(tmp_path / "m.db")
    repo.set_profile(conn, {"programme": "Radiography", "student_id": "12345678A", "name": "Test Student"})
    prefs.update_interests(conn, keep="hackathons, scholarships", skip="bubble tea")
    return conn, Settings(_env_file=None)


def test_sections_mask_student_id_and_list_interests(tmp_path):
    conn, settings = _setup(tmp_path)
    d = memory_view.sections(conn, settings)
    prof = {p["key"]: p["value"] for p in d["profile"]}
    assert prof["student_id"] == "****8A" and prof["programme"] == "Radiography"
    assert d["interests"] == {"keep": ["hackathons", "scholarships"], "skip": ["bubble tea"]}
    assert memory_view.counts(d)["interests"] == 3


def test_model_preview_is_exactly_the_triage_owner_block(tmp_path):
    conn, _ = _setup(tmp_path)
    preview = memory_view.model_preview(conn)
    system = build_triage_messages(sender="x", title="t", body="b", interests=prefs.load_interests(conn),
                                   profile=repo.get_profile(conn))[0][0]
    assert preview["owner_block"] and preview["owner_block"] in system
    assert "hackathons" in preview["owner_block"] and "Radiography" in preview["owner_block"]
    # the student number and name never reach the prompt, so they are not in the preview either
    assert "12345678A" not in system and "Test Student" not in system
    assert "12345678A" not in preview["owner_block"]


def test_forget_interest_is_one_row_and_undoable(tmp_path):
    conn, _ = _setup(tmp_path)
    r = memory_view.forget(conn, "keep_term", "Hackathons", now=NOW)
    assert r["ok"]
    assert prefs.load_interests(conn).keep == ("scholarships",)
    uid = undo.latest_undoable(conn, now=NOW)
    assert uid is not None and undo.undo(conn, uid, now=NOW).ok
    assert prefs.load_interests(conn).keep == ("hackathons", "scholarships")
    assert not memory_view.forget(conn, "keep_term", "not there", now=NOW)["ok"]
    assert not memory_view.forget(conn, "contact", "a@b.c", now=NOW)["ok"]


def test_forget_profile_field_and_lesson(tmp_path):
    conn, _ = _setup(tmp_path)
    assert memory_view.forget(conn, "profile", "programme", now=NOW)["ok"]
    assert "programme" not in repo.get_profile(conn)
    uid = undo.latest_undoable(conn, now=NOW)
    assert undo.undo(conn, uid, now=NOW).ok and repo.get_profile(conn)["programme"] == "Radiography"
    conn.execute("INSERT INTO lesson(created_at, kind, sender, subject, label, active) VALUES (?, ?, ?, ?, ?, 1)",
                 (repo.utc_iso(NOW), lessons.TRIAGE_KIND, "club@x.example", "Talk", "skip"))
    conn.commit()
    lid = lessons.list_lessons(conn)[0]["id"]
    assert "Talk" in memory_view.model_preview(conn)["triage_lessons"]
    assert memory_view.forget(conn, "lesson", str(lid), now=NOW)["ok"]
    assert lessons.list_lessons(conn) == []


def test_chat_about_me_routes_to_memory_summary(tmp_path):
    conn, settings = _setup(tmp_path)
    assert route_with_fake(
        "what do you remember about me?", [GroupPick(group_number=5), ActionPick(action_number=4, detail="about_me")]
    ) == ShowLessonsIntent(about_me=True)
    assert route_with_fake(
        "你記得我乜?", [GroupPick(group_number=5), ActionPick(action_number=4, detail="about_me")]
    ).about_me
    assert not route_with_fake(
        "what have you learned?", [GroupPick(group_number=5), ActionPick(action_number=4)]
    ).about_me
    text = memory_view.summary_text(conn, settings)
    assert "interests: 3" in text and "profile fields: 3" in text and "12345678A" not in text
    empty = connect(tmp_path / "e.db")
    assert "anything" in memory_view.summary_text(empty, settings)


@pytest.mark.raw_client  # checks the cross-site guard: sends the header itself
def test_memory_api_reads_and_forgets(tmp_path):
    from fastapi.testclient import TestClient

    from secretary.dashboard.app import create_dashboard_app

    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db",
                        data_label="simulated")
    conn = connect(settings.db_path)
    prefs.update_interests(conn, keep="hackathons")
    conn.close()
    hdr = {"X-Secretary-Request": "1"}
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW))
    d = client.get("/api/remembered").json()
    assert d["interests"]["keep"] == ["hackathons"] and "hackathons" in d["model_preview"]["owner_block"]
    assert client.post("/api/remembered/forget", json={"kind": "keep_term", "key": "hackathons"}).status_code == 403
    r = client.post("/api/remembered/forget", json={"kind": "keep_term", "key": "hackathons"}, headers=hdr).json()
    assert r["ok"] and client.get("/api/remembered").json()["interests"]["keep"] == []
    assert client.post("/api/remembered/forget", json={"kind": "x", "key": "y"}, headers=hdr).status_code == 400
    sandbox = TestClient(create_dashboard_app(settings.db_path, settings=settings, sandbox_public=True))
    assert sandbox.get("/api/remembered").status_code == 403



@pytest.mark.raw_client  # checks the cross-site guard: sends the header itself
def test_student_chooses_mail_topics_on_the_dashboard(tmp_path):
    from fastapi.testclient import TestClient

    from secretary.dashboard.app import create_dashboard_app

    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db",
                        data_label="simulated")
    hdr, url = {"X-Secretary-Request": "1"}, "/api/remembered/interest"
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW))

    def lists():
        return client.get("/api/remembered").json()["interests"]

    assert client.post(url, json={"choice": "skip", "term": "career talks"}).status_code == 403
    assert client.post(url, json={"choice": "skip", "term": "Career talks"}, headers=hdr).json()["ok"]
    assert lists() == {"keep": [], "skip": ["career talks"]}
    # the other choice moves the topic, and undo puts the first one back
    assert client.post(url, json={"choice": "keep", "term": "career talks"}, headers=hdr).json()["ok"]
    assert lists() == {"keep": ["career talks"], "skip": []}
    conn = connect(settings.db_path)
    assert undo.undo(conn, undo.latest_undoable(conn, now=NOW), now=NOW).ok
    conn.close()
    assert lists() == {"keep": [], "skip": ["career talks"]}
    for bad in ({"choice": "skip", "term": " "}, {"choice": "delete", "term": "x"}, {"choice": "keep", "term": "x" * 41}):
        assert client.post(url, json=bad, headers=hdr).status_code == 400
    sandbox = TestClient(create_dashboard_app(settings.db_path, settings=settings, sandbox_public=True))
    assert sandbox.post(url, json={"choice": "keep", "term": "x"}, headers=hdr).status_code == 403


def test_forget_shows_on_the_timeline_with_undo(tmp_path):
    from zoneinfo import ZoneInfo

    from secretary import timeline

    conn, _ = _setup(tmp_path)
    memory_view.forget(conn, "skip_term", "bubble tea", now=NOW)
    evs = [e for e in timeline.timeline_events(conn, ZoneInfo("Asia/Hong_Kong"), now=NOW, days=1)
           if e.kind == "memory_forget"]
    assert len(evs) == 1 and "interest you wanted skipped" in evs[0].text and evs[0].undo_id is not None
