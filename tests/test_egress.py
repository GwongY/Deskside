"""A1 of docs/PRIVACY_PROOF_SPEC.md: the network ledger. Offline: only loopback sockets are opened."""
from __future__ import annotations

import socket
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from secretary.safety import egress
from secretary.store.db import connect

NOW = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)


def cfg(**kw):
    base = dict(egress_enforce=True, discord_bot_token="", gmail_configured=False, db_path=None)
    base.update(kw)
    return SimpleNamespace(**base)


def rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM egress_event ORDER BY category, host")]


def test_classify():
    egress.install(cfg(discord_bot_token="x", gmail_configured=True), process="bot")
    assert egress.classify("127.0.0.1", 8080) == egress.LOOPBACK
    assert egress.classify("localhost", 8080) == egress.LOOPBACK
    assert egress.classify("gateway.discord.gg", 443) == egress.DISCORD
    assert egress.classify("imap.gmail.com", 993) == egress.GMAIL_IMAP
    assert egress.classify("203.0.113.5", 443) == egress.UNEXPECTED
    egress.install(cfg(), process="bot")  # not configured: not an allowed destination
    assert egress.classify("gateway.discord.gg", 443) == egress.UNEXPECTED
    assert egress.classify("imap.gmail.com", 993) == egress.UNEXPECTED


def test_hook_is_inert_until_installed():
    egress._ensure_hook()
    egress._audit_hook("socket.connect", (None, ("203.0.113.5", 443)))  # must not raise or record
    assert egress.pending_count() == 0


def test_enforce_blocks_unexpected_without_sending(monkeypatch):
    egress.install(cfg(), process="collect")
    with pytest.raises(PermissionError):
        egress._audit_hook("socket.connect", (None, ("203.0.113.5", 443)))
    assert egress.pending_count() == 1


def test_observe_mode_records_without_blocking():
    egress.install(cfg(egress_enforce=False), process="collect")
    egress._audit_hook("socket.connect", (None, ("203.0.113.5", 443)))
    assert egress.pending_count() == 1


def test_real_loopback_connect_is_recorded_as_loopback(tmp_path):
    egress.install(cfg(), process="dashboard")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        c = socket.create_connection(srv.getsockname(), timeout=2)
        c.close()
    finally:
        srv.close()
    conn = connect(tmp_path / "s.db")
    assert egress.flush(conn, NOW) >= 1
    got = rows(conn)
    assert got and all(r["category"] == "loopback" and r["blocked"] == 0 for r in got)
    conn.close()


def test_real_connect_to_unexpected_address_is_blocked(tmp_path):
    egress.install(cfg(), process="collect")
    with pytest.raises(PermissionError):
        socket.create_connection(("203.0.113.5", 9), timeout=1)  # TEST-NET-3: refused before any packet
    conn = connect(tmp_path / "s.db")
    egress.flush(conn, NOW)
    got = rows(conn)
    assert any(r["category"] == "unexpected" and r["blocked"] == 1 for r in got)
    conn.close()


def test_flush_aggregates_by_hour_and_upserts(tmp_path):
    egress.install(cfg(egress_enforce=False), process="collect")
    for _ in range(3):
        egress._audit_hook("socket.connect", (None, ("203.0.113.5", 443)))
    conn = connect(tmp_path / "s.db")
    egress.flush(conn, NOW)
    egress._audit_hook("socket.connect", (None, ("203.0.113.5", 443)))
    egress.flush(conn, NOW)
    got = rows(conn)
    assert len(got) == 1 and got[0]["attempts"] == 4
    assert egress.pending_count() == 0
    conn.close()


def test_prune_removes_old_rows(tmp_path):
    conn = connect(tmp_path / "s.db")
    conn.execute("INSERT INTO egress_event(hour, process, category, host, port, attempts, blocked) VALUES "
                 "('2026-01-01T00','collect','loopback','127.0.0.1',8080,1,0),"
                 "('2026-12-10T00','collect','loopback','127.0.0.1',8080,1,0)")
    conn.commit()
    assert egress.prune(conn, NOW, days=90) == 1
    assert len(rows(conn)) == 1
    conn.close()


def test_expect_host_counts_as_scout():
    egress.install(cfg(), process="bot")
    assert egress.classify("www.example.edu", 443) == egress.UNEXPECTED
    egress.expect_host("www.example.edu", minutes=1, ips=("198.51.100.7",))
    assert egress.classify("www.example.edu", 443) == egress.SCOUT
    egress._audit_hook("socket.connect", (None, ("198.51.100.7", 443)))  # pinned address: not blocked


def test_offline_scope_blocks_this_thread_and_counts_without_touching_the_ledger():
    assert not egress.is_installed()
    with egress.offline_scope() as ledger:
        with pytest.raises(PermissionError):
            egress._audit_hook("socket.connect", (None, ("203.0.113.5", 443)))
        egress._audit_hook("socket.connect", (None, ("127.0.0.1", 8080)))
        with pytest.raises(PermissionError):
            egress._audit_hook("socket.getaddrinfo", ("example.org", 443, 0, 0, 0))
    assert ledger.attempts == 2 and ledger.blocked == 2 and ledger.loopback == 1
    assert egress.pending_count() == 0
    egress._audit_hook("socket.connect", (None, ("203.0.113.5", 443)))  # scope closed, hook inert again


def test_reset_for_tests_restores_state():
    egress.install(cfg(), process="bot")
    egress.reset_for_tests()
    assert not egress.is_installed() and egress.pending_count() == 0
    egress._audit_hook("socket.connect", (None, ("203.0.113.5", 443)))


def test_egress_event_is_listed_as_campus_table():
    from secretary import mydata

    assert "egress_event" in mydata._CAMPUS_TABLES
