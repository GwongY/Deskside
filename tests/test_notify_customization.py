"""Offline tests for customizable notification preferences, mail/urgent Windows toasts, and live frequency reload."""
from __future__ import annotations

import asyncio
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from secretary import settings_edit
from secretary.bot import discord_bot
from secretary.chat import settings_chat
from secretary.config import Settings
from secretary.domain import ItemRow
from secretary.prefs import load_proactive_prefs, update_interests, update_proactive_prefs
from secretary.store import repo
from secretary.store.db import connect
from secretary.win_notify import WindowsReminderNotifier, dispatch_windows_reminders

HKT = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 31, 11, 0, tzinfo=HKT)


class _FakeNotifier(WindowsReminderNotifier):
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def send(self, *, tag: str, title: str, body: str) -> tuple[bool, str | None]:
        self.sent.append((tag, title, body))
        return True, None


def _add_item(
    conn,
    *,
    title: str,
    course: str | None = None,
    item_type: str = "deadline",
    due_at: datetime | None = None,
    suspicious: bool = False,
    created_at: datetime = NOW,
    previous_due_at: datetime | None = None,
    ext_id: str = "m1",
) -> int:
    src_id = repo.upsert_source(conn, kind="outlook", name="AR <ittasys@polyu.edu.hk>")
    raw_id, _ = repo.insert_raw_item(
        conn,
        source_id=src_id,
        external_id=ext_id,
        title=title,
        body_text=title,
        url="",
        fetched_at=created_at,
        label="real",
    )
    row = ItemRow(
        type=item_type,  # type: ignore[arg-type]
        title=title,
        course=course,
        due_at=due_at,
        time_known=due_at is not None,
        weight=None,
        confidence=0.95,
        evidence_quote=title,
        suspicious=suspicious,
    )
    item_id = repo.insert_item(conn, raw_id, row, now=created_at)
    if previous_due_at is not None:
        conn.execute(
            "UPDATE item SET previous_due_at = ?, moved_alerted_at = NULL WHERE id = ?",
            (repo.utc_iso(previous_due_at), item_id),
        )
        conn.commit()
    return item_id


def test_new_important_email_toast_safe_and_full_and_dedupe(tmp_path) -> None:
    s = Settings(db_path=tmp_path / "secretary.db")
    conn = connect(s.db_path)
    try:
        item_id = _add_item(
            conn,
            title="CBS2501 Subject Registration Confirmed",
            course="CBS2501",
            item_type="deadline",
            due_at=None,
            created_at=NOW - timedelta(minutes=10),
        )
        fake = _FakeNotifier()
        recorded = dispatch_windows_reminders(conn, s, now=NOW, notifier=fake)
        assert recorded == [f"win:mail:{item_id}"]
        assert len(fake.sent) == 1
        tag, title, body = fake.sent[0]
        assert tag == f"mail:{item_id}"
        assert title == "New important email"
        assert "CBS2501: new important update" in body
        assert "Confirmed" not in body  # locked-screen safe by default

        # Second call deduplicates
        assert dispatch_windows_reminders(conn, s, now=NOW, notifier=fake) == []
        assert len(fake.sent) == 1

        # Full title mode on a new item
        update_proactive_prefs(conn, win_notify_show_titles=True)
        item_id2 = _add_item(
            conn,
            title="Waitlist top-up successful",
            course="CBS2502",
            created_at=NOW - timedelta(minutes=5),
            ext_id="m2",
        )
        recorded2 = dispatch_windows_reminders(conn, s, now=NOW, notifier=fake)
        assert recorded2 == [f"win:mail:{item_id2}"]
        _, t2, b2 = fake.sent[-1]
        assert t2 == "New update (CBS2502)"
        assert "Waitlist top-up successful" in b2
    finally:
        conn.close()


def test_new_important_email_batch_and_filters(tmp_path) -> None:
    s = Settings(db_path=tmp_path / "secretary.db")
    conn = connect(s.db_path)
    try:
        update_interests(conn, skip="spamclub")
        id1 = _add_item(conn, title="Exam seat assigned", course="COMP1011", ext_id="b1")
        id2 = _add_item(conn, title="Lab room changed", course="COMP1011", ext_id="b2")
        _add_item(conn, title="Suspicious link", suspicious=True, ext_id="b3")
        _add_item(conn, title="Spamclub pizza night", ext_id="b4")
        id_hidden = _add_item(conn, title="Not for me notice", ext_id="b5")
        conn.execute(
            "INSERT INTO item_extra(item_id, for_you) VALUES (?, 'no')",
            (id_hidden,),
        )
        conn.commit()

        fake = _FakeNotifier()
        recorded = dispatch_windows_reminders(conn, s, now=NOW, notifier=fake)
        assert set(recorded) == {f"win:mail:{id1}", f"win:mail:{id2}"}
        assert len(fake.sent) == 1
        assert fake.sent[0][1] == "2 new important updates"

        # mail_enabled=False silences mail toasts
        update_proactive_prefs(conn, mail_enabled=False)
        _add_item(conn, title="Another update", ext_id="b6")
        assert dispatch_windows_reminders(conn, s, now=NOW, notifier=fake) == []

        # quiet hours silence mail toasts
        update_proactive_prefs(conn, mail_enabled=True)
        quiet_now = datetime(2026, 12, 31, 23, 0, tzinfo=HKT)
        _add_item(conn, title="Late night update", created_at=quiet_now - timedelta(minutes=5), ext_id="b7")
        assert dispatch_windows_reminders(conn, s, now=quiet_now, notifier=fake) == []
    finally:
        conn.close()


def test_urgent_and_moved_deadlines_windows_toasts(tmp_path) -> None:
    s = Settings(db_path=tmp_path / "secretary.db")
    conn = connect(s.db_path)
    try:
        u_id = _add_item(
            conn,
            title="Submit lab report",
            course="COMP2011",
            due_at=NOW + timedelta(hours=12),
            ext_id="u1",
        )
        m_id = _add_item(
            conn,
            title="Final essay",
            course="APSS112",
            due_at=NOW + timedelta(days=5),
            previous_due_at=NOW + timedelta(days=3),
            ext_id="m1",
        )
        # With urgent_enabled=False, urgent & moved do not fire as urgent toasts
        update_proactive_prefs(conn, urgent_enabled=False, mail_enabled=False)
        fake = _FakeNotifier()
        assert dispatch_windows_reminders(conn, s, now=NOW, notifier=fake) == []

        # Enable urgent_enabled with titles on
        update_proactive_prefs(conn, urgent_enabled=True, win_notify_show_titles=True)
        recorded = dispatch_windows_reminders(conn, s, now=NOW, notifier=fake)
        assert recorded == [f"win:urgent:{u_id}", f"win:moved:{m_id}"]
        assert fake.sent[0][1] == "Deadline coming up"
        assert "COMP2011: Submit lab report" in fake.sent[0][2]
        assert fake.sent[1][1] == "Deadline moved"
        assert "APSS112: Final essay" in fake.sent[1][2]
    finally:
        conn.close()


def test_chat_settings_everyday_and_time_coercion(tmp_path) -> None:
    s = Settings(_env_file=None, db_path=tmp_path / "secretary.db")
    conn = connect(s.db_path)
    try:
        settings_edit.apply_overrides(s, conn)
        changes = [
            ("collect_interval_min", "5"),
            ("proactive_mail", "off"),
            ("proactive_urgent", "off"),
            ("proactive_daily_limit", "10"),
            ("ai_evening_read", "20:30"),
            ("ai_read_on_collect", "on"),
        ]
        for key, val in changes:
            planned = settings_edit.plan_change(conn, s, key, val)
            assert settings_chat.is_everyday(planned), f"{key} should be everyday"
            res = settings_chat.change(conn, s, key, val, zh=True, now=NOW)
            assert res.offer is None, f"{key} should not require an approval card"

        assert s.collect_interval_min == 5
        assert s.ai_evening_read == time(20, 30)
        assert s.ai_read_on_collect is True
        p = load_proactive_prefs(conn)
        assert p.mail_enabled is False
        assert p.urgent_enabled is False
        assert p.daily_limit == 10

        # Ensure current_value returns formatted clock string for time override
        spec = settings_edit.find_spec("ai_evening_read")
        assert spec is not None
        assert settings_edit.current_value(conn, s, spec) == "20:30"
    finally:
        conn.close()


def test_bot_live_reloads_collect_interval(tmp_path) -> None:
    s = Settings(db_path=tmp_path / "secretary.db", collect_interval_min=60)
    conn = connect(s.db_path)
    try:
        planned = settings_edit.plan_change(conn, s, "collect_interval_min", "15")
        settings_edit.apply_change(conn, s, planned.arguments(), now=NOW)
    finally:
        conn.close()

    # Reset in-memory setting to simulate another process having edited SQLite
    s2 = Settings(db_path=tmp_path / "secretary.db", collect_interval_min=60)
    bot = discord_bot.SecretaryBot(s2, llm=object())
    assert bot.collect_loop.minutes == 60
    asyncio.run(bot._refresh_live_settings())
    assert s2.collect_interval_min == 15
    assert bot.collect_loop.minutes == 15
