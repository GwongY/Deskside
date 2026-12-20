"""Buttons for steps that were command-only (test plan, PR #16): vault move and put back, campus experts and
account vault settings, portal test pages, lecture transcripts, and the honest "what can you do" text."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from secretary.chat.admin_intents import CAPABILITIES_EN, CAPABILITIES_ZH, detect_admin_request
from secretary.collectors.portal import fixtures
from secretary.config import Settings
from secretary.domain import ItemRow
from secretary.llm.factory import parse_lora_by_step
from secretary.settings_edit import SettingEditError, find_spec
from secretary.store import repo
from secretary.store.db import connect

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
ADDR = "student@example.edu"


def _mail(conn) -> int:
    sid = repo.upsert_source(conn, "outlook", "outlook:Dr Chan <chan@example.edu>")
    rid, _ = repo.insert_raw_item(conn, source_id=sid, external_id="lab4", title="Lab 4",
                                  body_text="Lab report 4 is due on Friday 23:59.", url=None,
                                  fetched_at=NOW - timedelta(days=1), label="simulated")
    conn.execute("UPDATE raw_item SET extracted_at = ? WHERE id = ?", (repo.utc_iso(NOW), rid))
    repo.insert_item(conn, rid, ItemRow(type="deadline", title="Lab 4", evidence_quote="due on Friday 23:59",
                                        course="ABCT2326", due_at=NOW + timedelta(days=3)), now=NOW)
    conn.commit()
    return rid


def _client(tmp_path, **extra):
    from secretary.dashboard.app import create_dashboard_app

    settings = Settings(_env_file=None, db_path=tmp_path / "secretary.db", finance_db_path=tmp_path / "f.db",
                        data_label="simulated", gmail_address=ADDR, **extra)
    conn = connect(settings.db_path)
    _mail(conn)
    conn.close()
    return settings, TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW))


def test_capabilities_text_says_what_the_agent_really_does():
    for text in (CAPABILITIES_EN, CAPABILITIES_ZH):
        assert "type into a site" not in text and "喺網站打字" not in text
    assert "continue browser step" in CAPABILITIES_EN and "waits for your approval card" in CAPABILITIES_EN
    assert "confirm a registration" in CAPABILITIES_EN and "pay" in CAPABILITIES_EN


def test_campus_experts_and_vaults_are_settings_with_a_card():
    spec = find_spec("campus experts")
    assert spec.key == "llm_lora_by_step" and spec.restart
    assert spec.parse("off") == "off" and spec.parse("Extract:0, triage:1") == "extract:0,triage:1"
    for bad in ("triage", "pay:1", "triage:99"):
        with pytest.raises(SettingEditError):
            spec.parse(bad)
    assert parse_lora_by_step("off") == {}
    vault = find_spec("account vaults")
    assert vault.key == "account_vaults" and vault.safety and vault.loosens(True, False)
    assert detect_admin_request("set campus experts to triage:1").value == "triage:1"
    assert detect_admin_request("turn on account vaults").name == "account_vaults"


@pytest.mark.raw_client  # checks the cross-site guard: sends the header itself
def test_vault_preview_move_and_put_back(tmp_path):
    settings, client = _client(tmp_path)
    hdr = {"X-Secretary-Request": "1"}
    pv = client.get("/api/accounts/move-preview").json()
    assert pv["total"] == 1
    assert client.post("/api/accounts/move", json={"confirm": True}).status_code == 403  # cross-site guard
    assert client.post("/api/accounts/move", json={"confirm": False}, headers=hdr).status_code == 400
    mv = client.post("/api/accounts/move", json={"confirm": True}, headers=hdr).json()
    assert mv["ok"] and mv["total"] == 1 and "backup" in mv["message"]
    assert client.get("/api/accounts/move-preview").json()["total"] == 0
    assert client.get("/api/accounts").json()["accounts"][0]["bodies"] == 1
    rb = client.post("/api/accounts/rollback", json={"confirm": True}, headers=hdr).json()
    assert rb["ok"] and rb["restored"] == 1
    conn = connect(settings.db_path)
    try:
        assert conn.execute("SELECT body_text FROM raw_item").fetchone()[0].startswith("Lab report 4")
    finally:
        conn.close()


def test_vault_move_waits_for_the_bot_to_close(tmp_path):
    from secretary.store.instance_lock import acquire_db_lock

    settings, client = _client(tmp_path)
    lock = acquire_db_lock(settings.db_path, role="bot")  # the Discord bot is running
    try:
        r = client.post("/api/accounts/move", json={"confirm": True}, headers={"X-Secretary-Request": "1"})
        assert r.status_code == 409 and "Discord bot" in r.json()["detail"]
        assert client.get("/api/accounts/move-preview").json()["total"] == 1  # nothing moved
    finally:
        lock.release()


def test_experts_endpoint_reports_the_routing(tmp_path):
    _s, client = _client(tmp_path, llm_lora_by_step="triage:1")
    assert client.get("/api/experts").json() == {"value": "triage:1"}


def test_portal_pages_list_capture_errors_and_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(fixtures, "PAGES_DIR", tmp_path / "pages")
    _s, client = _client(tmp_path)
    hdr = {"X-Secretary-Request": "1"}

    def fake_capture(settings, *, name, redact, scramble_numbers, root=None):
        if name == "x":
            raise fixtures.CaptureError("No Agent Chrome tab is open on one of your sites.")
        folder = (tmp_path / "pages") / fixtures.safe_name(name)
        meta = fixtures.save_capture(folder, url="https://www38.polyu.edu.hk/eStudent/t?x=1",
                                     html="<table><tr><th>Code</th><th>Section</th><th>Day</th><th>Time</th></tr>"
                                          "<tr><td>COMP1001</td><td>L01</td><td>Mon</td><td>10:30-12:20</td></tr>"
                                          "</table><a href='/d'>Details</a>", frames=[], aria=None,
                                     extra_terms=[t for t in redact.split(",") if t])
        return {"name": folder.name, "folder": str(folder), "meta": meta, "report": fixtures.check_capture(folder)}

    monkeypatch.setattr(fixtures, "capture_open_tab", fake_capture)
    monkeypatch.setattr(fixtures, "saved_pages", lambda root=None: sorted((tmp_path / "pages").glob("*")))
    assert client.post("/api/portal-pages/capture", json={"name": "x"}, headers=hdr).status_code == 409
    ok = client.post("/api/portal-pages/capture", json={"name": "Timetable", "redact": "Leung"}, headers=hdr).json()
    assert ok["name"] == "timetable" and ok["problems"] == [] and "course_sections" in ok["reads"]
    assert ok["url"] == "https://www38.polyu.edu.hk/eStudent/t"
    pages = client.get("/api/portal-pages").json()["pages"]
    assert [p["name"] for p in pages] == ["timetable"]
    assert client.delete("/api/portal-pages/timetable", headers=hdr).json()["ok"]
    assert client.delete("/api/portal-pages/timetable", headers=hdr).status_code == 404


def test_transcribe_button_reports_missing_setup(tmp_path):
    _s, client = _client(tmp_path)
    r = client.post("/api/transcribe", json={"language": "yue"}, headers={"X-Secretary-Request": "1"}).json()
    assert r["running"] is True
    for _ in range(50):
        st = client.get("/api/transcribe").json()
        if not st["running"]:
            break
        import time
        time.sleep(0.05)
    assert not st["running"] and "notes folder" in st["message"]
    bad = client.post("/api/transcribe", json={"language": "xx"}, headers={"X-Secretary-Request": "1"})
    assert bad.status_code == 400


def test_dashboard_has_the_new_sections():
    html = Path(__file__).resolve().parents[1].joinpath("secretary/dashboard/static/index.html").read_text("utf-8")
    for text in ("Preview the move", "Move old mail", "Put back", "Mail sorting expert", "Use these experts",
                 "Save the open Agent Chrome page", "Transcribe new recordings"):
        assert text in html
