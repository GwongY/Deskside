"""Offline tests for local Desktop Google OAuth (secretary/collectors/gmail_oauth.py)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
from datetime import datetime, timezone
from email.message import EmailMessage

from fastapi.testclient import TestClient

from secretary.collectors import gmail_oauth
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.safety import egress

NOW = datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc)
HDR = {"X-Secretary-Request": "1"}


def _raw_email_b64(sender: str, subject: str, body: str) -> str:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "student@polyu.edu.hk"
    msg["Subject"] = subject
    msg["Date"] = "Thu, 31 Dec 2026 09:00:00 +0800"
    msg["Message-ID"] = f"<{abs(hash(subject))}@example.edu>"
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).rstrip(b"=").decode("ascii")


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def test_pkce_s256_format() -> None:
    verifier, challenge = gmail_oauth.make_pkce()
    assert len(verifier) >= 43
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert challenge == expected


def test_config_sealed_storage_and_disconnect(tmp_path) -> None:
    s = Settings(_env_file=None, db_path=tmp_path / "app.db")
    st = gmail_oauth.save_client_config(s, "12345.apps.googleusercontent.com", "my-secret-value")
    assert st["client_configured"] is True and st["connected"] is False
    import sys
    raw_file = (tmp_path / gmail_oauth.FILE_NAME).read_text(encoding="utf-8")
    if sys.platform == "win32":
        assert "my-secret-value" not in raw_file or not raw_file  # DPAPI-sealed on Windows

    gmail_oauth._save_tokens(s, "rt-super-secret", "student@gmail.com")
    st2 = gmail_oauth.status(s)
    assert st2["connected"] is True and st2["address"] == "student@gmail.com"
    assert "rt-super-secret" not in json.dumps(st2)

    st3 = gmail_oauth.disconnect(s, keep_client=True)
    assert st3["connected"] is False and st3["client_configured"] is True


def test_multi_account_save_disconnect_and_collect(tmp_path) -> None:
    s = Settings(_env_file=None, db_path=tmp_path / "multi.db")
    gmail_oauth.save_client_config(s, "12345.apps.googleusercontent.com")
    gmail_oauth._save_tokens(s, "rt-one", "one@gmail.com")
    gmail_oauth._save_tokens(s, "rt-two", "two@gmail.com")

    st = gmail_oauth.status(s)
    assert st["connected"] is True
    assert [a["address"] for a in st["accounts"]] == ["one@gmail.com", "two@gmail.com"]

    msg_one = _raw_email_b64("PolyU <a@polyu.edu.hk>", "Mail 1", "Body 1.")
    msg_two = _raw_email_b64("PolyU <b@polyu.edu.hk>", "Mail 2", "Body 2.")
    seen_rt: list[str] = []

    def fake_opener(req, timeout=20):
        url = req.full_url
        if "oauth2.googleapis.com/token" in url:
            body = req.data.decode("utf-8") if req.data else ""
            if "rt-one" in body:
                seen_rt.append("rt-one")
                return _FakeResp(json.dumps({"access_token": "tok-1"}).encode("utf-8"))
            seen_rt.append("rt-two")
            return _FakeResp(json.dumps({"access_token": "tok-2"}).encode("utf-8"))
        auth = req.headers.get("Authorization", "")
        if "/messages?" in url:
            mid = "m1" if "tok-1" in auth else "m2"
            return _FakeResp(json.dumps({"messages": [{"id": mid}]}).encode("utf-8"))
        if "/messages/m1?" in url:
            return _FakeResp(json.dumps({"id": "m1", "raw": msg_one}).encode("utf-8"))
        if "/messages/m2?" in url:
            return _FakeResp(json.dumps({"id": "m2", "raw": msg_two}).encode("utf-8"))
        raise AssertionError(f"Unexpected URL: {url}")

    pages = gmail_oauth.collect_gmail_oauth_messages(
        s, query="newer_than:7d", max_results=5, now=NOW, opener=fake_opener
    )
    assert seen_rt == ["rt-one", "rt-two"]
    assert {p.title for p in pages} == {"Mail 1", "Mail 2"}

    st_after = gmail_oauth.disconnect(s, address="one@gmail.com")
    assert st_after["connected"] is True
    assert [a["address"] for a in st_after["accounts"]] == ["two@gmail.com"]


def test_collect_gmail_oauth_messages_routes_finance_and_campus(tmp_path) -> None:
    s = Settings(_env_file=None, db_path=tmp_path / "app.db")
    gmail_oauth.save_client_config(s, "12345.apps.googleusercontent.com")
    gmail_oauth._save_tokens(s, "refresh-token-1", "me@gmail.com")

    campus_b64 = _raw_email_b64("PolyU <info@polyu.edu.hk>", "Assignment due Friday", "Submit by 5pm Friday.")
    bank_b64 = _raw_email_b64("HSBC <alerts@hsbc.com.hk>", "Your eStatement", "Balance ready.")

    def fake_opener(req, timeout=20):
        url = req.full_url
        if "oauth2.googleapis.com/token" in url:
            return _FakeResp(json.dumps({"access_token": "tok-123"}).encode("utf-8"))
        if url.endswith("/messages?q=newer_than%3A7d&maxResults=10") or "/messages?" in url:
            return _FakeResp(json.dumps({"messages": [{"id": "m1"}, {"id": "m2"}]}).encode("utf-8"))
        if "/messages/m1?" in url:
            return _FakeResp(json.dumps({"id": "m1", "raw": campus_b64}).encode("utf-8"))
        if "/messages/m2?" in url:
            return _FakeResp(json.dumps({"id": "m2", "raw": bank_b64}).encode("utf-8"))
        raise AssertionError(f"Unexpected URL: {url}")

    finance_seen = []
    pages = gmail_oauth.collect_gmail_oauth_messages(
        s, query="newer_than:7d", max_results=10, now=NOW, finance_sink=finance_seen.append, opener=fake_opener
    )
    assert len(pages) == 1 and "Assignment due Friday" in pages[0].title
    assert len(finance_seen) == 1 and "eStatement" in finance_seen[0].title


def test_egress_allows_google_oauth_hosts_only_when_configured(tmp_path) -> None:
    s = Settings(_env_file=None, db_path=tmp_path / "app.db")
    egress.reset_for_tests()
    egress.install(s, process="test", db_path=s.db_path)
    assert egress.classify("oauth2.googleapis.com") == egress.UNEXPECTED
    assert egress.classify("gmail.googleapis.com") == egress.UNEXPECTED

    gmail_oauth.save_client_config(s, "12345.apps.googleusercontent.com")
    egress.refresh_accounts(s)
    assert egress.classify("oauth2.googleapis.com") == egress.GMAIL_IMAP
    assert egress.classify("gmail.googleapis.com") == egress.GMAIL_IMAP
    egress.reset_for_tests()


def test_google_oauth_dashboard_routes(tmp_path) -> None:
    db = tmp_path / "oauth.db"
    s = Settings(_env_file=None, db_path=db)
    client = TestClient(create_dashboard_app(db, settings=s, now_fn=lambda: NOW))

    r0 = client.get("/api/mail-account/google-oauth")
    assert r0.status_code == 200 and r0.json()["connected"] is False

    bad = client.post("/api/mail-account/google-oauth/config", json={"client_id": "bad"}, headers=HDR)
    assert bad.status_code == 400

    cfg = client.post(
        "/api/mail-account/google-oauth/config",
        json={"client_id": "12345.apps.googleusercontent.com"},
        headers=HDR,
    )
    assert cfg.status_code == 200 and cfg.json()["client_configured"] is True

    disc = client.post("/api/mail-account/google-oauth/disconnect", json={}, headers=HDR)
    assert disc.status_code == 200 and disc.json()["connected"] is False
