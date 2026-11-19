from datetime import datetime, timedelta

from helpers import NOW, TZ
from secretary.bot import commands
from secretary.config import Settings
from secretary.store import repo


def make_settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


def audit_events(conn) -> list[str]:
    return [r["event"] for r in conn.execute("SELECT event FROM audit ORDER BY id")]


def test_owner_id_zero_means_nobody_is_owner():
    assert commands.is_owner(123, make_settings()) is False
    assert commands.is_owner(0, make_settings()) is False


def test_is_owner_matches_only_configured_id():
    s = make_settings(discord_owner_id=42)
    assert commands.is_owner(42, s) is True
    assert commands.is_owner(43, s) is False


def test_today_and_week_use_builders(conn, add_item):
    add_item(title="Tonight", due=NOW + timedelta(hours=3))
    add_item(title="Later", due=NOW + timedelta(days=3))
    s = make_settings()
    assert "Tonight" in commands.cmd_today(conn, s, now=NOW)
    assert "Later" not in commands.cmd_today(conn, s, now=NOW)
    assert "Later" in commands.cmd_week(conn, s, now=NOW)


def test_digest_reflects_pause_state(conn):
    s = make_settings()
    assert "Paused" not in commands.cmd_digest(conn, s, now=NOW)
    repo.set_paused(conn, True)
    assert "Paused" in commands.cmd_digest(conn, s, now=NOW)


def test_done_marks_item_and_audits(conn, add_item):
    item_id = add_item(title="Lab")
    assert commands.cmd_done(conn, item_id, now=NOW) == f"Marked #{item_id} as done."
    assert "Lab" not in commands.cmd_week(conn, make_settings(), now=NOW)
    row = conn.execute("SELECT actor, event, detail FROM audit").fetchone()
    assert (row["actor"], row["event"]) == ("owner", "done")
    assert f'"item_id": {item_id}' in row["detail"]


def test_done_on_missing_or_finished_item(conn, add_item):
    item_id = add_item()
    assert commands.cmd_done(conn, 999, now=NOW) == "No active item #999."
    commands.cmd_done(conn, item_id, now=NOW)
    assert commands.cmd_done(conn, item_id, now=NOW) == f"No active item #{item_id}."


def test_pause_and_resume_set_flag_and_audit(conn):
    assert "Paused" in commands.cmd_pause(conn, now=NOW)
    assert repo.is_paused(conn)
    assert "Resumed" in commands.cmd_resume(conn, now=NOW)
    assert not repo.is_paused(conn)
    assert audit_events(conn) == ["pause", "resume"]


def test_status_uses_settings(conn):
    s = make_settings(llm_model="qwen", data_label="simulated")
    text = commands.cmd_status(conn, s)
    assert "Model: qwen (local)" in text and "Data: simulated" in text


def test_urgent_alert_text_returns_message_and_ids(conn, add_item):
    soon = add_item(title="Quiz", due=NOW + timedelta(hours=20))
    add_item(title="Far", due=NOW + timedelta(days=5))
    [(text, ids)] = commands.urgent_alert_text(conn, now=NOW, tz=TZ)
    assert ids == [soon]
    assert "Quiz" in text and "Far" not in text


def test_urgent_alert_text_does_not_mark_alerted(conn, add_item):
    add_item(title="Quiz", due=NOW + timedelta(hours=20))
    commands.urgent_alert_text(conn, now=NOW, tz=TZ)
    [(_, ids)] = commands.urgent_alert_text(conn, now=NOW, tz=TZ)
    assert len(ids) == 1  # caller marks alerted only after a successful send


def test_urgent_alert_text_empty_when_nothing_urgent_or_already_alerted(conn, add_item):
    assert commands.urgent_alert_text(conn, now=NOW, tz=TZ) == []
    item_id = add_item(title="Quiz", due=NOW + timedelta(hours=20))
    repo.mark_alerted(conn, [item_id], now=NOW)
    assert commands.urgent_alert_text(conn, now=NOW, tz=TZ) == []


def test_scheduled_digest_skips_weekends_when_weekdays_only():
    s = make_settings(digest_weekdays_only=True)
    fri = datetime(2026, 11, 20, 7, 30, tzinfo=TZ)
    sat = datetime(2026, 11, 21, 7, 30, tzinfo=TZ)
    sun = datetime(2026, 11, 22, 7, 30, tzinfo=TZ)
    assert commands.digest_due(s, now=fri) is True
    assert commands.digest_due(s, now=sat) is False
    assert commands.digest_due(s, now=sun) is False
    assert commands.digest_due(make_settings(digest_weekdays_only=False), now=sat) is True


def test_weekday_is_judged_in_local_time():
    # Fri 20 Nov 23:30 UTC is already Sat 21 Nov 07:30 in Hong Kong
    from datetime import timezone
    utc_fri_night = datetime(2026, 11, 20, 23, 30, tzinfo=timezone.utc)
    assert commands.digest_due(make_settings(), now=utc_fri_night) is False
