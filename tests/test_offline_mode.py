"""A3 of docs/LOYAL_UPGRADES_SPEC.md: the offline switch. Offline: no socket leaves this process."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from secretary.safety import egress

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


def cfg(**kw):
    base = dict(egress_enforce=True, discord_bot_token="x", gmail_configured=True, db_path=None, offline_mode=False)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def _reset():
    yield
    egress.install(cfg(), process="app")
    egress._STATE.active = False


def test_offline_makes_every_outside_host_unexpected():
    egress.install(cfg(offline_mode=True), process="collect")
    assert egress.is_offline()
    assert egress.classify("127.0.0.1", 8080) == egress.LOOPBACK
    assert egress.classify("gateway.discord.gg", 443) == egress.UNEXPECTED
    assert egress.classify("imap.gmail.com", 993) == egress.UNEXPECTED


def test_offline_blocks_even_when_enforce_is_off():
    egress.install(cfg(offline_mode=True, egress_enforce=False), process="collect")
    with pytest.raises(PermissionError):
        egress._audit_hook("socket.connect", (None, ("203.0.113.5", 443)))


def test_offline_blocks_a_discord_and_a_gmail_control_connection():
    egress.install(cfg(offline_mode=True), process="bot")
    egress._remember_ip("203.0.113.10", "gateway.discord.gg")
    egress._remember_ip("203.0.113.11", "imap.gmail.com")
    for ip in ("203.0.113.10", "203.0.113.11"):
        with pytest.raises(PermissionError):
            egress._audit_hook("socket.connect", (None, (ip, 443)))


def test_refresh_turns_offline_on_and_off_in_a_running_process():
    egress.install(cfg(), process="dashboard")
    assert egress.classify("imap.gmail.com", 993) == egress.GMAIL_IMAP
    egress.refresh_enforce(cfg(offline_mode=True))
    assert egress.classify("imap.gmail.com", 993) == egress.UNEXPECTED
    egress.refresh_enforce(cfg(offline_mode=False))
    assert egress.classify("imap.gmail.com", 993) == egress.GMAIL_IMAP


def test_offline_is_a_safety_setting_and_turning_it_off_loosens():
    from secretary.settings_edit import _BY_KEY

    spec = _BY_KEY["offline_mode"]
    assert spec.safety
    assert spec.loosens(True, False) and not spec.loosens(False, True)


def test_collect_skips_live_sources_when_offline(tmp_path):
    from secretary.config import Settings
    from secretary.pipeline.collect import collect_all
    from secretary.store.db import connect

    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", offline_mode=True,
                        gmail_address="a@example.com", gmail_app_password="x" * 16)

    class _NoLLM:
        def complete_json(self, **_kw):
            raise AssertionError("nothing should reach the model")

    collect_all(settings, _NoLLM(), now=NOW, live=True)
    conn = connect(settings.db_path)
    events = [r["event"] for r in conn.execute("SELECT event FROM audit WHERE actor = 'collector'")]
    conn.close()
    assert events.count("offline_skipped") == 2
    assert "gmail_error" not in events and "cdp_error" not in events


def test_scout_refuses_when_offline():
    from secretary.pipeline import live_scout

    class _Repo:
        @staticmethod
        def get_opportunity(_conn, _id):
            return SimpleNamespace(official_url="https://example.org/apply")

    settings = SimpleNamespace(offline_mode=True)
    orig = live_scout.repo
    live_scout.repo = _Repo
    try:
        with pytest.raises(PermissionError, match="Offline"):
            live_scout.run_scout(None, None, 1, now=NOW, tz=timezone.utc, settings=settings)
    finally:
        live_scout.repo = orig


def test_home_reports_offline(tmp_path):
    from secretary.config import Settings
    from secretary.dashboard.home import build_home
    from secretary.store.db import connect

    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", offline_mode=True)
    conn = connect(settings.db_path)
    try:
        assert build_home(conn, settings, now=NOW, quarantine_count=0)["offline_mode"] is True
    finally:
        conn.close()
