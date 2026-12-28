"""Offline tests for PART 3: app_choice builders, agent/apps data makers, Adaption client, and snapshot [Simulated]."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from secretary.agent_loop import app_choice
from training.adaption_client import BudgetExceededError, CreditLedger, estimate_cost_usd
from training.make_examples import estimate_dry_run, write_expert_dataset
from training.scenarios.agent import (
    AGENT_FAMILY_SHARES,
    build_agent_examples,
    build_apps_examples,
    validate_short_planner_reply,
)


def _strip_untrusted_hex(text: str) -> str:
    return re.sub(r"UNTRUSTED-[0-9a-f]+", "UNTRUSTED-HEX", text)


def test_app_choice_builders_match_live_sent_messages():
    captured: list[dict[str, Any]] = []

    class _FakeLLM:
        def short_reply(self, *, messages, step, begin, max_tokens):
            captured.append({"messages": messages, "step": step, "begin": begin, "max_tokens": max_tokens})
            return ("chatterbox", 0.99) if step == "app_choice" else ("nothing", 0.99)

    app_choice._last = None
    req = "Tell Winnie the aircon service moved to Thursday"
    allowed = ["chatterbox", "billbook"]
    lines = {"chatterbox": "messages with colleagues", "billbook": "bills log"}
    got = app_choice.apps_needed(req, allowed, _FakeLLM(), lines)
    assert got == ("chatterbox",)
    built = app_choice.build_apps_needed_messages(req, allowed, lines)
    assert len(captured[0]["messages"]) == len(built)
    for m1, m2 in zip(captured[0]["messages"], built, strict=True):
        assert m1["role"] == m2["role"]
        assert _strip_untrusted_hex(m1["content"]) == _strip_untrusted_hex(m2["content"])

    captured.clear()
    app_choice.missing_part(req, "sent in chatterbox: moved to Thursday", _FakeLLM())
    built_m = app_choice.build_missing_part_messages(req, "sent in chatterbox: moved to Thursday")
    assert len(captured[0]["messages"]) == len(built_m)
    for m1, m2 in zip(captured[0]["messages"], built_m, strict=True):
        assert m1["role"] == m2["role"]
        assert _strip_untrusted_hex(m1["content"]) == _strip_untrusted_hex(m2["content"])


def test_validate_short_planner_reply_enforces_short_form():
    # Valid short click
    ok, _ = validate_short_planner_reply({"tool": "click", "args": {"n": 4}, "reason": "Select study group chat"})
    assert ok is True
    # Forbidden FILLED_BY_CODE field on click
    ok, err = validate_short_planner_reply({"tool": "click", "args": {"n": 4, "snapshot_hash": "abc"}, "reason": "Click"})
    assert ok is False and "FILLED_BY_CODE" in err
    # Reason >= 8 words
    ok, err = validate_short_planner_reply({"tool": "click", "args": {"n": 4}, "reason": "one two three four five six seven eight"})
    assert ok is False and "under 8 words" in err
    # FinishCall form (no reason, no sources, no note)
    ok, _ = validate_short_planner_reply(
        {"tool": "finish", "args": {"answer": "Room A101.", "evidence": [{"requirement": "room", "step": 1}]}},
        finish_form=True,
    )
    assert ok is True
    ok, _ = validate_short_planner_reply(
        {"tool": "finish", "args": {"answer": "Room A101.", "evidence": [{"requirement": "room", "step": 1}]}, "reason": "Done"},
        finish_form=True,
    )
    assert ok is False
    # seen_by_code finish: answer-only
    ok, _ = validate_short_planner_reply({"tool": "finish", "args": {"answer": "Added note in JotPad."}}, seen_by_code=True)
    assert ok is True


def test_agent_and_apps_makers_dry_run_and_write(tmp_path: Path):
    apps = build_apps_examples(count=60)
    assert len(apps) == 60
    assert any(x["step"] == "app_choice" and x["target"] == "none" for x in apps)
    assert any(x["step"] == "app_missing" and x["target"] == "nothing" for x in apps)

    agent = build_agent_examples(count=100)
    assert len(agent) == 100
    # Priority order: first examples come from o-r
    assert agent[0]["family_group"] == "o-r"
    groups_present = {x["family_group"] for x in agent}
    assert groups_present == {g for g, _ in AGENT_FAMILY_SHARES}

    est = estimate_dry_run("agent", agent)
    assert est["count"] == 100 and est["input_tokens"] > 0 and est["est_usd_default"] > 0

    manifest = write_expert_dataset("apps", apps, out_root=tmp_path, check_overlap=True)
    assert manifest["total_kept"] == 60
    assert (tmp_path / "apps" / "train.jsonl").exists()
    assert (tmp_path / "apps" / "dev.jsonl").exists()


def test_credit_ledger_enforces_max_credits(tmp_path: Path):
    ledger = CreditLedger(tmp_path / "ledger.json", max_credits=1.0)
    ledger.record("deepseek-v4.1-flash-1017", 1_000_000, 100_000)
    assert ledger.spent == pytest.approx(estimate_cost_usd("deepseek-v4.1-flash-1017", 1_000_000, 100_000))
    with pytest.raises(BudgetExceededError):
        ledger.check_budget(0.90)
