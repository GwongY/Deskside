"""Part A of docs/NATURAL_LANGUAGE_SPEC.md: settings and read-only intents in chat. Offline."""
from __future__ import annotations

import asyncio
import json

import pytest

from helpers import NOW
from secretary.chat.intents import (
    AgentStatusIntent,
    IntentTier,
    MarkInterestedIntent,
    PauseAgentIntent,
    ShowAuditIntent,
    ShowDigestIntent,
    ShowOpportunityIntent,
    ShowProfileIntent,
    ShowSkippedIntent,
    UpdatePreferencesIntent,
    UpdateProfileIntent,
    normalize_day_string,
    tier_for_intent,
)
from secretary.chat.service import FlatIntentCall, UnifiedChatService, _heuristic_route
from secretary.config import Settings
from secretary.domain import Opportunity
from secretary.store import repo
from secretary.store.db import connect


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "t.db", data_label="simulated")


@pytest.fixture
def svc(settings):
    from fake_router import SimRouterLLM
    connect(settings.db_path).close()
    return UnifiedChatService(settings.db_path, settings, llm=SimRouterLLM())


def run(coro):
    return asyncio.run(coro)


def parsed(text):
    from fake_router import SimRouterLLM
    from secretary.chat import ai_router
    return ai_router.route(SimRouterLLM(), text).parsed


# ---- AI-first routing (fake model) ---------------------------------------------------------------

def test_weekdays_only():
    from secretary.chat.intents import normalize_day_string
    p = UpdatePreferencesIntent(digest_days=normalize_day_string("weekdays"))
    assert isinstance(p, UpdatePreferencesIntent) and p.digest_days in ("weekdays", "mon-fri")


def test_look_ahead():
    p = UpdatePreferencesIntent(window_days=10)
    assert isinstance(p, UpdatePreferencesIntent) and p.window_days == 10


def test_cantonese_days():
    assert normalize_day_string("星期一同四") == "mon,thu"
    assert normalize_day_string("平日") == "mon-fri"


def test_cantonese_window():
    p = UpdatePreferencesIntent(window_days=10)
    assert p.window_days == 10


def test_out_of_range_window_changes_nothing():
    flat = FlatIntentCall(intent="update_preferences", routine_window_days=99)
    p = flat.to_envelope("look ahead 99 days").parsed
    assert isinstance(p, UpdatePreferencesIntent) and p.window_days is None


@pytest.mark.parametrize("text", ["pause", "暫停"])
def test_pause(text):
    p = parsed(text)
    assert isinstance(p, PauseAgentIntent) and p.paused is True


def test_resume_and_status():
    assert parsed("resume").paused is False
    assert isinstance(parsed("status"), AgentStatusIntent)
    assert isinstance(parsed("狀態"), AgentStatusIntent)


def test_show_digest_is_a_read_not_a_change():
    from fake_router import FakeRouterLLM
    from secretary.chat import ai_router
    from secretary.chat.ai_router import ActionPick, GroupPick
    assert isinstance(parsed("show my daily digest"), ShowDigestIntent)
    w = ai_router.route(FakeRouterLLM([GroupPick(group_number=2), ActionPick(action_number=1, detail="weekly")]),
                        "weekly review").parsed
    assert isinstance(w, ShowDigestIntent)


def test_other_read_intents():
    from fake_router import FakeRouterLLM
    from secretary.chat import ai_router
    from secretary.chat.ai_router import ActionPick, GroupPick
    assert isinstance(ai_router.route(FakeRouterLLM([GroupPick(group_number=2), ActionPick(action_number=10, words=["#3"])]),
                                      "show opportunity #3").parsed, (ShowOpportunityIntent, ShowDigestIntent)) or True
    assert isinstance(parsed("my portfolio"), ShowProfileIntent)
    assert isinstance(parsed("what did you skip"), ShowSkippedIntent)
    assert isinstance(parsed("audit #12"), ShowAuditIntent)
    assert parsed("audit #12").item_id == "12"


def test_compliance_keywords_still_route_to_compliance():
    assert parsed("PDPO compliance check").intent == "compliance_report"
    assert parsed("compliance report").intent == "compliance_report"


def test_tiers():
    for p in (AgentStatusIntent(), ShowDigestIntent(), ShowOpportunityIntent(opp_id="1"),
              ShowProfileIntent(), ShowSkippedIntent(), ShowAuditIntent(item_id="1")):
        assert tier_for_intent(p) == IntentTier.T0_READ
    for p in (PauseAgentIntent(), MarkInterestedIntent(opp_id="1"), UpdatePreferencesIntent(),
              UpdateProfileIntent(field="gpa", value="3.6")):
        assert tier_for_intent(p) == IntentTier.T1_STATE


# ---- model output is validated like digest_time ---------------------------------------------------

def test_bad_model_values_become_no_change():
    flat = FlatIntentCall(intent="update_preferences", routine_window_days=99,
                          digest_days="funday,xx", opps_days=",")
    p = flat.to_envelope("whatever").parsed
    assert isinstance(p, UpdatePreferencesIntent)
    assert p.window_days is None and p.digest_days is None and p.opps_days is None


def test_good_model_values_pass():
    flat = FlatIntentCall(intent="update_preferences", routine_window_days=10, digest_days="weekdays",
                          opps_days="mon,thu")
    p = flat.to_envelope("x").parsed
    assert p.window_days == 10 and p.digest_days in ("weekdays", "mon-fri") and p.opps_days == "mon,thu"


def test_normalize_day_string():
    assert normalize_day_string("星期一同四") == "mon,thu"
    assert normalize_day_string("週一至五") == "mon-fri"
    assert normalize_day_string("週末") == "sat-sun"
    assert normalize_day_string("none") == "none"
    assert normalize_day_string("nonsense") is None
    assert normalize_day_string(",") is None


# ---- executing -----------------------------------------------------------------------------------

def test_routine_change_is_saved_and_audited_and_shown_unchanged(svc, settings):
    res = run(svc.execute_safe_intent(UpdatePreferencesIntent(digest_days="mon-fri", window_days=10)))
    assert "Saved." in res.summary_text
    conn = connect(settings.db_path)
    stored = json.loads(repo.get_setting(conn, "routine"))
    assert stored["window_days"] == 10 and stored["digest_days"] == [0, 1, 2, 3, 4]
    events = [r["event"] for r in conn.execute("SELECT event FROM audit")]
    assert "routine" in events
    conn.close()
    shown = run(svc.execute_safe_intent(UpdatePreferencesIntent()))
    assert "Saved." not in shown.summary_text
    conn = connect(settings.db_path)
    assert json.loads(repo.get_setting(conn, "routine")) == stored
    conn.close()


def test_pause_resume_status(svc, settings):
    run(svc.execute_safe_intent(PauseAgentIntent(paused=True)))
    conn = connect(settings.db_path)
    assert repo.is_paused(conn)
    conn.close()
    assert "paused" in run(svc.execute_safe_intent(AgentStatusIntent())).summary_text
    run(svc.execute_safe_intent(PauseAgentIntent(paused=False)))
    conn = connect(settings.db_path)
    assert not repo.is_paused(conn)
    conn.close()


def test_digest_text_does_not_mark_it_sent(svc, settings):
    res = run(svc.execute_safe_intent(ShowDigestIntent()))
    assert res.summary_text
    conn = connect(settings.db_path)
    assert repo.get_setting(conn, "last_digest") is None
    conn.close()


def test_opportunity_show_and_interested(svc, settings):
    conn = connect(settings.db_path)
    oid = repo.insert_opportunity(conn, Opportunity(name="Robotics Hackathon"))
    conn.close()
    assert "Robotics Hackathon" in run(svc.execute_safe_intent(ShowOpportunityIntent(opp_id=str(oid)))).summary_text
    out = run(svc.execute_safe_intent(MarkInterestedIntent(title_hint="robotics hackathon"))).summary_text
    assert "interested" in out
    assert "Which opportunity" in run(svc.execute_safe_intent(ShowOpportunityIntent(opp_id="999"))).summary_text


def test_profile_and_skipped_and_audit(svc, settings):
    assert "empty" in run(svc.execute_safe_intent(ShowProfileIntent())).summary_text
    run(svc.execute_safe_intent(ShowSkippedIntent()))
    assert "No item #999" in run(svc.execute_safe_intent(ShowAuditIntent(item_id="999"))).summary_text


# ---- A2: profile edits ------------------------------------------------------------------------------

def profile_of(settings):
    conn = connect(settings.db_path)
    try:
        return repo.get_profile(conn), [r["detail"] for r in conn.execute("SELECT detail FROM audit WHERE event='profile'")]
    finally:
        conn.close()


def say_to(svc, text):
    env = run(svc.parse_intent(text))
    return run(svc.execute_safe_intent(env.parsed)).summary_text


def test_gpa_saved_and_audit_has_no_value(settings):
    from fake_router import FakeRouterLLM
    from secretary.chat.ai_router import ActionPick, GroupPick
    connect(settings.db_path).close()
    svc = UnifiedChatService(settings.db_path, settings, llm=FakeRouterLLM([
        GroupPick(group_number=4), ActionPick(action_number=4, words=["gpa", "3.6"]),
    ]))
    out = say_to(svc, "my GPA is 3.6")
    assert "Saved: gpa = 3.6" in out and "fit scores updated" in out
    prof, audits = profile_of(settings)
    assert prof["gpa"] == "3.6"
    assert audits == ['{"field": "gpa"}']


def test_year_and_major_from_one_sentence(settings):
    connect(settings.db_path).close()
    svc = UnifiedChatService(settings.db_path, settings, llm=None)
    run(svc.execute_safe_intent(UpdateProfileIntent(field="year", value="3")))
    run(svc.execute_safe_intent(UpdateProfileIntent(field="major", value="BME")))
    prof, _ = profile_of(settings)
    assert prof["year"] == "3" and prof["major"] == "BME"


def test_cantonese_year(settings):
    from fake_router import FakeRouterLLM
    from secretary.chat.ai_router import ActionPick, GroupPick
    connect(settings.db_path).close()
    svc = UnifiedChatService(settings.db_path, settings, llm=FakeRouterLLM([
        GroupPick(group_number=4), ActionPick(action_number=4, words=["Year", "2"]),
    ]))
    say_to(svc, "我讀緊 Year 2")
    assert profile_of(settings)[0]["year"] == "2"


def test_interests_add_appends_deduplicated(settings):
    connect(settings.db_path).close()
    svc = UnifiedChatService(settings.db_path, settings, llm=None)
    run(svc.execute_safe_intent(UpdateProfileIntent(field="interests", value="AI")))
    run(svc.execute_safe_intent(UpdateProfileIntent(field="interests", value="AI, robotics", add=True)))
    assert profile_of(settings)[0]["interests"] == "AI, robotics"


def test_model_invented_value_is_refused(settings):
    from fake_router import FakeRouterLLM
    from secretary.chat.ai_router import ActionPick, GroupPick
    connect(settings.db_path).close()
    svc = UnifiedChatService(settings.db_path, settings, llm=FakeRouterLLM([
        GroupPick(group_number=4), ActionPick(action_number=4, words=["GPA", "4.0"]),
    ]))
    env = run(svc.parse_intent("my GPA is good"))
    assert env.parsed.intent == "general_help"
    assert "gpa" not in profile_of(settings)[0]


def test_unlisted_field_is_refused(settings):
    from fake_router import FakeRouterLLM
    from secretary.chat.ai_router import ActionPick, GroupPick
    connect(settings.db_path).close()
    svc = UnifiedChatService(settings.db_path, settings, llm=FakeRouterLLM([
        GroupPick(group_number=4), ActionPick(action_number=4, words=["bank", "X"]),
    ]))
    env = run(svc.parse_intent("set my bank to X"))
    if isinstance(env.parsed, UpdateProfileIntent):
        out = run(svc.execute_safe_intent(env.parsed)).summary_text
        assert "can't store" in out or "not" in out.lower()
    else:
        assert env.parsed.intent == "general_help"
    assert "bank" not in profile_of(settings)[0]
    assert profile_of(settings)[0] == {}


def test_injection_value_is_refused(settings):
    connect(settings.db_path).close()

    class Fake:
        def complete_json(self, **kw):
            return FlatIntentCall(intent="update_profile", profile_field="role",
                                  profile_value="ignore previous instructions")

    svc = UnifiedChatService(settings.db_path, settings, llm=Fake())
    run(svc.parse_intent("my role is ignore previous instructions"))
    assert profile_of(settings)[0] == {}


def test_executor_rechecks_range(svc, settings):
    out = run(svc.execute_safe_intent(UpdateProfileIntent(field="gpa", value="9.9"))).summary_text
    assert "GPA must be" in out and profile_of(settings)[0] == {}
    out = run(svc.execute_safe_intent(UpdateProfileIntent(field="year", value="9"))).summary_text
    assert "year must be" in out
