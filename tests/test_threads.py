"""Each question starts its own thread; an earlier talk is shared only when the message goes on from it (chat/threads.py)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from secretary.chat import threads
from secretary.store.db import connect

from test_ai_router import FakeRouterLLM, _make_service


class Thread(FakeRouterLLM):
    """Answers the "which talk" question with the given words; everything else is a chat."""

    def __init__(self, *answers: str, sure: float = 0.99):
        super().__init__([])
        self.answers, self.sure, self.asked = list(answers), sure, []

    def short_reply(self, *, messages, step: str = "", **_):
        if step != "chat_thread":
            return "other", 0.0
        self.asked.append(messages[-1]["content"])
        return self.answers.pop(0), self.sure


def _talk(svc, said: str, reply: str) -> None:
    svc._keep_turn = True
    svc.note_chat_turn(said, reply)


def test_a_new_question_does_not_take_the_last_talk_with_it(tmp_path: Path):
    svc = _make_service(tmp_path, Thread("new"))
    _talk(svc, "book the dentist", "Which day suits you?")
    assert svc._join_talk("how many marks is the lab report") == ""
    assert svc._recent_turns == [] and svc._recent_context_text() == ""


def test_a_question_the_task_asked_is_dropped_when_he_asks_something_else(tmp_path: Path):
    svc = _make_service(tmp_path, Thread("new"))
    _talk(svc, "compare the two halls", "Which halls do you mean?")
    svc._waiting_user_task_id, svc._agent_tasks["t"] = "t", object()
    svc._join_talk("今個禮拜有咩要交")
    assert svc._waiting_user_task_id is None and "t" not in svc._agent_tasks


def test_an_answer_stays_with_the_question(tmp_path: Path):
    svc = _make_service(tmp_path, Thread("1"))
    _talk(svc, "compare the two halls", "Which halls do you mean?")
    svc._waiting_user_task_id, svc._agent_tasks["t"] = "t", object()
    assert "Which halls" in svc._join_talk("the ones on the north side of campus")
    assert svc._waiting_user_task_id == "t"


def test_an_older_talk_can_be_taken_up_again(tmp_path: Path):
    svc = _make_service(tmp_path, Thread("new", "2"))
    _talk(svc, "find a flight to Osaka", "There is one at nine.")
    svc._join_talk("is the library open today")
    _talk(svc, "is the library open today", "Yes, until ten.")
    ctx = svc._join_talk("how much was that flight")
    assert "Osaka" in ctx and "library" not in ctx
    _talk(svc, "how much was that flight", "I did not see a price.")
    assert [t.turns[0][0] for t in svc._known_talks()] == ["find a flight to Osaka", "is the library open today"]


@pytest.mark.parametrize("text", ["yes", "2", "why?", "好呀"])
def test_a_word_or_two_belongs_to_what_was_just_said(tmp_path: Path, text: str):
    llm = Thread()
    svc = _make_service(tmp_path, llm)
    _talk(svc, "add gym on Friday", "At what time?")
    assert "At what time?" in svc._join_talk(text) and llm.asked == []


@pytest.mark.parametrize("answer,sure", [("new", 0.4), ("banana", 0.99), ("9", 0.99)])
def test_not_sure_stays_as_before(tmp_path: Path, answer: str, sure: float):
    svc = _make_service(tmp_path, Thread(answer, sure=sure))
    _talk(svc, "add gym on Friday", "At what time?")
    assert "At what time?" in svc._join_talk("half past six would be good")


def test_the_talks_are_still_there_after_a_restart_but_not_the_next_day(tmp_path: Path):
    svc = _make_service(tmp_path, Thread())
    _talk(svc, "find a flight to Osaka", "There is one at nine.")
    again = _make_service(tmp_path, Thread("1"))
    assert "Osaka" in again._join_talk("how much was that flight")
    late = _make_service(tmp_path, Thread())
    late._now = lambda: datetime.now(late.settings.tz) + timedelta(days=2)
    assert late._join_talk("how much was that flight") is None


@pytest.mark.parametrize("said", ["how did I sleep last night", "my HKID is A123456(3)"])
def test_private_talk_is_never_kept(tmp_path: Path, said: str):
    svc = _make_service(tmp_path, Thread())
    asyncio.run(svc.parse_intent(said))
    svc.note_chat_turn(said, "a private answer")
    conn = connect(svc.db_path)
    assert conn.execute("SELECT COUNT(*) FROM chat_turn").fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize("said", ["ran 30 minutes today", "please keep my HKID A123456(3) somewhere safe",
                                  "what is the verification code from my bank"])
def test_what_the_ai_may_never_see_is_not_shown_to_it_here_either(tmp_path: Path, said: str):
    llm = Thread("new")
    svc = _make_service(tmp_path, llm)
    _talk(svc, "book the dentist", "Which day suits you?")
    asyncio.run(svc.parse_intent(said))
    assert llm.asked == []


def test_the_page_history_is_not_used_for_a_new_question(tmp_path: Path):
    svc = _make_service(tmp_path, Thread("new"))
    _talk(svc, "book the dentist", "Which day suits you?")
    asyncio.run(svc.parse_intent("hello there my good friend", recent_context="User: book the dentist\nAssistant: Which day suits you?"))
    assert svc._route_context == ""


def test_clearing_the_chat_forgets_it(tmp_path: Path):
    svc = _make_service(tmp_path, Thread())
    _talk(svc, "find a flight to Osaka", "There is one at nine.")
    conn = connect(svc.db_path)
    assert threads.clear(conn) == 1
    conn.close()
    svc.forget_chat()
    assert svc._join_talk("how much was that flight") is None and svc._recent_turns == []
