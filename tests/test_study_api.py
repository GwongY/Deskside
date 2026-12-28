"""Workspace study-plan endpoints (spec §8, §11 item 17)."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from secretary.dashboard.app import create_dashboard_app
from secretary.store.db import connect
from test_email_send import _add_item, _chat, _confirm, _settings
from test_study_flow import TIMETABLE


@pytest.fixture
def client(tmp_path: Path):
    db = tmp_path / "s.db"
    conn = connect(db)
    lab = _add_item(conn, "Lab report 3")
    conn.close()
    from fake_router import SimRouterLLM
    c = TestClient(create_dashboard_app(db, settings=_settings(db, tmp_path, email_send_mode="off"), llm=SimRouterLLM()))
    c.lab = lab
    return c


def test_empty_state(client):
    s = client.get("/api/study-plan").json()
    assert s["approved"] is None and s["today"] == [] and s["timetable"] is None
    assert s["prefs"]["window_start"] == "09:00" and "at most 4 h a day" in s["prefs_text"]


def test_timetable_upload_rules(client):
    assert client.post("/api/timetable", content=b"hello").status_code == 400
    assert client.post("/api/timetable", content=b"x" * (512 * 1024 + 1)).status_code == 413
    r = client.post("/api/timetable", content=TIMETABLE, headers={"Content-Type": "text/calendar"})
    assert r.status_code == 200 and r.json()["ok"]
    assert client.get("/api/study-plan").json()["timetable"]["event_count"] == 1


def test_timetable_upload_is_off_in_the_public_sandbox(tmp_path: Path):
    db = tmp_path / "sim.db"
    connect(db).close()
    app = create_dashboard_app(db, settings=_settings(db, tmp_path, email_send_mode="off",
                                                                 outlook_send_account=""),
                               llm=None, sandbox_public=True)
    assert TestClient(app).post("/api/timetable", content=TIMETABLE).status_code == 403


def test_prefs_effort_and_block_checkoff(client):
    r = client.post("/api/study-prefs", json={"max_hours_per_day": 3, "prefer": "morning"}).json()
    assert r["ok"] and "at most 3 h a day" in r["message"]
    bad = client.post("/api/study-prefs", json={"window_start": "22:00", "window_end": "21:00"}).json()
    assert bad["ok"] is False and "Not changed" in bad["message"]
    assert client.post("/api/study-prefs", json={"shell": "rm"}).status_code == 422
    assert client.post(f"/api/student/items/{client.lab}/effort", json={"hours": 2}).json()["ok"]
    assert client.post(f"/api/student/items/{client.lab}/effort", json={"hours": 999}).status_code == 422

    _, cards = _chat(client, "plan my week")
    plan = next(c for c in cards if c.get("plan_id"))
    assert sum(b["hours"] for b in plan["blocks"]) == 2
    assert client.get(f"/api/study-plan/{plan['plan_id']}").json()["status"] == "proposed"
    assert client.get("/api/study-plan/9999").status_code == 404
    _, cards = _chat(client, "add the plan to my calendar")
    assert _confirm(client, next(c for c in cards if c.get("action_type") == "export_study_plan")).status_code == 200

    state = client.get("/api/study-plan").json()
    block = state["approved"]["blocks"][0]["id"]
    assert client.post(f"/api/study-plan/blocks/{block}/deleted").status_code == 400
    assert client.post(f"/api/study-plan/blocks/{block}/done").json()["ok"]
    assert client.post(f"/api/study-plan/blocks/{block}/done").json()["ok"] is False
    assert client.get("/api/study-plan").json()["approved"]["blocks"][0]["status"] == "done"
