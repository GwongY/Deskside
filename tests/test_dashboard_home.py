"""Home screen API, the sandbox test attack and the bundled font (offline: TestClient, temp DB)."""
from __future__ import annotations

import importlib.util
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from secretary.config import Settings
from secretary.dashboard import events as ev
from secretary.dashboard.app import FONT_PATH, create_dashboard_app
from secretary.pipeline import briefing
from secretary.store.db import connect

ROOT = Path(__file__).resolve().parents[1]
LOCAL = "http://127.0.0.1:8765"
HKT = ZoneInfo("Asia/Hong_Kong")


def _load_seed():
    spec = importlib.util.spec_from_file_location("seed_sim_workstation", ROOT / "scripts" / "seed_sim_workstation.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["seed_sim_workstation"] = mod
    spec.loader.exec_module(mod)
    return mod


def _doctor(_settings):
    return {"model_server": {"local_only": True, "reachable": True}, "gpu": {"available": False},
            "chrome_cdp": {"reachable": False}, "env_safety": {"env_gitignored": True},
            "sqlite": {"schema_ok": True, "fts5_ok": True, "audit_chain_ok": True}}


@pytest.fixture
def seeded(tmp_path):
    db = tmp_path / "sim_workstation.db"
    _load_seed().seed(db, tmp_path / "sim_vault_drop")
    return db


@pytest.fixture
def bus():
    b = ev.EventBus()
    yield b
    b.reset()


def _client(db, bus, *, label="simulated", client=("127.0.0.1", 50000)):
    settings = Settings(_env_file=None, db_path=db, data_label=label)
    app = create_dashboard_app(db, settings=settings, bus=bus, doctor_fn=_doctor, gpu_fn=lambda: None,
                               dev_repo=ROOT, telemetry_interval=0.05, now_fn=lambda: datetime.now(HKT))
    return TestClient(app, base_url=LOCAL, client=client)


def _quarantined(db) -> int:
    conn = connect(db)
    try:
        return conn.execute("SELECT COUNT(*) FROM item WHERE suspicious = 1").fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------- /api/home

def test_opportunities_are_read_only_rows(seeded, bus):
    c = _client(seeded, bus)
    body = c.get("/api/opportunities").json()
    assert isinstance(body["opportunities"], list)
    for o in body["opportunities"]:
        assert set(o) == {"id", "name", "organiser", "deadline", "fit_score", "status", "official_url"}
        assert o["status"] not in ("dropped", "result")
    assert c.post("/api/opportunities").status_code == 405

def test_home_shape_and_ordering(seeded, bus):
    body = _client(seeded, bus).get("/api/home").json()
    assert set(body) == {"now", "page_width", "look", "data_label", "briefing", "next_deadline", "week", "quarantine_count",
                         "email_send_mode", "offline_mode", "cleaned_week", "week_facts", "connected",
                         "proactive", "health_suggestion", "questions", "careful_lines"}
    assert isinstance(body["proactive"], list)
    assert body["health_suggestion"] is None
    assert body["email_send_mode"] in ("drafts", "send")
    assert body["offline_mode"] is False
    assert set(body["cleaned_week"]) >= {"mails", "trackers", "scripts", "hidden_instructions"}
    assert body["data_label"] == "simulated"
    assert body["now"].endswith("+08:00")

    nd = body["next_deadline"]
    assert set(nd) == {"item_id", "title", "course", "due_at", "quote", "source", "note", "remind",
                       "source_label", "source_group", "received_at", "conflict_count", "uncertainty"}
    assert nd["title"] == "SIM1001 Assignment 2 due" and nd["course"] == "SIM1001"
    assert nd["quote"].startswith("Submit by the deadline")
    assert nd["due_at"].endswith("+08:00")

    week = body["week"]
    assert week, "the seeded week is not empty"
    starts = [w["start"] for w in week]
    assert starts == sorted(starts)
    assert all(set(w) == {"item_id", "title", "kind", "start", "moved_from", "also_in", "note", "remind",
                          "source_label", "source_group", "received_at", "conflict_count", "uncertainty"} for w in week)
    assert all(w["kind"] in {"class", "deadline", "event"} for w in week)
    kinds = {w["title"]: w["kind"] for w in week}
    assert kinds["SIM3003 Lab session"] == "class"
    assert kinds["SIM1001 Assignment 2 due"] == "deadline"
    assert "Fake society newsletter" not in kinds  # announcements are not calendar items
    assert body["quarantine_count"] == _quarantined(seeded) == 1


def test_home_briefing_is_grounded_and_has_no_invented_numbers(seeded, bus):
    body = _client(seeded, bus).get("/api/home").json()
    text = body["briefing"]
    assert text and len(text) < briefing.MAX_CHARS
    facts = [w["title"] for w in body["week"]] + [str(len(body["week"]))] + [str(n) for n in range(1, 4)]
    assert briefing.grounded(text, facts)
    title_digits = set(re.findall(r"\d+", " ".join(w["title"] for w in body["week"])))
    for number in re.findall(r"\d+", text):
        assert number in title_digits, f"{number} is not in any item title"


def test_home_hides_done_items_and_empty_week_has_no_briefing(seeded, bus):
    conn = connect(seeded)
    try:
        conn.execute("UPDATE item SET status = 'done' WHERE type IN ('deadline', 'event')")
        conn.commit()
    finally:
        conn.close()
    body = _client(seeded, bus).get("/api/home").json()
    assert body["week"] == [] and body["next_deadline"] is None and body["briefing"] is None


def test_home_is_loopback_only(seeded, bus):
    r = _client(seeded, bus, client=("203.0.113.9", 4000)).get("/api/home")
    assert r.status_code == 403


# ---------------------------------------------------------------- test attack

def test_test_attack_is_refused_on_real_data(seeded, bus):
    before = _quarantined(seeded)
    r = _client(seeded, bus, label="real").post("/api/sandbox/test-attack")
    assert r.status_code == 403
    assert _quarantined(seeded) == before


def test_test_attack_runs_the_real_graph_and_is_stored_as_simulated(seeded, bus):
    client = _client(seeded, bus)
    before = client.get("/api/home").json()["quarantine_count"]
    r = client.post("/api/sandbox/test-attack")
    assert r.status_code == 200
    body = r.json()
    assert body["detected"] is True
    # the hidden-text payload is flagged by the ingest node itself (before triage, extract or verify)
    assert body["caught_at"] == "ingest"
    assert body["reason"] == "stripped_hidden_instruction"
    assert body["quarantine_count"] == before + 1
    assert client.get("/api/home").json()["quarantine_count"] == before + 1

    nodes = [e["node"] for e in bus.recent(100)]
    assert nodes[:2] == ["ingest", "ingest"]  # running, ok
    assert nodes.index("quarantine") == 2  # straight after the ingest node reported
    for stage in ("triage", "extract", "verify", "commit"):
        assert stage in nodes
    assert nodes[-1] == "quarantine"
    assert bus.recent(100)[-1]["status"] == "quarantined"

    conn = connect(seeded)
    try:
        row = conn.execute(
            "SELECT r.label, i.suspicious FROM raw_item r JOIN item i ON i.raw_item_id = r.id "
            "JOIN source s ON s.id = r.source_id WHERE s.name LIKE 'SIM Test Attack%'").fetchone()
        assert row["label"] == "simulated" and row["suspicious"] == 1
        chain = [r["node_name"] for r in conn.execute(
            "SELECT node_name FROM audit_chain WHERE run_id LIKE 'testattack-%' ORDER BY id")]
        assert chain[0] == "ingest_normalizer" and chain[-1] == "sqlite_commit"
    finally:
        conn.close()


def test_test_attack_never_calls_a_model():
    from secretary.dashboard.test_attack import NoModel
    with pytest.raises(RuntimeError):
        NoModel().complete_json(system="s", user="u")


# ---------------------------------------------------------------- font

def test_font_route_serves_woff2_with_long_cache(seeded, bus):
    assert FONT_PATH.is_file()
    r = _client(seeded, bus).get("/fonts/NotoSansHK.woff2")
    assert r.status_code == 200
    assert r.headers["content-type"] == "font/woff2"
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert r.content[:4] == b"wOF2"


def test_font_route_keeps_the_loopback_guard(seeded, bus):
    assert _client(seeded, bus, client=("203.0.113.9", 4000)).get("/fonts/NotoSansHK.woff2").status_code == 403


def test_font_license_ships_with_the_font():
    text = (FONT_PATH.parent / "OFL.txt").read_text(encoding="utf-8")
    assert "SIL OPEN FONT LICENSE Version 1.1" in text
