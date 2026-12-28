"""Offline tests for Part 2 (pipeline/life.py) and Part 4 (win_notify.py)."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from secretary import settings_edit
from secretary.chat import settings_chat
from secretary.config import Settings
from secretary.domain import ItemRow
from secretary.pipeline import life as life_mod
from secretary.pipeline import proactive
from secretary.prefs import load_proactive_prefs, update_proactive_prefs
from secretary.store import repo
from secretary.store.db import connect
from secretary.win_notify import WindowsReminderNotifier, dispatch_windows_reminders

HKT = ZoneInfo("Asia/Hong_Kong")


def _item(
    item_id: int,
    kind: str,
    title: str,
    due_date: str,
    *,
    due_at: datetime | None = None,
    time_known: bool = False,
    status: str = "active",
    suspicious: bool = False,
    snoozed_until: datetime | None = None,
) -> life_mod.LifeItem:
    return life_mod.LifeItem(
        item_id=item_id,
        life_kind=kind,  # type: ignore[arg-type]
        title=title,
        due_date=due_date,
        due_at=due_at,
        time_known=time_known,
        status=status,
        suspicious=suspicious,
        snoozed_until=snoozed_until,
        source_label="billing@example.com",
    )


class _FakeNotifier(WindowsReminderNotifier):
    def __init__(self, *, ok: bool = True) -> None:
        self.ok = ok
        self.sent: list[tuple[str, str, str]] = []

    def send(self, *, tag: str, title: str, body: str) -> tuple[bool, str | None]:
        self.sent.append((tag, title, body))
        return (True, None) if self.ok else (False, "blocked")


def test_bill_stages_send_and_nearest_does_not() -> None:
    it = _item(1, "bill", "Pay CLP bill", "2026-12-10")
    # 3d before morning (2026-12-07 09:00)
    assert life_mod.due_stages([it], now=datetime(2026, 12, 7, 8, 59, tzinfo=HKT), tz=HKT) == []
    got = life_mod.due_stages([it], now=datetime(2026, 12, 7, 9, 0, tzinfo=HKT), tz=HKT)
    assert [(i.item_id, s.stage) for i, s in got] == [(1, "3d")]

    # Morning of the day (2026-12-10 09:00)
    sent = {life_mod.stage_key(1, "2026-12-10", "3d")}
    assert life_mod.due_stages([it], now=datetime(2026, 12, 10, 8, 59, tzinfo=HKT), tz=HKT, sent_keys=sent) == []
    got = life_mod.due_stages([it], now=datetime(2026, 12, 10, 9, 0, tzinfo=HKT), tz=HKT, sent_keys=sent)
    assert [(i.item_id, s.stage) for i, s in got] == [(1, "morning")]


def test_renewal_stages_30_7_1() -> None:
    it = _item(2, "renewal", "Renew passport", "2027-02-15")
    assert life_mod.due_stages([it], now=datetime(2027, 1, 16, 8, 59, tzinfo=HKT), tz=HKT) == []
    assert [s.stage for _, s in life_mod.due_stages([it], now=datetime(2027, 1, 16, 9, 0, tzinfo=HKT), tz=HKT)] == ["30d"]
    sent = {life_mod.stage_key(2, "2027-02-15", "30d")}
    assert life_mod.due_stages([it], now=datetime(2027, 2, 8, 8, 59, tzinfo=HKT), tz=HKT, sent_keys=sent) == []
    assert [s.stage for _, s in life_mod.due_stages([it], now=datetime(2027, 2, 8, 9, 0, tzinfo=HKT), tz=HKT, sent_keys=sent)] == ["7d"]
    sent.add(life_mod.stage_key(2, "2027-02-15", "7d"))
    assert life_mod.due_stages([it], now=datetime(2027, 2, 14, 8, 59, tzinfo=HKT), tz=HKT, sent_keys=sent) == []
    assert [s.stage for _, s in life_mod.due_stages([it], now=datetime(2027, 2, 14, 9, 0, tzinfo=HKT), tz=HKT, sent_keys=sent)] == ["1d"]


def test_appointment_day_before_and_2h_only_when_time_known() -> None:
    dt = datetime(2026, 12, 10, 15, 0, tzinfo=HKT)
    with_time = _item(3, "appointment", "Dentist visit", "2026-12-10", due_at=dt, time_known=True)
    no_time = _item(4, "appointment", "Clinic checkup", "2026-12-10", due_at=dt, time_known=False)

    assert [s.stage for _, s in life_mod.due_stages([with_time], now=datetime(2026, 12, 9, 9, 0, tzinfo=HKT), tz=HKT)] == ["1d"]
    sent = {life_mod.stage_key(3, "2026-12-10", "1d")}
    assert life_mod.due_stages([with_time], now=datetime(2026, 12, 10, 12, 59, tzinfo=HKT), tz=HKT, sent_keys=sent) == []
    assert [s.stage for _, s in life_mod.due_stages([with_time], now=datetime(2026, 12, 10, 13, 0, tzinfo=HKT), tz=HKT, sent_keys=sent)] == ["2h"]
    # Past event start -> never send
    assert life_mod.due_stages([with_time], now=datetime(2026, 12, 10, 15, 0, tzinfo=HKT), tz=HKT, sent_keys=sent) == []

    # Without known time: only 1d stage exists
    sent_no_time = {life_mod.stage_key(4, "2026-12-10", "1d")}
    assert life_mod.due_stages([no_time], now=datetime(2026, 12, 10, 13, 0, tzinfo=HKT), tz=HKT, sent_keys=sent_no_time) == []


def test_pickup_day_before_last_day() -> None:
    it = _item(5, "pickup", "Collect parcel at locker", "2026-12-12")
    assert life_mod.due_stages([it], now=datetime(2026, 12, 11, 8, 59, tzinfo=HKT), tz=HKT) == []
    assert [s.stage for _, s in life_mod.due_stages([it], now=datetime(2026, 12, 11, 9, 0, tzinfo=HKT), tz=HKT)] == ["1d"]


def test_quiet_hours_shift_and_midnight_crossing() -> None:
    # Appointment at 00:30: 2h before is 22:30 (in quiet hours 22:00-08:00), pushed to 08:00 which is AFTER event -> dropped
    early_appt = _item(6, "appointment", "Late call", "2026-12-10",
                       due_at=datetime(2026, 12, 10, 0, 30, tzinfo=HKT), time_known=True)
    stages = life_mod.stages_for_item(early_appt, tz=HKT, quiet_start=time(22, 0), quiet_end=time(8, 0))
    assert [s.stage for s in stages] == ["1d"]

    # Appointment at 10:30: 2h before is 08:30 (outside quiet hours) -> kept
    morning_appt = _item(7, "appointment", "Eye test", "2026-12-10",
                         due_at=datetime(2026, 12, 10, 10, 30, tzinfo=HKT), time_known=True)
    stages2 = life_mod.stages_for_item(morning_appt, tz=HKT, quiet_start=time(22, 0), quiet_end=time(8, 0))
    assert [s.stage for s in stages2] == ["1d", "2h"]

    # Quiet hours shift for morning reminder if morning_time is inside quiet hours (e.g. 07:00 -> 08:00)
    bill = _item(8, "bill", "Pay water bill", "2026-12-10")
    stages3 = life_mod.stages_for_item(bill, tz=HKT, morning_time=time(7, 0), quiet_start=time(22, 0), quiet_end=time(8, 0))
    assert stages3[0].fire_at.time() == time(8, 0)


def test_pc_off_three_days_sends_only_latest_stage() -> None:
    it = _item(9, "bill", "Pay internet bill", "2026-12-10")
    # PC wakes up on the morning of due date (missed 3d on Dec 7)
    got = life_mod.due_stages([it], now=datetime(2026, 12, 10, 10, 0, tzinfo=HKT), tz=HKT)
    assert [(i.item_id, s.stage) for i, s in got] == [(9, "morning")]


def test_date_moved_restarts_stages() -> None:
    old = _item(10, "bill", "Pay phone bill", "2026-12-10")
    sent = {life_mod.stage_key(10, "2026-12-10", "3d"), life_mod.stage_key(10, "2026-12-10", "morning")}
    assert life_mod.due_stages([old], now=datetime(2026, 12, 10, 10, 0, tzinfo=HKT), tz=HKT, sent_keys=sent) == []

    moved = _item(10, "bill", "Pay phone bill", "2026-12-17")
    got = life_mod.due_stages([moved], now=datetime(2026, 12, 14, 9, 0, tzinfo=HKT), tz=HKT, sent_keys=sent)
    assert [(i.item_id, s.stage) for i, s in got] == [(10, "3d")]


def test_silent_states_done_snoozed_suspicious_dismissed() -> None:
    now = datetime(2026, 12, 10, 9, 30, tzinfo=HKT)
    items = [
        _item(1, "bill", "Done bill", "2026-12-10", status="done"),
        _item(2, "bill", "Dismissed bill", "2026-12-10", status="dismissed"),
        _item(3, "bill", "Suspicious bill", "2026-12-10", suspicious=True),
        _item(4, "bill", "Snoozed bill", "2026-12-10", snoozed_until=now + timedelta(hours=2)),
        _item(5, "bill", "Active bill", "2026-12-10"),
    ]
    got = life_mod.due_stages(items, now=now, tz=HKT)
    assert [i.item_id for i, _ in got] == [5]


def test_one_morning_message_and_no_sensitive_data() -> None:
    now = datetime(2026, 12, 10, 9, 0, tzinfo=HKT)
    b = _item(1, "bill", "Pay CLP bill HK$450.50 acct 1234567890 https://evil.example/pay", "2026-12-10")
    r = _item(2, "renewal", "Renew insurance policy", "2026-12-11")
    pairs = life_mod.due_stages([b, r], now=now, tz=HKT)
    msgs = life_mod.build_life_reminders(pairs, now=now, tz=HKT)
    assert len(msgs) == 1
    m = msgs[0]
    assert len(m.member_keys) == 2
    for surface in (m.text, m.plain_text, m.win_title, m.win_body, m.win_full_title, m.win_full_body):
        assert "450.50" not in surface
        assert "1234567890" not in surface
        assert "http" not in surface
        assert "evil.example" not in surface
    assert life_mod.BILL_FOOTER in m.plain_text
    assert life_mod.BILL_FOOTER in m.text
    # Locked-screen safe default hides titles
    assert "CLP" not in m.win_body
    assert "insurance" not in m.win_body


def test_windows_and_discord_separate_keys_and_outside_daily_limit(tmp_path) -> None:
    settings = Settings(db_path=tmp_path / "secretary.db")
    conn = connect(settings.db_path)
    try:
        now = datetime(2026, 12, 10, 9, 0, tzinfo=HKT)
        src_id = repo.upsert_source(conn, kind="outlook", name="outlook:billing@example.com")
        raw_id, _ = repo.insert_raw_item(
            conn, source_id=src_id, external_id="m1", title="Bill", body_text="",
            url=None, fetched_at=now, label="simulated", received_at=now,
        )
        repo.insert_item(
            conn, raw_id,
            ItemRow(
                type="deadline", title="Pay water bill", evidence_quote="due 10 Dec",
                due_at=now, time_known=False, due_date="2026-12-10", life_kind="bill",
            ),
            now=now,
        )
        # Exhaust daily limit with other proactive messages
        update_proactive_prefs(conn, daily_limit=0)
        fake = _FakeNotifier()
        sent_win = dispatch_windows_reminders(conn, settings, now=now, notifier=fake)
        assert len(sent_win) == 1
        assert sent_win[0].startswith("win:life:")
        assert len(fake.sent) == 1
        # Restart / re-run -> Windows does not repeat
        assert dispatch_windows_reminders(conn, settings, now=now, notifier=fake) == []
        # Discord/Home channel still gets its own copy once
        rems = life_mod.collect_life_reminders(conn, settings, now=now, channel_prefix="")
        assert len(rems) == 1
        # Neither counts in daily limit
        assert proactive.count_sent_today(conn, now=now, tz=HKT) == 0
    finally:
        conn.close()


def test_settings_chat_and_edit_include_life_and_cantonese() -> None:
    assert settings_edit.find_spec("stop bill reminders") is not None
    assert settings_edit.find_spec("唔使提我交費") is not None
    assert "proactive_life" in settings_chat.WORDS
    assert "win_notify_enabled" in settings_chat.WORDS
    assert "win_notify_show_titles" in settings_chat.WORDS


def test_late_and_old_things_in_the_box() -> None:
    now = datetime(2026, 12, 10, 18, 0, tzinfo=HKT)

    def shown(kind: str, day: str) -> bool:
        return life_mod.still_shown(_item(1, kind, "x", day), now=now, tz=HKT)

    assert shown("appointment", "2026-12-10") and not shown("appointment", "2026-12-09")
    assert shown("bill", "2026-12-01") and not shown("bill", "2026-11-20")


def test_an_appointment_reminder_gives_the_clock_time_not_a_guess() -> None:
    """At 08:00, when quiet hours end, an 08:30 appointment is not "in 2 hours"."""
    at = datetime(2026, 12, 10, 8, 30, tzinfo=HKT)
    it = _item(1, "appointment", "Dentist", "2026-12-10", due_at=at, time_known=True)
    now = datetime(2026, 12, 10, 8, 0, tzinfo=HKT)
    rem = life_mod.build_life_reminders(life_mod.due_stages([it], now=now, tz=HKT), now=now, tz=HKT)[0]
    for text in (rem.text, rem.plain_text, rem.win_body, rem.win_full_body):
        assert "2 hours" not in text and "08:30" in text


def _bill_due_today(settings) -> datetime:
    now = datetime(2026, 12, 10, 9, 0, tzinfo=HKT)
    conn = connect(settings.db_path)
    try:
        src = repo.upsert_source(conn, kind="outlook", name="outlook:b@example.com")
        raw, _ = repo.insert_raw_item(conn, source_id=src, external_id="m", title="Bill", body_text="", url=None,
                                      fetched_at=now, label="simulated", received_at=now)
        repo.insert_item(conn, raw, ItemRow(type="deadline", title="Pay CLP bill", evidence_quote="q",
                                            due_at=now + timedelta(hours=9), time_known=False, life_kind="bill"), now=now)
    finally:
        conn.close()
    return now


def test_the_discord_bot_sends_it_once_and_not_a_second_urgent_alert(tmp_path, monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace

    from secretary.bot import commands
    from secretary.bot.discord_bot import SecretaryBot

    settings = Settings(db_path=tmp_path / "secretary.db")
    now = _bill_due_today(settings)
    sent: list[str] = []

    async def dm(text, view=None, **_kw):
        sent.append(text)

    async def full() -> bool:
        return False

    async def counts() -> bool:
        return True

    bot = SimpleNamespace(settings=settings, _owner_chatting=lambda: False, _is_minimal=full, _dm_owner=dm)
    asyncio.run(SecretaryBot._send_life_reminders(bot, now))
    asyncio.run(SecretaryBot._send_life_reminders(bot, now))
    assert len(sent) == 1 and "CLP" in sent[0]
    conn = connect(settings.db_path)
    try:
        assert commands.urgent_alert_text(conn, now=now, tz=HKT) == []
        update_proactive_prefs(conn, life_enabled=False)
        assert commands.urgent_alert_text(conn, now=now, tz=HKT)  # reminders off: the ordinary alert still comes
        update_proactive_prefs(conn, life_enabled=True)
        conn.execute("DELETE FROM proactive_sent")
        conn.commit()
    finally:
        conn.close()
    sent.clear()
    bot._is_minimal = counts
    asyncio.run(SecretaryBot._send_life_reminders(bot, now))
    assert len(sent) == 1 and "CLP" not in sent[0]


def test_blocked_by_windows_is_said() -> None:
    from types import SimpleNamespace

    from secretary import win_notify

    toaster = win_notify.WindowsToaster()
    for name, ok in (("Enabled", True), ("DisabledForUser", False)):
        toaster._toaster = SimpleNamespace(show_toast=lambda t: None, notification_setting=SimpleNamespace(name=name))
        got = toaster.show_toast(tag="t", lines=["a", "b"])
        if got == (False, None):  # not Windows
            return
        assert got[0] is ok and (ok or "Campus Secretary" in got[1])


def test_a_dentist_visit_gets_no_study_hours(tmp_path) -> None:
    from secretary.pipeline import proactive, study_flow

    settings = Settings(db_path=tmp_path / "secretary.db")
    now = _bill_due_today(settings)
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE item SET life_kind = 'appointment', time_known = 1")
        conn.commit()
        assert proactive._load_deadline_tasks(conn, settings, now=now) == []
        assert study_flow.load_inputs(conn, settings, start=now, end=now + timedelta(days=7)).tasks == []
        conn.execute("UPDATE item SET effort_hours = 2")  # the owner asked for time for it
        conn.commit()
        assert len(study_flow.load_inputs(conn, settings, start=now, end=now + timedelta(days=7)).tasks) == 1
    finally:
        conn.close()
