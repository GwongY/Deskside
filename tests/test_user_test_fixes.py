"""Bosco's normal-user test run (Dec 20): every step he could not do without a command counts as a bug.
Memory page 500, decoys missing before the first collect, a stale Sites line, a slow chat with the model off,
"what can you do" twice, Agent Chrome not connecting, the long Settings page, and buttons for the model server,
Agent Chrome sign-in, email sending and the notes folder. Offline: no real Chrome, model server or network."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from secretary.collectors.cdp import site_signin_states
from secretary.collectors.sites import Site
from secretary.config import Settings
from secretary.llm import server as model_server
from secretary.safety import outbound
from secretary.settings_edit import SettingEditError, apply_change, apply_overrides, find_spec, plan_change
from secretary.store import repo
from secretary.store.db import connect

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
HDR = {"X-Secretary-Request": "1"}
STATIC = Path(__file__).resolve().parent.parent / "secretary" / "dashboard" / "static" / "index.html"


def _settings(tmp_path, **extra) -> Settings:
    return Settings(_env_file=None, db_path=tmp_path / "secretary.db", finance_db_path=tmp_path / "f.db",
                    data_label="simulated", **extra)


def _app(settings):
    from secretary.dashboard.app import create_dashboard_app

    conn = connect(settings.db_path)
    conn.close()
    return create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW)


# ---------------------------------------------------------------- 1. Settings -> Memory no longer fails

def test_memory_page_works_with_sites(tmp_path):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    repo.ensure_default_sites(conn, now=NOW)
    conn.close()
    r = TestClient(_app(settings)).get("/api/remembered")
    assert r.status_code == 200, r.text
    assert "Site" not in r.text or "sites" in r.text.lower()


# ---------------------------------------------------------------- 2. decoys exist from the first start

def test_dashboard_start_plants_the_decoys(tmp_path):
    settings = _settings(tmp_path)
    with TestClient(_app(settings)):
        pass
    conn = connect(settings.db_path)
    try:
        assert outbound.decoys_planted(conn)
    finally:
        conn.close()


def test_decoy_check_is_not_a_failure_before_any_start(tmp_path):
    from secretary.privacy_report import static_checks

    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    try:
        check = next(c for c in static_checks(conn, settings) if c["id"] == "decoys")
        assert check["status"] == "N/A" and "starts" in check["reason"]
        assert outbound.ensure_planted(settings.db_path)
        check = next(c for c in static_checks(conn, settings) if c["id"] == "decoys")
        assert check["status"] == "PASS"
    finally:
        conn.close()


# ---------------------------------------------------------------- 3. the Sites line says what the agent can do

def test_sites_subtitle_is_current():
    html = STATIC.read_text(encoding="utf-8")
    assert "It only reads: it never signs in, types, submits or clicks anything that changes a page." not in html
    assert "waits for your approval card" in html and "never signs in, types passwords, pays" in html


# ---------------------------------------------------------------- 5. "what can you do" once

def test_capabilities_card_does_not_repeat_the_reply(tmp_path):
    settings = _settings(tmp_path)
    body = {"threadId": "t", "runId": "r", "messages": [{"id": "m", "role": "user", "content": "what can you do"}],
            "tools": [], "context": [], "state": {}, "forwardedProps": {}}
    r = TestClient(_app(settings)).post("/api/ag-ui", json=body, headers=HDR)
    assert r.status_code == 200
    events = [json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: ")]
    args = "".join(e.get("delta", "") for e in events if e.get("type") == "TOOL_CALL_ARGS")
    assert "render_help_card" in r.text and '"same_as_reply": true' in args
    html = STATIC.read_text(encoding="utf-8")
    assert "d.same_as_reply === true) return null" in html and "if (node)" in html and "add(node);" in html


# ---------------------------------------------------------------- 6. Agent Chrome status, start, sign-in per site

def _site(name, hosts, signin=()):
    return Site(id=1, name=name, start_url=f"https://{hosts[0]}/", kind="canvas", allowed_hosts=tuple(hosts),
                signin_hosts=tuple(signin))


def test_signin_states_from_open_tabs():
    sites = [_site("Blackboard", ["learn.polyu.edu.hk"]), _site("eStudent", ["www38.polyu.edu.hk"]),
             _site("Canvas", ["canvas.example.edu"]), _site("Moodle", ["moodle.example.edu"])]
    tabs = [{"url": "https://learn.polyu.edu.hk/ultra/course", "title": "Courses",
             "html": '<h1>Courses</h1><button>Sign Out</button>'},
            # Bosco's PC: eStudent's start page offers only a Login button: that is not signed in
            {"url": "https://www38.polyu.edu.hk/eStudent/", "title": "eStudent",
             "html": '<h2>Welcome to eStudent</h2><a href="/eStudent/login">Login</a>'},
            {"url": "https://moodle.example.edu/my", "title": "Dashboard", "html": "<h1>Dashboard</h1>"}]
    got = {x["name"]: x["state"] for x in site_signin_states(sites, tabs)}
    assert got == {"Blackboard": "signed_in", "eStudent": "signed_out", "Canvas": "not_open", "Moodle": "unknown"}
    # the PolyU sign-in page (adfs) with no eStudent tab: on the sign-in page
    adfs = [{"url": "https://adfs.polyu.edu.hk/adfs/ls/?wa=x", "title": "Sign In"}]
    assert site_signin_states([_site("eStudent", ["www38.polyu.edu.hk"])], adfs)[0]["state"] == "signing_in"
    # without the page itself, an address and title are not proof of a sign-in
    bare = [{"url": "https://learn.polyu.edu.hk/ultra/course", "title": "Courses"}]
    assert site_signin_states([_site("Blackboard", ["learn.polyu.edu.hk"])], bare)[0]["state"] == "unknown"


@pytest.mark.raw_client
def test_agent_chrome_endpoints(tmp_path, monkeypatch):
    from secretary import chrome_launcher
    from secretary.collectors import cdp

    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    repo.ensure_default_sites(conn, now=NOW)
    conn.close()
    monkeypatch.setattr(chrome_launcher, "status", lambda s, tcp_probe: {"running": True, "port": 9333,
                                                                         "problem": None, "message": "Connected."})
    monkeypatch.setattr(cdp, "open_tabs", lambda url: [])
    opened = []
    monkeypatch.setattr(cdp, "open_new_tab", lambda url, target: opened.append(target))
    monkeypatch.setattr(chrome_launcher, "launch", lambda s, tcp_probe: (0, "Started the agent Chrome."))
    monkeypatch.setattr(chrome_launcher, "restart", lambda s, tcp_probe: (1, "Chrome was not found."))
    client = TestClient(_app(settings))
    d = client.get("/api/agent-chrome").json()
    assert d["running"] and d["sites"] and all(x["state"] == "not_open" for x in d["sites"])
    assert client.post("/api/agent-chrome/start", json={}).status_code == 403  # cross-site guard
    assert client.post("/api/agent-chrome/start", json={}, headers=HDR).json()["ok"]
    assert client.post("/api/agent-chrome/restart", json={"confirm": False}, headers=HDR).status_code == 400
    r = client.post("/api/agent-chrome/restart", json={"confirm": True}, headers=HDR)
    assert r.status_code == 409 and "not found" in r.json()["detail"]
    name = d["sites"][0]["name"]
    r = client.post("/api/agent-chrome/open-site", json={"name": name}, headers=HDR).json()
    assert r["ok"] and "never type passwords" in r["message"] and opened[0].startswith("https://")
    assert client.post("/api/agent-chrome/open-site", json={"name": "nope"}, headers=HDR).status_code == 404


def test_open_new_tab_only_opens_https_on_the_local_chrome():
    import httpx

    from secretary.collectors import cdp

    seen = []

    def handler(req):
        seen.append((req.method, str(req.url)))
        return httpx.Response(200, json={})
    cdp.open_new_tab("http://127.0.0.1:9333", "https://learn.polyu.edu.hk/", transport=httpx.MockTransport(handler))
    assert seen[0][0] == "PUT" and seen[0][1].startswith("http://127.0.0.1:9333/json/new?https://learn.polyu.edu.hk")
    with pytest.raises(cdp.CDPConnectionError):
        cdp.open_new_tab("http://10.0.0.5:9333", "https://learn.polyu.edu.hk/")
    with pytest.raises(cdp.CDPConnectionError):
        cdp.open_new_tab("http://127.0.0.1:9333", "javascript:alert(1)")


# ---------------------------------------------------------------- 4 and 8. the model server from the dashboard

def _files(tmp_path):
    exe = tmp_path / "llama-server.exe"
    exe.write_text("")
    base = tmp_path / "Nanbeige.gguf"
    base.write_text("")
    a, b = tmp_path / "deadline-lora.gguf", tmp_path / "triage-lora.gguf"
    a.write_text("")
    b.write_text("")
    return exe, base, a, b


def test_model_server_args_keep_experts_off_until_asked(tmp_path):
    exe, base, a, b = _files(tmp_path)
    s = _settings(tmp_path, llama_server_bin=str(exe), llm_model_file=str(base), llm_lora_files=f"{a},{b}",
                  llm_model="nanbeige4.3-3b-q4_k_m", llm_lora_by_step="extract:0,triage:1")
    plain = model_server.server_args(s, experts=False)
    assert "--lora" not in plain and plain[plain.index("--host") + 1] == "127.0.0.1"
    assert plain[plain.index("--alias") + 1] == "nanbeige4.3-3b-q4_k_m" and plain[plain.index("--port") + 1] == "8080"
    exp = model_server.server_args(s, experts=True)
    assert exp.count("--lora") == 2 and exp[-1] == "--lora-init-without-apply"  # applied per request only
    assert exp.index(str(a)) < exp.index(str(b))  # adapter ids follow the file order


def test_model_server_start_stop_and_status(tmp_path):
    exe, base, a, b = _files(tmp_path)
    s = _settings(tmp_path, llama_server_bin=str(exe), llm_model_file=str(base), llm_lora_files=f"{a},{b}")
    down = lambda url: {"up": False, "error": "offline"}  # noqa: E731
    up = lambda url: {"up": True, "models": ["m"], "adapters": []}  # noqa: E731
    # experts need the step routing too
    assert model_server.missing(s, experts=True) == ["which step uses which expert (campus experts)"]
    calls = []
    code, msg = model_server.start(s, experts=False, probe=down,
                                   popen=lambda args, **kw: calls.append(args) or SimpleNamespace(pid=4321))
    assert code == 0 and "base model only" in msg and calls[0][0] == str(exe)
    assert json.loads((tmp_path / "model-server.json").read_text())["pid"] == 4321
    assert model_server.start(s, experts=False, probe=up)[0] == 1  # one server at a time
    st = model_server.status(s, probe=down, alive=lambda pid: pid == 4321)
    assert st["started_here"] and not st["up"] and "starting" in st["message"]
    killed = []
    code, msg = model_server.stop(s, alive=lambda pid: pid == 4321 and not killed, kill=killed.append,
                                  sleep=lambda t: None)
    assert code == 0 and killed == [4321] and not (tmp_path / "model-server.json").exists()
    # a server started elsewhere (LM Studio) is never closed from here
    code, msg = model_server.stop(s, alive=lambda pid: False, probe=up)
    assert code == 1 and "not started from the dashboard" in msg
    st = model_server.status(s, probe=down, alive=lambda pid: False)
    assert "offline" in st["message"] and "keywords" in st["message"]


def test_model_server_refuses_another_program(tmp_path):
    exe, base, a, b = _files(tmp_path)
    bad = tmp_path / "evil.exe"
    bad.write_text("")
    s = _settings(tmp_path, llama_server_bin=str(bad), llm_model_file=str(base))
    code, msg = model_server.start(s, experts=False, probe=lambda u: {"up": False},
                                   popen=lambda *a, **k: pytest.fail("must not run"))
    assert code == 1


@pytest.mark.raw_client
def test_model_server_endpoints(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(model_server, "status", lambda s: {"up": False, "message": "The local model is offline."})
    monkeypatch.setattr(model_server, "start", lambda s, experts: (1, "Set the model file (.gguf) first."))
    client = TestClient(_app(settings))
    assert client.get("/api/model-server").json()["up"] is False
    assert client.post("/api/model-server/start", json={"experts": False}).status_code == 403
    r = client.post("/api/model-server/start", json={"experts": True}, headers=HDR)
    assert r.status_code == 409 and "model file" in r.json()["detail"]


def test_model_offline_note_in_ask():
    html = STATIC.read_text(encoding="utf-8")
    assert "function modelNote()" in html and "understand you by keywords only" in html


# ---------------------------------------------------------------- 8. settings with buttons (a card saves them)

def test_new_settings_parse_and_refuse_the_wrong_thing(tmp_path):
    exe, base, a, b = _files(tmp_path)
    notes = tmp_path / "Notes"
    notes.mkdir()
    assert find_spec("notes folder").parse(str(notes)) == str(notes)
    assert find_spec("notes folder").parse("off") == "off"
    with pytest.raises(SettingEditError):
        find_spec("notes folder").parse(str(tmp_path / "missing"))
    with pytest.raises(SettingEditError):
        find_spec("notes folder").parse("Notes")  # a relative path
    assert find_spec("model server program").parse(str(exe)) == str(exe)
    evil = tmp_path / "cmd.exe"
    evil.write_text("")
    with pytest.raises(SettingEditError):
        find_spec("model server program").parse(str(evil))
    assert find_spec("expert files").parse(f"{a}, {b}") == f"{a},{b}"
    with pytest.raises(SettingEditError):
        find_spec("expert files").parse(f"{a}, {tmp_path / 'x.txt'}")
    assert find_spec("model server program").safety  # it names a program the dashboard runs


def test_notes_folder_and_email_sending_changes_take_effect(tmp_path):
    notes = tmp_path / "Notes"
    notes.mkdir()
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    try:
        apply_overrides(settings, conn)  # what the app does at start: this Settings object follows the changes
        pc = plan_change(conn, settings, "notes folder", str(notes))
        apply_change(conn, settings, {"setting_key": pc.key, "new_value": pc.new, "old_value": pc.old}, now=NOW)
        assert isinstance(settings.notes_dir, Path) and settings.notes_dir == notes
        pc = plan_change(conn, settings, "email sending", "send")
        assert pc.safety  # loosens: the card says so
        apply_change(conn, settings, {"setting_key": pc.key, "new_value": pc.new, "old_value": pc.old,
                                      "safety": True}, now=NOW)
        assert settings.email_send_mode == "send"
        pc = plan_change(conn, settings, "notes folder", "off")
        apply_change(conn, settings, {"setting_key": pc.key, "new_value": pc.new, "old_value": pc.old}, now=NOW)
        assert settings.notes_dir is None
    finally:
        conn.close()


def test_apply_change_with_an_unknown_key_is_refused_cleanly(tmp_path):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    try:
        with pytest.raises(SettingEditError):
            apply_change(conn, settings, {"setting_key": "nope", "new_value": 1, "old_value": 0}, now=NOW)
    finally:
        conn.close()


def test_setting_values_endpoint(tmp_path):
    settings = _settings(tmp_path)
    d = TestClient(_app(settings)).get("/api/setting-values").json()["settings"]
    assert d["email_send_mode"]["raw"] == "drafts" and d["notes_dir"]["value"] == "(not set)"
    assert "llama_server_bin" in d and "llm_lora_files" in d


# ---------------------------------------------------------------- 7. Settings has jump links; sections exist

def test_settings_page_has_jump_links_and_the_new_sections():
    html = STATIC.read_text(encoding="utf-8")
    assert "function settingsNav(host)" in html and "sec-nav" in html
    for fn in ("loadModelServer(host)", "loadAgentChrome(host)", "loadSendingAndNotes(host)"):
        assert fn in html, fn
    for path in ("/api/model-server", "/api/agent-chrome", "/api/agent-chrome/open-site", "/api/setting-values"):
        assert path in html, path
    assert re.search(r"openAsk\('set email sending to '", html) and "set notes folder to" in html
