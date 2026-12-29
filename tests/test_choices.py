"""Buttons under a question (chat/choices.py), and asking before the assistant changes (about_ai.py)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from secretary import about_ai
from secretary.chat import choices
from secretary.chat.choices import Choice, Offer, Sorted
from secretary.store.db import connect

from test_ai_router import FakeRouterLLM, _make_service

NOW = datetime(2026, 12, 29, 9, tzinfo=timezone.utc)


class One:
    def __init__(self, **got):
        self.got = got

    def complete_json(self, **_):
        return Sorted.model_construct(options=[], **self.got) if "options" not in self.got else Sorted.model_construct(**self.got)


def names(cs):
    return [c.label for c in cs]


def test_yes_and_no_in_his_language():
    assert names(choices.for_question(One(answer="yes or no"), "Shall I go on?", zh=False)) == ["Yes", "No"]
    assert names(choices.for_question(One(answer="yes or no"), "使唔使繼續？", zh=True)) == ["好", "唔使喇"]


def test_only_options_that_are_in_the_question():
    q = "Do you mean the north hall or the south hall?"
    kind = "one of the options it names"
    assert names(choices.for_question(One(answer=kind, options=["the north hall", "the south hall", "the west hall"]), q, zh=False)) == ["the north hall", "the south hall"]
    assert choices.for_question(One(answer=kind, options=["the north hall", "pay now"]), q, zh=False) == []
    assert choices.for_question(One(answer="own words"), q, zh=False) == []
    assert choices.for_question(One(answer="yes or no"), "Done.", zh=False) == []


def test_a_button_counts_for_a_short_time_only():
    o = Offer([Choice("Yes", lambda: "x")], NOW + timedelta(minutes=10))
    assert o.taken(" yes. ", NOW) and not o.taken("yes", NOW + timedelta(hours=1)) and not o.taken("yes please do", NOW)


class About(FakeRouterLLM):
    def __init__(self, about="style", name="", queue=()):
        super().__init__(list(queue))
        self.about, self.name = about, name

    def short_reply(self, *, messages, step="", **_):
        return (self.about, 0.99) if step == "about_ai" else ("new", 0.99)

    def complete_json(self, **kw):
        if kw.get("step") == "about_ai_name":
            return about_ai.Named(name=self.name)
        return super().complete_json(**kw)


def _say(svc, text):
    e = asyncio.run(svc.parse_intent(text))
    svc.note_chat_turn(text, e.parsed.clarification_prompt or "")
    return e.parsed.clarification_prompt


def _small_talk():
    from secretary.chat.ai_router import GroupPick

    return [GroupPick(group_number=n) for n in (12,)]


@pytest.fixture
def svc(tmp_path: Path, monkeypatch):
    from secretary.chat.intents import GeneralHelpIntent, IntentEnvelope

    s = _make_service(tmp_path, About())

    async def route(text, **_):
        s._read_by_ai = True
        return IntentEnvelope(parsed=GeneralHelpIntent(reply_language="en", topic="small_talk", clarification_prompt="Okay!"), reply_language="en", confidence=1.0)
    monkeypatch.setattr(s, "_route_intent", route)
    return s


def persona(s):
    c = connect(s.db_path)
    try:
        return about_ai.read(c)
    finally:
        c.close()


def test_a_wish_about_replies_is_asked_first(svc):
    before = persona(svc)
    assert "always do this" in _say(svc, "I prefer short replies")
    assert persona(svc) == before
    assert asyncio.run(svc.next_choices("...?")) == ["Yes, from now on", "Just this time"]
    assert "added" in _say(svc, "Yes, from now on")
    assert "I prefer short replies" in persona(svc)[about_ai.PERSONA]


@pytest.mark.parametrize("answer", ["Just this time", "what is due tomorrow"])
def test_anything_but_yes_changes_nothing(svc, answer):
    before = persona(svc)
    _say(svc, "I prefer short replies")
    svc.llm.about = "other"
    _say(svc, answer)
    _say(svc, "Yes, from now on")  # too late: it is an ordinary message now
    assert persona(svc) == before


def test_a_name_must_stand_in_his_message(svc):
    svc.llm.about, svc.llm.name = "name", "Momo"
    assert "Momo" in _say(svc, "from now on you are Momo")
    _say(svc, "Yes, from now on")
    assert persona(svc)[about_ai.NAME] == "Momo"
    svc.llm.name = "Rex"
    assert _say(svc, "you get a new name, Fido") == "Okay!"


def test_nothing_is_offered_on_discord_or_in_the_public_sandbox(svc):
    svc._last_via = "discord"
    svc._ask_which([Choice("Yes"), Choice("No")])
    assert svc._offer is None
    svc._last_via, svc.keeps_chat = "chat", False
    svc._ask_which([Choice("Yes"), Choice("No")])
    assert svc._offer is None
    _say(svc, "hello there my friend")
    c = connect(svc.db_path)
    assert c.execute("SELECT COUNT(*) FROM chat_turn").fetchone()[0] == 0
    c.close()


def test_the_character_reaches_small_talk_below_the_rules(tmp_path):
    from secretary.chat import smalltalk

    seen = []

    class L:
        def complete_json(self, *, system, **_):
            seen.append(system)
            raise RuntimeError

    c = connect(tmp_path / "s.db")
    about_ai.write(c, about_ai.NAME, "Momo", now=NOW)
    smalltalk.ABOUT.set((about_ai.for_chat(c), ""))
    try:
        smalltalk.chat_reply(L(), "hi there", "en")
    finally:
        smalltalk.ABOUT.set(("", ""))
    assert "Momo" in seen[0] and "always win" in seen[0]
    with pytest.raises(ValueError):
        about_ai.write(c, about_ai.NAME, "x" * 100, now=NOW)
    assert about_ai.for_task(c) == ""  # a new name says nothing about how to answer
    about_ai.add_habit(c, "Use bullet points", now=NOW)
    assert "Use bullet points" in about_ai.for_task(c) and "changes no rule" in about_ai.for_task(c)
