"""Bosco, Dec 21: an add-on idea a normal user can't get by asking in chat counts as a bug. Three general gaps:
the owner's own reminders and deadlines ("remind me to renew my passport on 1 March 2027"), a watch that reads a
site on a schedule and messages a change ("watch eStudent for a seat in COMP1011 every 30 minutes"), and mail sorting
numbers on his real mail from his own checks."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from secretary import watch as watch_mod
from secretary.config import Settings
from secretary.store import repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=HKT)  # a Monday
ESTUDENT = "https://www38.polyu.edu.hk/eStudent/"


def _svc(tmp_path, *, estudent=True):
    from secretary.chat.service import UnifiedChatService
    from secretary.collectors import sites

    db = tmp_path / "s.db"
    conn = connect(db)
    if estudent:
        repo.add_site(conn, sites.new_site(name="eStudent", start_url=ESTUDENT, kind="generic"), now=NOW)
    conn.commit()
    conn.close()
    svc = UnifiedChatService(db, Settings(_env_file=None, db_path=str(db)), llm=None, allow_network=False)
    svc._now = lambda: NOW
    return svc


def _ask(svc, text):
    env = asyncio.run(svc.parse_intent(text))
    return env.parsed


# ---------------------------------------------------------------- 1. reminders

@pytest.mark.parametrize("text,what,day", [
    ("remind me to renew my passport on 1 March 2027", "renew my passport", "2027-03-01"),
    ("remind me on Friday to pay the rent", "pay the rent", "2026-12-25"),
    ("my passport expires on 3 March 2028", "My passport expires", "2028-03-03"),
    ("my rent is due on 5 Jan", "My rent", "2027-01-05"),  # no year and past this year: next year
    ("remind me about the CV in 3 days", "the CV", "2026-12-24"),
    ("add a deadline: tax return due 2 May 2027", "tax return", "2027-05-02"),
    ("提醒我下星期五交租", "交租", "2027-01-01"),
])
def test_reminder_becomes_a_deadline(tmp_path, text, what, day):
    from secretary.chat.intents import AddReminderIntent

    svc = _svc(tmp_path)
    p = _ask(svc, text)
    assert isinstance(p, AddReminderIntent) and p.what == what
    out = asyncio.run(svc.execute_safe_intent(p)).summary_text
    conn = connect(svc.db_path)
    row = conn.execute("SELECT i.*, s.kind FROM item i JOIN raw_item r ON r.id = i.raw_item_id "
                       "JOIN source s ON s.id = r.source_id ORDER BY i.id DESC LIMIT 1").fetchone()
    conn.close()
    assert row["kind"] == "owner" and row["type"] == "deadline" and row["status"] == "active"
    assert datetime.fromisoformat(row["due_at"]).astimezone(HKT).date().isoformat() == day
    assert f"#{row['id']}" in out


def test_reminder_with_a_time_and_a_past_day(tmp_path):
    svc = _svc(tmp_path)
    out = asyncio.run(svc.execute_safe_intent(_ask(svc, "remind me to submit the form by 5pm tomorrow"))).summary_text
    assert "Tue 22 Dec 2026 17:00" in out
    out = asyncio.run(svc.execute_safe_intent(_ask(svc, "remind me to pay on 1 Jan 2020"))).summary_text
    assert "already passed" in out


def test_reminders_are_not_everything_with_remind(tmp_path):
    from secretary.chat.intents import detect_reminder_request

    for t in ("remind me later", "what's due this week", "remind me what you did", "snooze #4"):
        assert detect_reminder_request(t) is None, t


def test_a_reminder_shows_with_the_deadlines(tmp_path):
    svc = _svc(tmp_path)
    asyncio.run(svc.execute_safe_intent(_ask(svc, "remind me on Wednesday to call the landlord")))
    conn = connect(svc.db_path)
    rows = repo.items_due_between(conn, NOW, NOW + timedelta(days=7))
    conn.close()
    assert [r["title"] for r in rows] == ["call the landlord"]


# ---------------------------------------------------------------- 2. real-mail numbers

def test_mail_accuracy_counts_only_his_own_checks_of_real_mail(tmp_path):
    from secretary.chat.intents import MailAccuracyIntent
    from secretary.chat.service import mail_accuracy_text

    svc = _svc(tmp_path)
    assert isinstance(_ask(svc, "how accurate is mail sorting on my real mail?"), MailAccuracyIntent)
    conn = connect(svc.db_path)
    assert "haven't read any of your real mail" in mail_accuracy_text(conn)
    src = repo.upsert_source(conn, "outlook", "outlook:me@polyu.edu.hk")
    ids = []
    for n in range(4):
        rid, _ = repo.insert_raw_item(conn, source_id=src, external_id=f"m{n}", title=f"t{n}", body_text="b", url=None,
                                      fetched_at=NOW, label="real")
        ids.append(rid)
    sim_src = repo.upsert_source(conn, "outlook", "outlook:sim")
    sim, _ = repo.insert_raw_item(conn, source_id=sim_src, external_id="s", title="s", body_text="b", url=None,
                                  fetched_at=NOW, label="simulated")
    conn.execute("UPDATE raw_item SET filtered_reason = 'promo' WHERE id IN (?, ?, ?, ?)", (*ids[:3], sim))
    for rid, verdict in ((ids[0], "correct_skip"), (ids[1], "correct_skip"), (ids[2], "wrong_skip"),
                         (sim, "wrong_skip")):
        conn.execute("INSERT INTO triage_label(raw_item_id, verdict, labelled_at) VALUES (?, ?, ?)",
                     (rid, verdict, NOW.isoformat()))
    conn.commit()
    text = mail_accuracy_text(conn)
    conn.close()
    assert "[Real]: I read 4 and skipped 3" in text and "You checked 3 skipped mails: 2 were right" in text
    assert "66.7%" in text and "too few" in text  # the simulated label is never counted


# ---------------------------------------------------------------- 3. watches

def test_watch_request_is_a_card_for_a_site_in_his_sites(tmp_path):
    from secretary.chat.intents import IntentTier, WatchSiteIntent, tier_for_intent

    svc = _svc(tmp_path)
    p = svc._resolve_watch(
        {"site": "eStudent", "goal": "a seat in COMP1011", "every": 30, "days": 7},
        "en",
    )
    assert isinstance(p, WatchSiteIntent) and tier_for_intent(p) == IntentTier.T2_APPROVAL
    assert p.url == ESTUDENT and p.site_name == "eStudent" and p.every_min == 30 and p.days == 7
    target = asyncio.run(svc.resolve_t2_target(p))
    args = asyncio.run(svc.bind_t2_arguments(p, target))
    text = asyncio.run(svc.describe_t2_target(p, target))
    assert "never presses Add, Confirm, Submit, Pay" in text and "every 30 minutes for 7 days" in text
    out = asyncio.run(svc.execute_approved_t2("watch_site", target, args))
    assert out["ok"] and "Watching #1" in out["message"]
    from secretary.chat.intents import WatchListIntent
    assert "#1 eStudent, every 30 min" in asyncio.run(svc.execute_safe_intent(WatchListIntent())).summary_text
    assert "Stopped watch #1" in asyncio.run(svc.execute_safe_intent(WatchListIntent(stop_id=1))).summary_text


def test_watch_limits(tmp_path):
    from secretary.chat.intents import GeneralHelpIntent, WatchSiteIntent

    svc = _svc(tmp_path, estudent=False)
    p = svc._resolve_watch(
        {"site": "eStudent", "goal": "a seat in COMP1011", "every": 5},
        "en",
    )
    assert isinstance(p, GeneralHelpIntent) and "add my PolyU eStudent" in p.clarification_prompt
    svc = _svc(tmp_path / "b") if (tmp_path / "b").mkdir() is None else None
    p = svc._resolve_watch(
        {"site": "eStudent", "goal": "a seat in ABCT2326", "every": 5, "days": 60},
        "en",
    )
    assert isinstance(p, WatchSiteIntent) and p.every_min == 15 and p.days == 30  # floor and cap
    assert not isinstance(_ask(svc, "check eStudent for my timetable"), WatchSiteIntent)  # one-off read
    assert not isinstance(_ask(svc, "watch out for scams"), WatchSiteIntent)


def test_watch_runs_report_only_changes_and_end(tmp_path):
    conn = connect(tmp_path / "w.db")
    wid = watch_mod.add(conn, site_name="eStudent", start_url=ESTUDENT, goal="a seat in COMP1011", every_min=30,
                        days=1, now=NOW)
    answers = iter(["Done (2 steps). Seats: 0 (12.3 s)", "Done (3 steps). Seats: 0 (9.1 s)", "Done (2 steps). Seats: 2"])
    read = lambda w: next(answers)  # noqa: E731
    first = watch_mod.run_due(conn, read, now=NOW)
    assert [(w.id, f) for w, _t, f in first] == [(wid, True)]
    assert watch_mod.run_due(conn, read, now=NOW + timedelta(minutes=10)) == []  # not due yet
    assert watch_mod.run_due(conn, read, now=NOW + timedelta(minutes=31)) == []  # same answer: no message
    news = watch_mod.run_due(conn, read, now=NOW + timedelta(minutes=62))
    assert len(news) == 1 and "Seats: 2" in news[0][1] and "changed" in watch_mod.message(*news[0][:2], first=False)
    assert watch_mod.run_due(conn, read, now=NOW + timedelta(days=2)) == []
    assert conn.execute("SELECT status FROM watch WHERE id = ?", (wid,)).fetchone()[0] == "ended"


def test_at_most_five_watches_and_a_broken_page_does_not_stop_the_rest(tmp_path):
    conn = connect(tmp_path / "w.db")
    for n in range(5):
        watch_mod.add(conn, site_name=f"s{n}", start_url=ESTUDENT, goal="g", every_min=30, days=7, now=NOW)
    with pytest.raises(ValueError):
        watch_mod.add(conn, site_name="six", start_url=ESTUDENT, goal="g", every_min=30, days=7, now=NOW)

    def read(w):
        if w.site_name == "s0":
            raise RuntimeError("tab closed")
        return "ok"

    got = watch_mod.run_due(conn, read, now=NOW)
    assert len(got) == 5 and "Could not check this time" in got[0][1]


def test_watch_activity_log_lines(tmp_path):
    from secretary import timeline

    conn = connect(tmp_path / "w.db")
    wid = watch_mod.add(conn, site_name="eStudent", start_url=ESTUDENT, goal="g", every_min=30, days=7, now=NOW)
    watch_mod.run_due(conn, lambda w: "a", now=NOW)
    lines = [e.text for e in timeline.timeline_events(conn, HKT, now=NOW + timedelta(minutes=1), days=1)]
    assert any(f"started watch #{wid} on eStudent" in x for x in lines)
