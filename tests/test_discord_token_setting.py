"""Settings -> Discord bot: the bot token is pasted once in the dashboard (never in chat), sealed on this PC,
never sent back, and the bot's Start works with no .env editing (Bosco, 20 Dec: "add token")."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from secretary import secret_store
from secretary.config import Settings
from secretary.store.db import connect

NOW = datetime(2026, 12, 20, 22, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))
HDR = {"X-Secretary-Request": "1"}
TOKEN = "MTA5ODc2NTQzMjEwOTg3NjU0Mw.GaBcDe.abcdefghijklmnopqrstuvwxyz0123456789AB"


def test_token_is_checked_saved_and_never_returned(tmp_path):
    s = SimpleNamespace(db_path=str(tmp_path / "s.db"), discord_bot_token="")
    with pytest.raises(secret_store.SecretError):
        secret_store.save(s, "discord_bot_token", "my token is hunter2", now=NOW)
    with pytest.raises(secret_store.SecretError):
        secret_store.save(s, "gmail_app_password", TOKEN, now=NOW)  # only the bot token is saved here
    info = secret_store.save(s, "discord_bot_token", "Bot " + TOKEN, now=NOW)
    assert info["set"] and info["source"] == "app" and TOKEN not in json.dumps(info)
    assert s.discord_bot_token == TOKEN  # the running app uses it at once
    stored = (tmp_path / secret_store.FILE_NAME).read_text(encoding="utf-8")
    fresh = SimpleNamespace(db_path=s.db_path, discord_bot_token="from-env")
    assert secret_store.apply(fresh) == ["discord_bot_token"] and fresh.discord_bot_token == TOKEN  # app wins
    if stored.count("dpapi1:"):
        assert TOKEN not in stored  # sealed with Windows
    info = secret_store.clear(s, "discord_bot_token", env_value="")
    assert not info["set"] and s.discord_bot_token == ""


@pytest.mark.raw_client
def test_token_endpoint_needs_confirm_and_hides_the_value(tmp_path):
    from fastapi.testclient import TestClient

    from secretary.dashboard.app import create_dashboard_app

    settings = Settings(_env_file=None, db_path=tmp_path / "secretary.db", finance_db_path=tmp_path / "f.db",
                        data_label="simulated", discord_bot_token="")
    connect(settings.db_path).close()
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW))
    d = client.get("/api/discord-bot").json()
    assert d["token"]["set"] is False and d["can_start"] is False and "bot token" in d["message"]
    assert client.post("/api/discord-bot/token", json={"value": TOKEN, "confirm": True}).status_code == 403
    assert client.post("/api/discord-bot/token", json={"value": TOKEN}, headers=HDR).status_code == 400
    bad = client.post("/api/discord-bot/token", json={"value": "hello", "confirm": True}, headers=HDR)
    assert bad.status_code == 400 and "hello" not in bad.text
    r = client.post("/api/discord-bot/token", json={"value": TOKEN, "confirm": True}, headers=HDR)
    assert r.status_code == 200 and TOKEN not in r.text and r.json()["token"]["source"] == "app"
    d = client.get("/api/discord-bot").json()
    assert d["token"]["set"] and d["can_start"] is True and TOKEN not in json.dumps(d)
    conn = connect(settings.db_path)
    try:
        rows = [r[0] for r in conn.execute("SELECT detail FROM audit WHERE event = 'secret_changed'")]
    finally:
        conn.close()
    assert rows and all(TOKEN not in str(x) for x in rows)
    r = client.post("/api/discord-bot/token", json={"clear": True, "confirm": True}, headers=HDR)
    assert r.status_code == 200 and client.get("/api/discord-bot").json()["token"]["set"] is False


def test_chat_never_takes_the_token_and_points_to_settings(tmp_path):
    from secretary import settings_edit

    assert "Settings -> Discord bot" in settings_edit.SECRET_REPLY
    html = (Path(__file__).resolve().parent.parent / "secretary" / "dashboard" / "static" / "index.html").read_text(
        encoding="utf-8")
    assert "/api/discord-bot/token" in html and "tok.input.type = 'password'" in html
    assert "Save this token?" in html  # confirmed on the page before it is saved
