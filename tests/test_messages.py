from datetime import datetime, timedelta

from helpers import NOW, TZ
from secretary.bot import messages
from secretary.store import repo


def test_week_groups_by_day_and_shows_time(conn, add_item):
    lab = add_item(title="Lab Report 2", course="RS1010", due=datetime(2026, 11, 20, 23, 59, tzinfo=TZ))
    quiz = add_item(title="Quiz 3", due=datetime(2026, 11, 22, 10, 0, tzinfo=TZ))
    assert messages.build_week(conn, now=NOW, tz=TZ).splitlines() == [
        "**Next 7 days**",
        "**Fri 20 Nov**",
        f"📝 **Lab Report 2** (RS1010) — 23:59 · #{lab}",
        "**Sun 22 Nov**",
        f"📝 **Quiz 3** — 10:00 · #{quiz}",
    ]


def test_unknown_time_is_said_plainly(conn, add_item):
    add_item(title="Essay", due=datetime(2026, 11, 21, tzinfo=TZ), time_known=False)
    assert "**Essay** — no time given" in messages.build_week(conn, now=NOW, tz=TZ)


def test_deadline_within_48h_is_flagged_and_events_use_calendar(conn, add_item):
    add_item(title="Soon", due=NOW + timedelta(hours=20))
    add_item(title="Talk", type_="event", due=NOW + timedelta(hours=30))
    text = messages.build_week(conn, now=NOW, tz=TZ)
    assert "⚠️ **Soon**" in text
    assert "📅 **Talk**" in text


def test_done_and_superseded_items_are_hidden(conn, add_item):
    repo.mark_done(conn, add_item(title="Finished"))
    add_item(title="Old version", ext="a1", body="v1")
    add_item(title="New version", ext="a1", body="v2")
    text = messages.build_week(conn, now=NOW, tz=TZ)
    assert "Finished" not in text and "Old version" not in text and "New version" in text


def test_empty_week(conn):
    assert "Nothing due" in messages.build_week(conn, now=NOW, tz=TZ)


def test_markdown_in_titles_is_neutralised(conn, add_item):
    add_item(title="**bold** @everyone")
    text = messages.build_week(conn, now=NOW, tz=TZ)
    assert "**bold**" not in text
    assert r"\*\*bold\*\*" in text
    assert "@everyone" not in text.replace("@\u200beveryone", "")


def test_today_stops_at_midnight(conn, add_item):
    add_item(title="Tonight", due=NOW + timedelta(hours=3))
    add_item(title="Tomorrow", due=NOW + timedelta(days=1))
    text = messages.build_today(conn, now=NOW, tz=TZ)
    assert "Tonight" in text and "Tomorrow" not in text


def test_digest_has_date_pause_banner_and_suspicious_section(conn, add_item):
    add_item(title="Register me now", suspicious=True)
    text = messages.build_digest(conn, now=NOW, tz=TZ, paused=True)
    assert text.startswith("**Daily digest** — Wed 18 Nov 2026")
    assert "Paused" in text
    assert "Suspicious messages — no action taken" in text and "Register me now" in text


def test_urgent_message_shows_day_and_time(conn, add_item):
    add_item(title="Quiz", due=datetime(2026, 11, 19, 10, 0, tzinfo=TZ))
    rows = repo.urgent_unalerted(conn, now=NOW, within=timedelta(hours=48))
    [(text, ids)] = messages.build_urgent(rows, now=NOW, tz=TZ)
    assert len(ids) == 1
    assert text.startswith("⏰ **Due within 48 hours**")
    assert "⚠️ **Quiz** — Thu 19 Nov 10:00" in text


def test_status_lists_state_model_data_and_sources(conn):
    repo.upsert_source(conn, "web", "blackboard")
    sid = repo.upsert_source(conn, "outlook", "mail")
    repo.mark_source_run(conn, sid, status="ok", when=NOW)
    lines = messages.build_status(conn, tz=TZ, model="qwen", data_label="simulated").splitlines()
    assert "State: ▶️ running" in lines
    assert "Model: qwen (local)" in lines
    assert "Data: simulated" in lines
    assert "• blackboard (web): new, last run never" in lines
    assert "• mail (outlook): ok, last run 18 Nov 09:00" in lines


def test_status_with_no_sources(conn):
    assert "No sources have run yet." in messages.build_status(conn, tz=TZ, model="m", data_label="real")


def test_fit_message_cuts_whole_lines():
    text = "\n".join(f"line {i}" for i in range(2000))
    out = messages.fit_message(text, limit=200)
    assert len(out) <= 200
    assert out.endswith("… (more)")
    assert all(line.startswith("line ") for line in out.splitlines()[:-1])


def test_fit_message_leaves_short_text_alone():
    assert messages.fit_message("short") == "short"


def test_urgent_splits_into_messages_without_dropping_any_item(conn, add_item):
    for n in range(30):
        add_item(title=f"Deadline number {n:02d} with a fairly long descriptive title",
                 due=NOW + timedelta(hours=1 + n))
    rows = repo.urgent_unalerted(conn, now=NOW, within=timedelta(hours=48))
    chunks = messages.build_urgent(rows, now=NOW, tz=TZ)
    assert len(chunks) > 1
    assert all(len(text) <= messages.MESSAGE_LIMIT for text, _ in chunks)
    assert all(text.startswith("⏰ **Due within 48 hours**") for text, _ in chunks)
    assert [i for _, ids in chunks for i in ids] == [r["id"] for r in rows]
    for text, ids in chunks:
        assert all(f"#{i}" in text for i in ids)
    assert "(more)" not in "".join(t for t, _ in chunks)


def test_newlines_in_titles_and_courses_are_flattened(conn, add_item):
    add_item(title="Lab\r\n\nreport\n# fake heading", course="RS\n1010")
    text = messages.build_week(conn, now=NOW, tz=TZ)
    assert "Lab report \# fake heading" in text and "RS 1010" in text
    assert "\r" not in text
    assert all(line.startswith(("**", "⚠️", "📝", "📅")) for line in text.split("\n"))
    assert messages.esc("a\r\n\r\nb\nc") == "a b c"


def test_digest_looks_14_days_ahead_but_week_stays_7(conn, add_item):
    add_item(title="Due in 10 days", due=NOW + timedelta(days=10))
    add_item(title="Due in 15 days", due=NOW + timedelta(days=15))
    digest = messages.build_digest(conn, now=NOW, tz=TZ, paused=False)
    assert "**Next 14 days**" in digest
    assert "Due in 10 days" in digest and "Due in 15 days" not in digest
    week = messages.build_week(conn, now=NOW, tz=TZ)
    assert week.startswith("**Next 7 days**") and "Due in 10 days" not in week
