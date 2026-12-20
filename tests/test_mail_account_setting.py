"""Settings -> Mail account: the Gmail address and Google app password are pasted once in the dashboard (never in
chat), sealed on this PC, tested read-only, and never sent back (Bosco, 20 Dec: "Move Gmail setup too")."""
from __future__ import annotations

import imaplib
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from secretary import secret_store
from secretary.collectors import gmail
from secretary.config import Settings
from secretary.store.db import connect

NOW = datetime(2026, 12, 20, 23, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))
HDR = {"X-Secretary-Request": "1"}
PW = "abcd efgh ijkl mnop"


class FakeImap:
    def __init__(self, host, refuse=None, folder_ok=True):
        self.host, self.refuse, self.folder_ok, self.calls = host, refuse, folder_ok, []

    def login(self, user, password):
        self.calls.append(("login", user, len(password)))
        if self.refuse:
            raise imaplib.IMAP4.error(self.refuse)

    def list(self, directory='""', pattern="*"):
        return "OK", [b'(\\HasNoChildren \\All) "/" "[Gmail]/All Mail"']

    def select(self, mailbox="INBOX", readonly=False):
        self.calls.append(("select", readonly))
        return ("OK" if self.folder_ok else "NO"), [b"1"]

    def uid(self, *a):
        raise AssertionError("the test sign-in reads no message")

    def logout(self):
        self.calls.append(("logout",))


def test_login_test_is_read_only_and_plain():
    seen = []

    def factory(host):
        seen.append(FakeImap(host))
        return seen[-1]
    ok, msg = gmail.test_login("me@gmail.com", PW, imap_factory=factory)
    assert ok and "read-only" in msg and ("select", True) in seen[0].calls and seen[0].calls[-1] == ("logout",)
    assert seen[0].calls[0] == ("login", "me@gmail.com", 16)  # spaces dropped
    ok, msg = gmail.test_login("me@gmail.com", PW,
                               imap_factory=lambda h: FakeImap(h, refuse="[AUTHENTICATIONFAILED] Invalid credentials"))
    assert not ok and "refused" in msg and PW not in msg and "Invalid credentials" not in msg
    ok, msg = gmail.test_login("me@gmail.com", PW,
                               imap_factory=lambda h: FakeImap(h, refuse="Application-specific password required"))
    assert not ok and "app password" in msg

    def down(host):
        raise OSError("no network")
    assert gmail.test_login("me@gmail.com", PW, imap_factory=down) == (
        False, "Could not reach Gmail. Check this PC's internet connection, then try again.")


def test_values_are_checked_and_sealed_together(tmp_path):
    from types import SimpleNamespace

    s = SimpleNamespace(db_path=str(tmp_path / "s.db"), gmail_address="", gmail_app_password="")
    with pytest.raises(secret_store.SecretError):
        secret_store.save_many(s, {"gmail_address": "me@gmail.com", "gmail_app_password": "MyNormalPassword1!"},
                               now=NOW)
    assert not (tmp_path / secret_store.FILE_NAME).exists() and s.gmail_address == ""  # nothing half-saved
    secret_store.save_many(s, {"gmail_address": "Me@Gmail.com", "gmail_app_password": PW}, now=NOW)
    assert s.gmail_address == "me@gmail.com" and s.gmail_app_password == "abcdefghijklmnop"
    fresh = SimpleNamespace(db_path=s.db_path, gmail_address="", gmail_app_password="")
    assert sorted(secret_store.apply(fresh)) == ["gmail_address", "gmail_app_password"]
    assert fresh.gmail_app_password == "abcdefghijklmnop"


@pytest.mark.raw_client
def test_mail_account_endpoints_confirm_test_and_hide_the_password(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from secretary.dashboard.app import create_dashboard_app

    settings = Settings(_env_file=None, db_path=tmp_path / "secretary.db", finance_db_path=tmp_path / "f.db",
                        data_label="simulated", gmail_address="", gmail_app_password="")
    connect(settings.db_path).close()
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW))
    d = client.get("/api/mail-account").json()
    assert d["configured"] is False and d["password"]["set"] is False
    tried = []
    monkeypatch.setattr(gmail, "test_login", lambda a, p: tried.append((a, len(p))) or (True, "Connected to Gmail."))
    body = {"address": "me@gmail.com", "app_password": PW}
    assert client.post("/api/mail-account/test", json=body).status_code == 403  # cross-site guard
    r = client.post("/api/mail-account/test", json=body, headers=HDR)
    assert r.json() == {"ok": True, "message": "Connected to Gmail."} and tried == [("me@gmail.com", 16)]
    assert client.post("/api/mail-account", json=body, headers=HDR).status_code == 400  # not confirmed
    r = client.post("/api/mail-account", json={**body, "confirm": True}, headers=HDR)
    assert r.status_code == 200 and "abcdefghijklmnop" not in r.text and r.json()["configured"]
    d = client.get("/api/mail-account").json()
    assert d["address"] == "me@gmail.com" and d["password"]["set"] and "abcdefghijklmnop" not in json.dumps(d)
    # change only the address: the saved app password stays
    r = client.post("/api/mail-account", json={"address": "other@gmail.com", "confirm": True}, headers=HDR)
    assert r.status_code == 200 and r.json()["configured"] and r.json()["address"] == "other@gmail.com"
    conn = connect(settings.db_path)
    try:
        rows = [x[0] for x in conn.execute("SELECT detail FROM audit WHERE event = 'secret_changed'")]
    finally:
        conn.close()
    assert rows and all("abcdefghijklmnop" not in str(x) and "gmail.com" not in str(x) for x in rows)
    r = client.post("/api/mail-account", json={"remove": True, "confirm": True}, headers=HDR)
    assert r.status_code == 200 and client.get("/api/mail-account").json()["configured"] is False


def test_no_setup_step_points_to_env_any_more(tmp_path):
    from secretary import settings_edit
    from secretary.chat.intents import detect_settings_guide

    assert "Settings -> Mail account" in settings_edit.SECRET_REPLY
    assert settings_edit.classify_name("gmail address")[0] == "secret"  # never set by chat
    assert settings_edit.find_spec("chrome program").key == "chrome_path"
    assert settings_edit.find_spec("speech model folder").key == "whisper_model_dir"
    assert detect_settings_guide("how do I set up my gmail?").section == "Mail account"
    html = (Path(__file__).resolve().parent.parent / "secretary" / "dashboard" / "static" / "index.html").read_text(
        encoding="utf-8")
    assert "function loadMailAccount" in html and "pw.input.type = 'password'" in html
    assert "settingPathRow(body, 'chrome_path'" in html and "settingPathRow(body, 'whisper_model_dir'" in html
    src = Path(__file__).resolve().parent.parent / "secretary"
    for f in ("dashboard/setup_status.py", "chrome_launcher.py", "transcribe.py"):
        text = (src / f).read_text(encoding="utf-8")
        assert "in .env" not in text and "to .env" not in text, f
