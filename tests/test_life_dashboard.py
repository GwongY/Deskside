"""Offline tests for Part 3 (Home and life dashboard API), Part 4 (worker & process), and Part 5 (My data)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from secretary import background_worker, mydata
from secretary.bot import process as bot_process
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
HEADERS = {"X-Secretary-Request": "1"}


def _make_client(tmp_path):
    now = datetime(2026, 12, 10, 9, 0, tzinfo=HKT)
    settings = Settings(db_path=tmp_path / "secretary.db", finance_db_path=tmp_path / "finance.db")
    app = create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: now)
    return TestClient(app), settings, now


def test_life_api_crud_and_mydata_export_delete_restore(tmp_path) -> None:
    client, settings, now = _make_client(tmp_path)

    # Empty state
    r = client.get("/api/life")
    assert r.status_code == 200
    assert r.json()["total"] == 0

    # Add bill myself
    r = client.post("/api/life", json={"title": "Electricity", "kind": "bill", "due_date": "2026-12-13"}, headers=HEADERS)
    assert r.status_code == 200
    bill_id = r.json()["id"]
    assert r.json()["title"] == "Electricity"  # the owner's own words

    # Read back grouped + nearest 3
    r = client.get("/api/life")
    data = r.json()
    assert data["total"] == 1
    assert len(data["groups"]["bills"]) == 1
    assert data["groups"]["bills"][0]["due_words"] == "in 3 days"
    assert len(data["nearest"]) == 1

    # Add to calendar
    r = client.post(f"/api/life/{bill_id}/calendar", json={}, headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["ok"] is True

    # Mark done
    r = client.post(f"/api/life/{bill_id}/done", json={}, headers=HEADERS)
    assert r.status_code == 200
    assert client.get("/api/life").json()["total"] == 0

    # Add another and test snooze + wrong
    r2 = client.post("/api/life", json={"title": "Dentist", "kind": "appointment", "due_date": "2026-12-11"}, headers=HEADERS)
    appt_id = r2.json()["id"]
    assert client.post(f"/api/life/{appt_id}/snooze", json={"hours": 24}, headers=HEADERS).status_code == 200
    assert client.get("/api/life").json()["total"] == 0
    r_wrong = client.post(f"/api/life/{appt_id}/wrong", json={}, headers=HEADERS)
    assert r_wrong.status_code == 200
    assert r_wrong.json()["ok"] is True

    # Windows notification settings & test button
    r_set = client.post("/api/life/settings", json={"win_notify_enabled": True, "win_notify_show_titles": True}, headers=HEADERS)
    assert r_set.status_code == 200
    assert r_set.json()["win_notify_show_titles"] is True
    r_test = client.post("/api/life/notify-test", json={}, headers=HEADERS)
    assert r_test.status_code == 200
    assert "ok" in r_test.json()

    # My data export, delete, and restore include life_kind, proactive_sent, and settings
    import hashlib
    conn = connect(settings.db_path)
    try:
        # Record a win: proactive_sent key to verify it exports & restores too
        conn.execute(
            "INSERT INTO proactive_sent(key, kind, sent_at) VALUES (?, ?, ?)",
            ("win:life:1:2026-12-20:3d", "life", now.isoformat()),
        )
        conn.commit()
        export = mydata.build_export(conn, settings, None, now=now)
        tables = export["campus"]
        assert "item" in tables
        assert any(row.get("life_kind") == "bill" for row in tables["item"])
        assert any(row.get("key") == "win:life:1:2026-12-20:3d" for row in tables["proactive_sent"])
        raw_bytes, _, _ = mydata.make_export_file(export, now=now)
        sha = hashlib.sha256(raw_bytes).hexdigest()
    finally:
        conn.close()

    # Delete / wipe everything, then restore into a fresh DB
    mydata.wipe_everything(settings, now=now)
    fresh_conn = connect(settings.db_path)
    try:
        assert fresh_conn.execute("SELECT COUNT(*) FROM item").fetchone()[0] == 0
        assert fresh_conn.execute("SELECT COUNT(*) FROM proactive_sent").fetchone()[0] == 0
        plan = mydata.plan_restore(fresh_conn, raw_bytes)
        assert plan.sha256 == sha
        mydata.execute_restore(fresh_conn, None, raw_bytes, expected_sha256=sha, now=now)
        restored_items = fresh_conn.execute("SELECT life_kind FROM item").fetchall()
        assert any(r["life_kind"] == "bill" for r in restored_items)
        restored_sent = fresh_conn.execute("SELECT key FROM proactive_sent").fetchall()
        assert any(r["key"] == "win:life:1:2026-12-20:3d" for r in restored_sent)
    finally:
        fresh_conn.close()


def test_the_worker_collects_reads_and_reminds_like_the_bot(tmp_path, monkeypatch) -> None:
    """With the real call shapes: `collect_all(settings, llm, now=..., live=True)`, not a stand-in's."""
    import asyncio
    import inspect

    from secretary import win_notify
    from secretary.bot import discord_bot
    from secretary.pipeline import collect as collect_mod

    settings = Settings(db_path=tmp_path / "secretary.db", discord_bot_token="")
    connect(settings.db_path).close()
    did: list[str] = []

    def fake_collect(*a, **k):
        bound = inspect.signature(collect_mod.collect_all).bind(*a, **k).arguments
        assert bound["settings"] is settings and bound["live"] is True
        did.append("collect")
        return {}

    monkeypatch.setattr(discord_bot, "collect_all", fake_collect)
    monkeypatch.setattr(discord_bot, "read_waiting", lambda s, llm, *, now: did.append("read") or {})
    monkeypatch.setattr(discord_bot.on_demand, "available", lambda s: True)
    monkeypatch.setattr(discord_bot, "server_status", lambda url: {"up": True})
    monkeypatch.setattr(discord_bot.on_demand, "tick", lambda s, hold=False: did.append(f"hold={hold}"))
    monkeypatch.setattr(win_notify, "dispatch_windows_reminders", lambda conn, s, *, now: did.append("remind") or [])
    worker = background_worker.LocalWorker(settings, llm=object())
    monkeypatch.setattr(worker, "_waiting", lambda: 1)
    asyncio.run(worker.tick())
    assert did == ["collect", "hold=False", "read", "remind"]
    did.clear()
    asyncio.run(worker.tick())  # a minute later: not another collect, and nothing new to read
    assert "collect" not in did and "read" not in did and "remind" in did


def test_without_a_discord_token_the_background_part_starts(tmp_path) -> None:
    settings = Settings(db_path=tmp_path / "secretary.db", discord_bot_token="")
    # bot/process.py starts local background-worker when no Discord token is set
    spawned: list[list[str]] = []

    class _FakeProc:
        pid = 12345

    def fake_popen(args, **_kwargs):
        spawned.append(list(args))
        return _FakeProc()

    code, msg = bot_process.start(
        settings,
        popen=fake_popen,
        alive=lambda _pid: False,
        lock_held=lambda _s: False,
    )
    assert code == 0
    assert "background-worker" in spawned[0]
    assert "Windows notifications" in msg
    assert bot_process.discord_running(settings) is False
