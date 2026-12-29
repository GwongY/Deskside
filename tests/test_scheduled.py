"""Scheduled tasks only read and remind (secretary/scheduled.py)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from secretary import scheduled as sc
from secretary.chat import threads
from secretary.store import db as database
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 29, 9, 0, tzinfo=HK)  # a Tuesday


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "s.db"

    def open_db():
        return connect(path)
    return open_db


def add(db, **kw):
    c = db()
    try:
        return sc.save(c, **{"text": "What is due?", "kind": "ask", "at": "08:30", "days": range(7), "now": NOW, **kw})
    finally:
        c.close()


def test_the_next_time_is_on_his_clock():
    assert sc.next_time("08:30", (0, 1, 2, 3, 4, 5, 6), NOW) == datetime(2026, 12, 30, 8, 30, tzinfo=HK)
    assert sc.next_time("21:00", (1,), NOW) == datetime(2026, 12, 29, 21, 0, tzinfo=HK)
    assert sc.next_time("08:30", (1,), NOW) == datetime(2027, 1, 5, 8, 30, tzinfo=HK)


@pytest.mark.parametrize("bad", [{"at": "8:30"}, {"at": "25:00"}, {"days": []}, {"days": [9]}, {"text": " "}, {"kind": "send"}, {"text": "x" * 400}])
def test_what_cannot_be_kept_is_refused(db, bad):
    with pytest.raises(ValueError):
        add(db, **bad)


def test_each_time_runs_once_even_with_two_programs(db):
    add(db)
    later, told = NOW + timedelta(days=1), []
    assert sc.run_due(db, lambda t: pytest.fail("not yet"), lambda *_: None, now=NOW) == 0

    def look(text):
        assert sc.run_due(db, lambda t: pytest.fail("twice"), lambda *_: None, now=later) == 0  # the other program, meanwhile
        return "Two things are due."
    assert sc.run_due(db, look, lambda t, said: told.append(said), now=later) == 1
    assert told == ["Two things are due."]
    c = db()
    turn = threads.history(c)[0]
    assert turn["via"] == "scheduled" and turn["reply"] == "Two things are due." and turn["learned"] if "learned" in turn else True
    assert threads.recent(c, now=later) == []  # it is not something the owner said
    assert sc.tasks(c)[0].next_at.astimezone(HK) == datetime(2026, 12, 31, 8, 30, tzinfo=HK)


def test_long_overdue_is_skipped_and_paused_stays_quiet(db):
    tid = add(db, kind="remind")
    assert sc.run_due(db, str, lambda *_: None, now=NOW + timedelta(days=3)) == 0
    c = db()
    sc.pause(c, tid, True, now=NOW)
    c.close()
    assert sc.run_due(db, str, lambda *_: None, now=NOW + timedelta(days=1)) == 0


def test_a_failed_look_up_says_so_and_a_failed_notification_changes_nothing(db):
    add(db)

    def boom(*_):
        raise RuntimeError
    assert sc.run_due(db, boom, boom, now=NOW + timedelta(days=1)) == 1
    c = db()
    assert "could not look this up" in sc.tasks(c)[0].last_text


def test_a_database_opened_for_a_look_up_cannot_be_written(db):
    db().close()
    mark = database.READ_ONLY.set(True)
    try:
        c = db()
        with pytest.raises(sqlite3.OperationalError):
            c.execute("INSERT INTO setting(key, value) VALUES ('a', 'b')")
        c.close()
    finally:
        database.READ_ONLY.reset(mark)
    c = db()
    c.execute("INSERT INTO setting(key, value) VALUES ('a', 'b')")


# ---- the answer to a task ----

def look(tmp_path, monkeypatch, parsed, *, confidence=1.0, text="do it"):
    from secretary.chat.intents import IntentEnvelope
    from secretary.chat.service import UnifiedChatService

    from test_ai_router import FakeRouterLLM, _make_service

    base = _make_service(tmp_path, FakeRouterLLM([]))

    async def route(self, *_a, **_k):
        return IntentEnvelope(parsed=parsed, reply_language="en", confidence=confidence)
    monkeypatch.setattr(UnifiedChatService, "_route_intent", route)
    return sc.look_up(base.db_path, base.settings, FakeRouterLLM([]), text), base


def test_a_reading_question_is_answered(tmp_path, monkeypatch):
    from secretary.chat.intents import ReadDeadlinesIntent

    said, base = look(tmp_path, monkeypatch, ReadDeadlinesIntent(), text="what is due")
    assert said and said not in sc.NEEDS_YOU.values()


def test_whatever_changes_or_sends_ends_the_run(tmp_path, monkeypatch):
    from secretary.chat.intents import AddReminderIntent, SendEmailIntent, UndoLastIntent

    for parsed in (SendEmailIntent.model_construct(intent="send_email"), AddReminderIntent.model_construct(intent="add_reminder"),
                   UndoLastIntent.model_construct(intent="undo_last")):
        said, base = look(tmp_path, monkeypatch, parsed)
        assert said == sc.NEEDS_YOU[False]
        c = connect(base.db_path)
        assert c.execute("SELECT COUNT(*) FROM item").fetchone()[0] == 0
        c.close()


def test_an_open_question_gets_reading_tools_and_nothing_else(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from secretary.agent_loop import runner
    from secretary.chat.intents import GeneralHelpIntent

    seen = {}

    def loop(text, ctx, **kw):
        seen.update(ctx=ctx, **kw)
        return SimpleNamespace(status="waiting_user", answer="Shall I send it?")
    monkeypatch.setattr(runner, "run_agent_loop", loop)
    said, _ = look(tmp_path, monkeypatch, GeneralHelpIntent(reply_language="en", topic="general"), confidence=0.5)
    ctx = seen["ctx"]
    assert said == sc.NEEDS_YOU[False] and set(ctx.allowed_tools) == set(sc.LOOKS) and ctx.unattended
    assert not ctx.computer_use and ctx.browser_steps is None and ctx.desktop_surface is None and seen["computer_use"] is False


# ---- from the chat ----

class Asked:
    def __init__(self, reply="tell | 20:00 | daily | what is due"):
        self.reply, self.calls = reply, 0

    def short_reply(self, **_):
        self.calls += 1
        return self.reply, 0.9


def test_his_own_clock_time_wins():
    got = sc.asked_for(Asked(), "every day at 7:45am tell me what is due")
    assert got == {"text": "what is due", "kind": "ask", "at": "07:45", "days": list(range(7))}


@pytest.mark.parametrize("text", ["what is due this week", "每日溫少啲書啦 一個鐘夠", "remind me at 5pm to call mum"])
def test_the_model_is_not_asked_about_other_messages(text):
    llm = Asked()
    assert sc.asked_for(llm, text) is None and llm.calls == 0


def test_something_else_or_a_bad_time_is_an_ordinary_message():
    assert sc.asked_for(Asked("none"), "gym every Monday at 6pm") is None
    assert sc.asked_for(Asked("tell | soon | daily | what is due"), "every morning tell me what is due") is None
    assert sc.asked_for(Asked("tell | 08:00 | never | what is due"), "every morning tell me what is due") is None
    assert sc.asked_for(Asked("remind | 09:00 | Mon Wed | x"), "every Monday and Wednesday morning remind me x")["days"] == [0, 2]


@pytest.mark.parametrize("text,days", [("逢星期一朝早九點提我交週記", [0]), ("every Tuesday and Thursdays at 6pm", [1, 3]), ("Wednesday and Saturday", [2, 5]),
                                       ("禮拜日同星期三", [2, 6]), ("Monday to Friday at 8am", []), ("every day, on my wedding site", [])])
def test_the_days_he_wrote_out_win(text, days):
    assert sc._said_days(text) == days
