"""Two chat mistakes seen with the real model: "I am not interested in X" marked X as interested, and "remind me an hour
before the dentist" was read as "remind me to <do> on <day>" and asked for a date."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

from secretary.chat import ai_router
from secretary.chat.ai_router import ActionPick, GroupPick
from secretary.chat.intents import AddReminderIntent, GeneralHelpIntent, MarkInterestedIntent, RemindBeforeIntent
from secretary.pipeline import calendar_book, open_opportunities
from secretary.store import repo
from secretary.store.db import connect

from test_ai_router import FakeRouterLLM, _make_service
from test_reminders_and_opportunities import _opp


class Wish(FakeRouterLLM):
    def __init__(self, word: str, sure: float = 0.99):
        mark = [k for k, *_ in ai_router.GROUP_ACTIONS["mail"]].index("mark_interested") + 1
        super().__init__([GroupPick(group_number=2), ActionPick(action_number=mark, words=["Robot Design Contest"])])
        self.word, self.sure = word, sure

    def short_reply(self, *, step: str = "", **_):
        return (self.word, self.sure) if step == "opp_wish" else ("other", 0.0)


def _asked(tmp_path: Path, llm, text: str):
    svc = _make_service(tmp_path, llm)
    conn = connect(svc.db_path)
    _, oid = _opp(conn, "Robot Design Contest", days=20, created=datetime.now(svc.settings.tz))
    conn.commit(), conn.close()
    return svc, oid, asyncio.run(svc.parse_intent(text)).parsed


def test_turning_one_down_takes_it_off_the_list(tmp_path: Path):
    svc, oid, parsed = _asked(tmp_path, Wish("drop"), "I am not interested in the Robot Design Contest")
    assert isinstance(parsed, MarkInterestedIntent) and parsed.not_for_me
    said = svc._execute_safe_sync(parsed).summary_text
    conn = connect(svc.db_path)
    assert not open_opportunities.open_list(conn, now=datetime.now(svc.settings.tz))  # gone from the list
    assert repo.get_opportunity(conn, oid).status != "interested" and "Robot Design Contest" in said and "undo" in said.lower()
    assert conn.execute("SELECT COUNT(*) FROM portfolio_entry").fetchone()[0] == 0
    conn.close()


def test_wanting_it_still_marks_it(tmp_path: Path):
    _, _, parsed = _asked(tmp_path, Wish("keep"), "I am interested in the Robot Design Contest")
    assert isinstance(parsed, MarkInterestedIntent) and not parsed.not_for_me


def test_when_the_model_is_not_sure_the_owner_is_asked(tmp_path: Path):
    _, _, parsed = _asked(tmp_path, Wish("keep", 0.6), "about the Robot Design Contest, not sure really")
    assert isinstance(parsed, GeneralHelpIntent) and "?" in parsed.clarification_prompt


class Dentist(FakeRouterLLM):
    def complete_json(self, *, schema, step: str = "", **kwargs):
        if step == "remind_before":
            return schema(wants="a reminder before a thing in the list", number=1, how_many=1, unit="hours")
        return super().complete_json(schema=schema, step=step, **kwargs)


def test_an_hour_before_a_thing_is_not_a_new_task_without_a_date(tmp_path: Path):
    svc = _make_service(tmp_path, Dentist([]))
    conn = connect(svc.db_path)
    now = datetime.now(svc.settings.tz)
    at = now + timedelta(days=2)
    calendar_book.apply_change(conn, "add", fields=calendar_book.check_fields(title="Dentist", start=at, end=at + timedelta(hours=1)), now=now)
    conn.close()
    parsed = asyncio.run(svc.parse_intent("remind me an hour before the dentist")).parsed
    assert isinstance(parsed, RemindBeforeIntent) and parsed.minutes == 60


def test_a_reminder_with_a_day_is_read_as_before(tmp_path: Path):
    parsed = asyncio.run(_make_service(tmp_path, Dentist([])).parse_intent("remind me to pay rent on 5 January")).parsed
    assert isinstance(parsed, AddReminderIntent)
