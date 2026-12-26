"""Settings in everyday words and "how do I ..." about this app. A fake model; made-up data."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from secretary import settings_edit, undo
from secretary.chat import app_guide, settings_chat
from secretary.chat.intents import IntentTier, tier_for_intent
from secretary.chat.routing import FlatIntentCall
from secretary.config import Settings
from secretary.store.db import connect

NOW = datetime(2026, 12, 28, 21, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))


class FakeLLM:
    def __init__(self, **answer):
        self.answer, self.seen = answer, ""

    def complete_json(self, *, system, user, schema, **_kw):
        self.seen = system + user
        return schema(**self.answer)


@pytest.fixture
def env(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "s.db")
    c = connect(s.db_path)
    yield c, s
    c.close()


def pick(key, value):
    keys = [s.key for s in settings_chat.changeable()]
    return FakeLLM(setting_number=keys.index(key) + 1, new_value=value)


def value(env, key):
    return settings_edit.current_value(env[0], env[1], settings_edit.find_spec(key))


def test_everyday_words_change_a_setting_at_once_and_undo_puts_it_back(env):
    r = settings_chat.answer(env[0], pick("proactive_quiet_start", "21:00"), env[1], "夜晚唔好再嘈我", now=NOW, model_ready=True)
    assert r.offer is None and "21:00" in r.summary_text and "改好咗" in r.summary_text
    assert value(env, "proactive_quiet_start") == "21:00"
    undo.undo(env[0], undo.latest_undoable(env[0], now=NOW), now=NOW)
    assert value(env, "proactive_quiet_start") == "22:00"


@pytest.mark.parametrize("key, new", [("egress_enforce", "off"), ("offline_mode", "on"), ("notes_in_discord", "on"),
                                      ("email_send_mode", "send"), ("weekly_grades", "on"), ("retention_raw_days", "300")])
def test_safety_privacy_and_sending_keep_the_card(env, key, new):
    before = value(env, key)
    r = settings_chat.answer(env[0], pick(key, new), env[1], "do it", now=NOW, model_ready=True)
    assert r.offer and r.offer["action_type"] == "change_setting" and value(env, key) == before


def test_showing_more_in_discord_keeps_the_card_but_showing_less_does_not(env):
    assert settings_chat.answer(env[0], pick("discord_detail", "minimal"), env[1], "x", now=NOW, model_ready=True).offer is None
    assert settings_chat.answer(env[0], pick("discord_detail", "full"), env[1], "x", now=NOW, model_ready=True).offer


@pytest.mark.parametrize("llm", [FakeLLM(), FakeLLM(setting_number=99, new_value="on"), pick("digest_time", "sometime"),
                                 FakeLLM(setting_number="broken")])
def test_an_unclear_answer_changes_nothing(env, llm):
    before = [value(env, s.key) for s in settings_chat.changeable()]
    r = settings_chat.answer(env[0], llm, env[1], "make it nicer", now=NOW, model_ready=True)
    assert r.offer is None and r.summary_text
    assert [value(env, s.key) for s in settings_chat.changeable()] == before


def test_files_addresses_and_secrets_are_not_offered_to_the_model():
    keys = {s.key for s in settings_chat.changeable()}
    assert not keys & {"llm_base_url", "llama_server_bin", "llm_model_file", "chrome_path", "outlook_send_account", "ocr_base_url"}
    assert not [k for k in keys if settings_edit.is_secret_name(k)]


def test_the_router_only_says_that_it_is_about_a_setting():
    parsed = FlatIntentCall(intent="app_setting").to_envelope("stop bugging me at night").parsed
    assert parsed.text == "stop bugging me at night" and tier_for_intent(parsed) == IntentTier.T1_STATE


def test_help_is_the_fixed_text_and_never_a_guess():
    assert app_guide.answer(FakeLLM(numbers=[1]), "how do I add my google calendar") == app_guide.GUIDE[0][1]
    assert app_guide.answer(FakeLLM(numbers=[1]), "點樣加日曆") == app_guide.GUIDE[0][2]
    assert app_guide.answer(FakeLLM(numbers=[0, 77]), "how do I fly") is None
    assert app_guide.answer(FakeLLM(numbers="x"), "how do I fly") is None
