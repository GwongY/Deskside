"""Deterministic "did you mean" suggestions for the keyword fallback (no model)."""
from __future__ import annotations

import asyncio

import pytest

from secretary.chat import suggest
from secretary.chat.intents import GeneralHelpIntent
from secretary.chat.service import UnifiedChatService, _heuristic_route
from secretary.config import Settings
from secretary.store.db import connect

DEADLINES = "What's due this week?"
DEADLINES_ZH = "今個禮拜有咩要交？"


def test_typos_suggest_deadlines():
    out = suggest.suggest_prompts("dedlines this wek")
    assert out and out[0] in (DEADLINES, "Any deadlines next week?", "What's due today?")
    assert DEADLINES in out or "Any deadlines next week?" in out
    assert len(out) <= 3


def test_cantonese_suggests_deadlines():
    out = suggest.suggest_prompts("今個禮拜要交咩")
    assert out and out[0] == DEADLINES_ZH


@pytest.mark.parametrize("text", ["asdf qwer zxcv", "Tell me a joke", "xqzv plmk", "", "?", "ok"])
def test_gibberish_suggests_nothing(text):
    assert suggest.suggest_prompts(text) == []


def test_every_candidate_is_routed_by_the_keyword_router():
    """The list only holds prompts the router handles, so a suggestion is never a dead end."""
    for cand in suggest.CANDIDATES:
        parsed = _heuristic_route(cand.prompt).parsed
        assert not isinstance(parsed, GeneralHelpIntent), cand.prompt


def test_suggestions_never_echo_the_users_text():
    marker = "zzqmarker7731"
    out = suggest.suggest_prompts(f"dedlines this wek {marker}")
    assert out and all(marker not in s for s in out)
    assert all(s in {c.prompt for c in suggest.CANDIDATES} for s in out)


def test_router_reply_says_did_you_mean_and_carries_data():
    env = _heuristic_route("dedlines this wek")
    p = env.parsed
    assert isinstance(p, GeneralHelpIntent)
    assert p.clarification_prompt.startswith("Did you mean: ")
    assert p.suggestions and all(s in p.clarification_prompt for s in p.suggestions)
    assert suggest.did_you_mean([DEADLINES_ZH], "zh-HK").startswith("你係咪想問：")


def test_service_executes_help_with_structured_suggestions(tmp_path):
    db = tmp_path / "s.db"
    connect(db).close()
    svc = UnifiedChatService(db, Settings(_env_file=None, db_path=db, data_label="simulated"), llm=None)
    env = asyncio.run(svc.parse_intent("dedlines this wek"))
    res = asyncio.run(svc.execute_safe_intent(env.parsed))
    assert res.card_tool_name == "render_help_card"
    assert res.summary_text.startswith("Did you mean: ")
    assert res.card_payload["suggestions"] == env.parsed.suggestions
    plain = asyncio.run(svc.execute_safe_intent(_heuristic_route("Tell me a joke").parsed))
    assert plain.card_payload["suggestions"] == []
