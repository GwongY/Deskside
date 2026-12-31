"""One AI switch that holds everywhere, a short Settings page, and the look (docs/SETTINGS_ROUND3_PLAN.md). No model."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from secretary import settings_edit, undo
from secretary.chat import settings_chat
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.dashboard.page import page_html
from secretary.dashboard.setup_status import setup_status
from secretary.llm import on_demand, server
from secretary.store.db import connect

NOW = datetime(2026, 12, 29, 9, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", data_label="simulated")


@pytest.fixture
def conn(settings):
    c = connect(settings.db_path)
    yield c
    c.close()


@pytest.fixture
def client(settings):
    return TestClient(create_dashboard_app(settings.db_path, settings=settings), base_url="http://127.0.0.1:8765")


# ---------------------------------------------------------------- one AI switch

def test_the_switch_takes_talking_with_it_and_brings_it_back(client):
    settings = client.app.state.voice.settings  # the app works on its own copy
    client.post("/api/voice", json={"enabled": True})
    off = client.post("/api/voice", json={"ai": False}).json()
    assert not off["enabled"] and on_demand.turned_off(settings) and not settings.desktop_control_enabled
    on = client.post("/api/voice", json={"ai": True}).json()
    assert on["enabled"] and settings.desktop_control_enabled and not on_demand.turned_off(settings)


def test_the_switch_never_turns_talking_on_by_itself(client):
    settings = client.app.state.voice.settings  # the app works on its own copy
    client.post("/api/voice", json={"ai": False})
    on = client.post("/api/voice", json={"ai": True}).json()
    assert not on["enabled"] and not settings.desktop_control_enabled and not on_demand.turned_off(settings)
    # talking turned off on its own while the AI was on stays off too
    client.post("/api/voice", json={"enabled": True})
    for _ in range(2):
        client.post("/api/voice", json={"ai": False})
    assert client.post("/api/voice", json={"ai": True}).json()["enabled"]
    client.post("/api/voice", json={"enabled": False})
    assert not client.post("/api/voice", json={"ai": True}).json()["enabled"]


def test_the_desktop_shortcut_respects_off(settings, monkeypatch):
    import ctypes
    import importlib
    import sys
    from pathlib import Path

    # the launcher is Windows only; its start_model is not
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: MagicMock(), raising=False)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    sys.modules.pop("open_app", None)
    try:
        open_app = importlib.import_module("open_app")
    except (AttributeError, ImportError, OSError):
        pytest.skip("the launcher cannot be loaded on this system")
    started = []
    monkeypatch.setattr(open_app.on_demand, "start", lambda *a, **k: started.append(1) or True)
    monkeypatch.setattr(open_app.on_demand, "gpu_in_use", lambda **k: False)
    monkeypatch.setattr(open_app, "server_status", lambda u: {"up": False})
    on_demand.set_owner_off(settings, True)
    open_app.start_model(settings)
    assert not started and on_demand.turned_off(settings)
    on_demand.set_owner_off(settings, False)
    open_app.start_model(settings)
    assert started
    # "No" to the busy graphics card is for this time only
    monkeypatch.setattr(open_app.on_demand, "gpu_in_use", lambda **k: True)
    monkeypatch.setattr(open_app, "say", lambda *a, **k: False)
    open_app.start_model(settings)
    assert len(started) == 1 and not on_demand.turned_off(settings)


def test_a_restart_and_the_checklist_respect_off(settings, conn, monkeypatch):
    monkeypatch.setattr(on_demand, "available", lambda s: True)
    monkeypatch.setattr(server, "_read_state", lambda s, *a: {"pid": 0, "experts": False})
    monkeypatch.setattr(server, "start", lambda *a, **k: (0, "started"))
    off = lambda url: {"up": False}  # noqa: E731
    assert server.resume_after_restart(settings, probe=off) == ["model"]
    on_demand.set_owner_off(settings, True)
    assert server.resume_after_restart(settings, probe=off) == []
    row = setup_status(settings, conn, tcp_probe=lambda h, p: False)["checks"][0]
    assert row["id"] == "model" and row["state"] == "ok" and "turned it off" in row["detail"]


# ---------------------------------------------------------------- the look

def test_the_look_by_button_and_by_chat(client, settings, conn):
    assert client.get("/api/home").json()["look"] == {"theme": "system", "water": True}
    assert client.put("/api/look", json={"theme": "#1e4d5f", "water": False}).status_code == 200
    assert client.get("/api/home").json()["look"] == {"theme": "#1e4d5f", "water": False}
    for bad in ({"theme": "red"}, {"theme": "#12"}, {"theme": "url(x)"}, {"colour": "#000000"}):
        assert client.put("/api/look", json=bad).status_code == 422
    for words, value in (("dark mode", "dark"), ("look", "light"), ("background colour", "#AABBCC"), ("moving water", "on")):
        planned = settings_edit.plan_change(conn, settings, words, value)
        assert settings_chat.is_everyday(planned)
        settings_edit.apply_change(conn, settings, planned.arguments(), now=NOW)
    assert client.get("/api/home").json()["look"] == {"theme": "#aabbcc", "water": True}
    last = conn.execute("SELECT id FROM undo_entry ORDER BY id DESC LIMIT 2").fetchall()[-1][0]
    assert undo.undo(conn, last, now=NOW).ok
    assert client.get("/api/home").json()["look"]["theme"] == "white"
    with pytest.raises(settings_edit.SettingEditError):
        settings_edit.plan_change(conn, settings, "theme", "javascript:1")
    for key in ("theme", "water"):
        assert key in settings_chat.WORDS and any(s.key == key for s in settings_chat.changeable())


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_words_stay_readable_on_any_colour():
    html = page_html()
    code = "\n".join(re.search(rf"^function {n}\(.*?^}}|^function {n}\(.*?}}$", html, re.M | re.S).group(0)
                     for n in ("hexRgb", "brightness", "ownColour"))
    code += """
var worst = 99, h = ['00', '40', '80', 'bb', 'ff'];
h.forEach(r => h.forEach(g => h.forEach(b => {
  var o = ownColour('#' + r + g + b), t = brightness(hexRgb(o.theme === 'light' ? '#475569' : '#a9b4c8')), c = brightness(o.rgb);
  worst = Math.min(worst, (Math.max(t, c) + .05) / (Math.min(t, c) + .05));
}))); console.log(JSON.stringify([worst, ownColour('#ffffff').theme, ownColour('#000000').theme]));"""
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30, check=True).stdout
    worst, white, black = json.loads(out)
    assert worst >= 4.5 and (white, black) == ("light", "dark")


# ---------------------------------------------------------------- a short page

def test_every_heading_a_link_can_name_is_in_settings():
    """openSettingsSection finds a part by its heading: the ones the chat and the checklist name must exist."""
    html = page_html()
    folds = html[html.index("var SETTINGS_FOLDS"):html.index("var openFolds")].replace("\\u2014", "—").replace("\\u2019", "’")
    vault_folds = html[html.index("var VAULT_FOLDS"):html.index("VAULT_FOLDS.forEach")]
    basic = {"AI", "Sites", "Reminders", "Look"}
    from secretary.chat.intents import _SETTINGS_GUIDE

    for _words, section, _how, _say in _SETTINGS_GUIDE:
        assert section in basic or f"['{section}'," in folds or f"['{section}'," in vault_folds, section
    for name in basic:
        assert f"sec(host, '{name}')" in html
    for heading, draw in re.findall(r"\['([^']+)', (load\w+)[\],]", folds):
        assert f"function {draw}(" in html, heading


def test_the_start_button_in_the_chat_turns_the_switch_on():
    html = page_html()
    start = html[html.index("function startTheAi("):html.index("/* The sign-in hand-off")]
    assert "'/api/voice', {ai: true}" in start and "openSettingsSection('AI')" in start and "ask(" not in start


def test_no_second_switch_for_the_ai_is_left():
    html = page_html()
    for gone in ("Start (base model)", "Start helper", "Stop helper", "Show advanced settings", "'Moving background')", "Talk to the AI'"):
        assert gone not in html, gone


def test_vision_uses_the_main_switch_and_keeps_optional_setup(client):
    html = page_html()
    assert "Download the helper" in html and "/api/vision-server" not in html
    assert client.get("/api/vision-server").status_code == 404
    for action in ("start", "stop"):
        assert client.post(f"/api/vision-server/{action}").status_code == 404
