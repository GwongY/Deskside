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
    from secretary.prefs import default_routine
    r = default_routine(make_settings(digest_weekdays_only=True))
    fri = datetime(2026, 11, 20, 7, 30, tzinfo=TZ)
    sat = datetime(2026, 11, 21, 7, 30, tzinfo=TZ)
    sun = datetime(2026, 11, 22, 7, 30, tzinfo=TZ)
    assert commands.digest_due(r, now=fri, tz=TZ, last_sent=None) is True
    assert commands.digest_due(r, now=sat, tz=TZ, last_sent=None) is False
    assert commands.digest_due(r, now=sun, tz=TZ, last_sent=None) is False
    r_all = default_routine(make_settings(digest_weekdays_only=False))
    assert commands.digest_due(r_all, now=sat, tz=TZ, last_sent=None) is True


def test_weekday_is_judged_in_local_time():
    # Fri 20 Nov 23:30 UTC is already Sat 21 Nov 07:30 in Hong Kong
    from datetime import timezone
    from secretary.prefs import default_routine
    utc_fri_night = datetime(2026, 11, 20, 23, 30, tzinfo=timezone.utc)
    assert commands.digest_due(default_routine(make_settings()), now=utc_fri_night, tz=TZ,
                               last_sent=None) is False


def test_digest_due_window_and_once_per_day():
    from secretary.prefs import default_routine
    r = default_routine(make_settings())
    at = lambda h, m: datetime(2026, 11, 20, h, m, tzinfo=TZ)  # a Friday
    assert commands.digest_due(r, now=at(7, 29), tz=TZ, last_sent=None) is False
    assert commands.digest_due(r, now=at(7, 45), tz=TZ, last_sent=None) is True  # started a bit late
    assert commands.digest_due(r, now=at(8, 0), tz=TZ, last_sent=None) is False   # too late today
    assert commands.digest_due(r, now=at(7, 31), tz=TZ, last_sent="2026-11-20") is False


def test_scheduled_digest_follows_custom_routine_and_sends_once(conn):
    s = make_settings()
    assert "Saved" in commands.cmd_routine(conn, s, now=NOW, time="21:15", days="daily", window=3,
                                           opps_days="none")
    sat_evening = datetime(2026, 11, 21, 21, 16, tzinfo=TZ)
    assert commands.scheduled_digest(conn, s, now=datetime(2026, 11, 21, 7, 30, tzinfo=TZ)) is None
    text = commands.scheduled_digest(conn, s, now=sat_evening)
    assert text and "Next 3 days" in text
    assert commands.scheduled_digest(conn, s, now=sat_evening) is None  # already sent today


def test_routine_rejects_bad_values_and_changes_nothing(conn):
    s = make_settings()
    before = commands.cmd_routine(conn, s, now=NOW)
    assert "07:30" in before and "Mon–Fri" in before and "14 days" in before
    assert commands.cmd_routine(conn, s, now=NOW, time="25:00").startswith("Not changed")
    assert commands.cmd_routine(conn, s, now=NOW, days="someday").startswith("Not changed")
    assert commands.cmd_routine(conn, s, now=NOW, window=0).startswith("Not changed")
    assert commands.cmd_routine(conn, s, now=NOW) == before
    assert "routine" not in audit_events(conn)


def test_interests_hide_skipped_topics_but_never_course_items(conn, add_item):
    add_item(title="Alumni sports day", due=NOW + timedelta(days=2), type_="event")
    add_item(title="Sports science quiz", due=NOW + timedelta(days=2), course="RS1010")
    assert "Alumni sports day" in commands.cmd_week(conn, make_settings(), now=NOW)
    reply = commands.cmd_interests(conn, now=NOW, skip="sports")
    assert "sports" in reply
    week = commands.cmd_week(conn, make_settings(), now=NOW)
    assert "Alumni sports day" not in week
    assert "Sports science quiz" in week  # has a course code
    commands.cmd_interests(conn, now=NOW, keep="alumni")  # keep wins over skip
    assert "Alumni sports day" in commands.cmd_week(conn, make_settings(), now=NOW)
