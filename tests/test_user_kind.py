"""Who are you? (docs/FIRST_START_SPEC.md): the setting, the owner's own words, and what a non-student does not see."""
from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from secretary import user_kind
from secretary.chat.intents import GeneralHelpIntent, SetUserKindIntent
from secretary.chat.service import FlatIntentCall
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.dashboard.page import page_html
from secretary.store.db import connect


@pytest.fixture
def env(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", data_label="simulated", notes_dir=tmp_path / "notes")
    app = create_dashboard_app(s.db_path, settings=s)
    return app.state.chat_service, TestClient(app), s


def say(svc, text: str) -> str:
    async def go():
        envelope = await svc.parse_intent(text)
        return (await svc.execute_safe_intent(envelope.parsed)).summary_text
    return asyncio.run(go())


def kind(settings) -> str | None:
    conn = connect(settings.db_path)
    try:
        return user_kind.stored(conn)
    finally:
        conn.close()


@pytest.mark.parametrize("text,expected", [
    ("I'm not a student", "not_student"), ("I am not a student anymore.", "not_student"),
    ("I work in an office", "working"), ("actually, I'm not a student, I work in an office", "working"),
    ("我唔係學生", "not_student"), ("我唔係學生啦，我退咗休", "retired"), ("I'm retired", "retired"),
    ("I'm a mum", "family"), ("我係家庭主婦", "family"), ("I'm a student", "student"), ("我係學生", "student"),
    ("I am a student at PolyU", "student"),
])
def test_statements_are_read(text, expected):
    assert user_kind.detect_statement(text) == expected


@pytest.mark.parametrize("text", [
    "I'm a student at PolyU, when is the lab report due?", "I'm a student at X, when is my test", "am I a student?",
    "I'm not a student union member", "my son is a student", "I work in an office and need the report by Friday",
    "email my boss that I'm retired", "我係學生，幾時交功課", "what is a student visa", "",
])
def test_questions_and_other_talk_are_not(text):
    assert user_kind.detect_statement(text) is None


def test_said_in_chat_applies_at_once_with_one_sentence_and_undo(env):
    from fake_router import SimRouterLLM
    svc, _client, s = env
    svc.llm = SimRouterLLM()
    assert kind(s) is None
    reply = say(svc, "I'm not a student")
    assert kind(s) == "other" and reply.startswith("Done, I have you down as not a student") and "\n" not in reply
    assert "already" in say(svc, "I'm not a student")
    say(svc, "undo that")
    assert kind(s) is None
    say(svc, "I work in an office")
    assert kind(s) == "working"
    say(svc, "I'm not a student")  # keeps the better answer
    assert kind(s) == "working"
    say(svc, "我係學生")
    assert kind(s) == "student"


def test_a_model_cannot_set_it():
    fields = FlatIntentCall.model_json_schema()["properties"]["intent"]
    assert "set_user_kind" not in str(fields)


def test_a_question_that_mentions_being_a_student_is_still_answered(env):
    svc, _client, s = env
    env_ = asyncio.run(svc.parse_intent("I'm a student at PolyU, what is due this week?"))
    assert not isinstance(env_.parsed, SetUserKindIntent) and env_.parsed.intent == "read_deadlines"
    assert kind(s) is None


def test_help_has_no_school_features_for_non_students_only(env):
    svc, _client, _s = env
    assert "Grades" in say(svc, "What can you do?")
    say(svc, "I'm retired")
    plain = say(svc, "What can you do?")
    for word in ("Grades", "study", "Teach", "course", "school", "Deadlines"):
        assert word not in plain
    assert "remind me" in plain
    result = asyncio.run(svc.execute_safe_intent(GeneralHelpIntent()))
    assert "lecturer" not in str(result.card_payload) and "study" not in str(result.card_payload)


def test_api(env):
    _svc, client, s = env
    assert client.get("/api/about-you").json() == {"user_kind": None, "show_study_tools": True}
    assert client.post("/api/about-you", json={"user_kind": "working"}).json()["user_kind"] == "working"
    assert kind(s) == "working" and client.get("/api/about-you").json() == {"user_kind": "working", "show_study_tools": False}
    assert client.post("/api/about-you", json={"user_kind": "wizard"}).status_code == 422
    assert client.post("/api/about-you", json={"user_kind": "retired"},
                       headers={"Origin": "http://evil.example"}).status_code == 403


def test_school_is_not_required_for_a_non_student(env):
    _svc, client, _s = env

    def checks():
        return {c["id"]: c for c in client.get("/api/setup-status").json()["checks"]}

    before = checks()
    assert before["school"]["essential"] and before["school"]["label"] == "Course site" and "timetable" in before
    client.post("/api/about-you", json={"user_kind": "family"})
    after = checks()
    assert not after["school"]["essential"] and after["school"]["label"] == "Your websites"
    assert "timetable" not in after and after["study_plan"]["label"] == "Time plan"
    words = " ".join(c["label"] + c["detail"] + c["fix"] for c in after.values())
    for word in ("Course", "Blackboard", "Canvas", "university", "LLM_", "Skipped-mail labels"):
        assert word not in words


def test_the_page_asks_and_has_no_tier_names():
    html = page_html()
    for text in ("Who are you?", "Parent or family", "Something else", "Your websites", "/api/about-you",
                 "What's on this week?", "Remind me to "):
        assert text in html, text
    assert "'About you'" not in html and "loadAboutYou" not in html  # asked once in the guide, changed later by chat
    assert "(T3)" not in html and "AES-256" not in html
