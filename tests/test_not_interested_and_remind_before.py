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


class _SmallTalkThenOpp(FakeRouterLLM):
    def __init__(self, router_replies, wish_any: str = "other", wish_any_sure: float = 0.99,
                 cal_followup: str = "no", cal_sure: float = 0.99, cal_ask: dict | None = None):
        super().__init__(router_replies)
        self.wish_any = wish_any
        self.wish_any_sure = wish_any_sure
        self.cal_followup = cal_followup
        self.cal_sure = cal_sure
        self.cal_ask = cal_ask or {}

    def short_reply(self, *, step: str = "", **_):
        if step == "opp_wish_any":
            return (self.wish_any, self.wish_any_sure)
        if step == "opp_wish":
            return ("drop", 0.99)
        if step == "calendar_followup":
            return (self.cal_followup, self.cal_sure)
        return ("other", 0.0)

    def complete_json(self, *, schema, step: str = "", **kwargs):
        if step == "chat_smalltalk":
            if "mood" in schema.model_fields:
                return schema(mood="never_mind")
            return schema(reply="No problem.")
        if step == "calendar":
            return schema(**self.cal_ask)
        return super().complete_json(schema=schema, step=step, **kwargs)


def test_not_interested_without_name_offers_buttons_and_button_removes_it(tmp_path: Path):
    llm = _SmallTalkThenOpp([GroupPick(group_number=9)], wish_any="drop")
    svc = _make_service(tmp_path, llm)
    conn = connect(svc.db_path)
    now = datetime.now(svc.settings.tz)
    _, oid1 = _opp(conn, "Robot Design Contest", days=60, created=now)
    _, oid2 = _opp(conn, "Summer Research Fellowship", days=70, created=now)
    conn.commit(), conn.close()

    parsed = asyncio.run(svc.parse_intent("I am not interested in this opportunity")).parsed
    assert isinstance(parsed, MarkInterestedIntent) and parsed.not_for_me and parsed.opp_id is None and parsed.title_hint is None
    res = svc._execute_safe_sync(parsed)
    assert "take off your list" in res.summary_text.lower()
    assert svc._offer is not None
    labels = [c.label for c in svc._offer.choices]
    assert "Robot Design Contest" in labels and "Summer Research Fellowship" in labels

    # Clicking the button removes that opportunity
    pressed = asyncio.run(svc.parse_intent("Robot Design Contest")).parsed
    assert "Robot Design Contest" in pressed.clarification_prompt and "undo" in pressed.clarification_prompt.lower()
    conn = connect(svc.db_path)
    remaining = [o.opp.id for o in open_opportunities.open_list(conn, now=datetime.now(svc.settings.tz))]
    assert oid1 not in remaining and oid2 in remaining
    conn.close()


def test_not_interested_after_showing_opp_removes_it_directly(tmp_path: Path):
    forget_idx = [k for k, *_ in ai_router.GROUP_ACTIONS["correction_undo"]].index("forget_lesson") + 1
    llm = _SmallTalkThenOpp(
        [GroupPick(group_number=5), ActionPick(action_number=forget_idx, words=["Robot Design Contest"])],
        wish_any="drop",
    )
    svc = _make_service(tmp_path, llm)
    conn = connect(svc.db_path)
    now = datetime.now(svc.settings.tz)
    _, oid = _opp(conn, "Robot Design Contest", days=60, created=now)
    conn.commit(), conn.close()
    svc._remember_turn("show me Robot Design Contest", f"Opportunity #{oid}: Robot Design Contest")
    svc._route_context = svc._recent_context_text()

    parsed = asyncio.run(svc.parse_intent("I am not interested in this opportunity")).parsed
    assert isinstance(parsed, MarkInterestedIntent) and parsed.not_for_me
    res = svc._execute_safe_sync(parsed)
    assert "took Robot Design Contest off your list" in res.summary_text
    conn = connect(svc.db_path)
    assert not open_opportunities.open_list(conn, now=datetime.now(svc.settings.tz))
    conn.close()


def test_how_long_is_it_after_calendar_answer_returns_duration(tmp_path: Path):
    from secretary.chat.intents import CalendarIntent

    set_effort_idx = [k for k, *_ in ai_router.GROUP_ACTIONS["calendar_tasks"]].index("set_effort") + 1
    now = datetime.now(tz=None)
    llm = _SmallTalkThenOpp(
        [GroupPick(group_number=1), ActionPick(action_number=set_effort_idx, words=["How long is it?"])],
        cal_followup="yes",
        cal_ask={"is_question": True, "action": "show", "event_number": 1},
    )
    svc = _make_service(tmp_path, llm)
    conn = connect(svc.db_path)
    now = datetime.now(svc.settings.tz)
    at = (now + timedelta(days=2)).replace(hour=15, minute=0, second=0, microsecond=0)
    calendar_book.apply_change(conn, "add", fields=calendar_book.check_fields(title="Dentist", start=at, end=at + timedelta(hours=1)), now=now)
    conn.commit(), conn.close()

    svc._calendar_context = True
    svc._remember_turn("when is my dentist?", f"{at:%a} {at.day} {at:%b}\n- 15:00 to 16:00 Dentist")
    env = asyncio.run(svc.parse_intent("How long is it?"))
    assert isinstance(env.parsed, CalendarIntent)
    res = svc._execute_safe_sync(env.parsed)
    assert "15:00 to 16:00" in res.summary_text and "1 hour" in res.summary_text and "Dentist" in res.summary_text


def test_non_followup_chat_is_not_hijacked(tmp_path: Path):
    llm = _SmallTalkThenOpp([GroupPick(group_number=9), GroupPick(group_number=9)], wish_any="other", cal_followup="no")
    svc = _make_service(tmp_path, llm)
    conn = connect(svc.db_path)
    _opp(conn, "Robot Design Contest", days=60, created=datetime.now(svc.settings.tz))
    conn.commit(), conn.close()

    env_thanks = asyncio.run(svc.parse_intent("thanks"))
    assert isinstance(env_thanks.parsed, GeneralHelpIntent) and env_thanks.parsed.topic == "small_talk"

    svc._calendar_context = True
    svc._remember_turn("when is my dentist?", "Thu 31 Dec\n- 15:00 to 16:00 Dentist")
    env_tired = asyncio.run(svc.parse_intent("I'm tired"))
    assert isinstance(env_tired.parsed, GeneralHelpIntent) and env_tired.parsed.topic == "small_talk"
