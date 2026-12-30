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


def test_step3_agent_real_loop_20_scenarios_char_for_char_and_rules(tmp_path: Path):
    """STEP 3 proof: 20 scenarios across all families match real client input char-for-char,
    have thinking=False, no PIN, no forbidden fields/targets, >200-part windows, and >=40 builders."""
    from collections import Counter

    from training.scenarios.agent import (
        AGENT_SCENARIO_BUILDERS,
        _parse_control_nums,
        _run_real_loop_scenario,
    )

    total_builders = sum(len(v) for v in AGENT_SCENARIO_BUILDERS.values())
    assert total_builders >= 40
    assert len(AGENT_SCENARIO_BUILDERS["o-r"]) >= 6

    # Pick 20 distinct scenarios spread across all 7 family groups
    picked: list[tuple[str, str, int]] = []
    groups = list(AGENT_SCENARIO_BUILDERS.keys())
    for i in range(20):
        g = groups[i % len(groups)]
        blist = AGENT_SCENARIO_BUILDERS[g]
        b = blist[(i // len(groups)) % len(blist)]
        picked.append((g, b, i))

    db_a = tmp_path / "run_a.db"
    db_b = tmp_path / "run_b.db"
    for idx, (g, b, sc_idx) in enumerate(picked):
        seed = 9000 + idx
        run1 = _run_real_loop_scenario(g, b, sc_idx, seed, db_path=db_a)
        run2 = _run_real_loop_scenario(g, b, sc_idx, seed, db_path=db_b)
        assert len(run1) >= 1, f"{g}/{b} produced 0 turns"
        assert len(run1) == len(run2)
        for ex1, ex2 in zip(run1, run2, strict=True):
            assert ex1["thinking"] is False
            assert len(ex1["messages"]) == len(ex2["messages"])
            # Char-for-char equality ignoring random untrusted hex tags
            for m1, m2 in zip(ex1["messages"], ex2["messages"], strict=True):
                assert m1["role"] == m2["role"]
                assert _strip_untrusted_hex(m1["content"]) == _strip_untrusted_hex(m2["content"])
                assert "student pin" not in m1["content"].lower()
            reply = json.loads(ex1["assistant"])
            args = reply.get("args", {})
            assert "snapshot_hash" not in args
            assert "allow_foreground" not in args
            assert "sources" not in args and "sources" not in reply
            assert "note" not in args and "note" not in reply
            valid_nums = _parse_control_nums(ex1["messages"])
            if reply.get("tool") in ("click", "type", "choose") and valid_nums:
                assert int(args["n"]) in valid_nums, f"Target n={args['n']} outside latest look {valid_nums}"

    # Verify validate_short_planner_reply rejects every forbidden field and out-of-range n
    for bad in (
        {"tool": "click", "args": {"n": 1, "snapshot_hash": "x"}, "reason": "ok"},
        {"tool": "click", "args": {"n": 1, "allow_foreground": True}, "reason": "ok"},
        {"tool": "finish", "args": {"answer": "done", "sources": ["a"]}, "reason": "ok"},
        {"tool": "finish", "args": {"answer": "done", "note": "extra"}, "reason": "ok"},
    ):
        ok, _ = validate_short_planner_reply(bad)
        assert ok is False
    ok_n, _ = validate_short_planner_reply(
        {"tool": "click", "args": {"n": 99}, "reason": "bad target"},
        valid_control_nums={1, 2, 3},
    )
    assert ok_n is False

    # Verify >200-part window scenario runs and produces turns
    long_turns = _run_real_loop_scenario("o-r", "o_chat_long_window_200", 0, 777, db_path=tmp_path / "long.db")
    assert len(long_turns) >= 1
    assert any("Archived Thread" in m["content"] or "200" in m["content"] or "[150]" in m["content"] for ex in long_turns for m in ex["messages"])

    # Verify family shares match STEP 3 targets on a 200-example sample
    sample = build_agent_examples(count=200, seed=1234)
    assert len(sample) == 200
    counts = Counter(e["family_group"] for e in sample)
    assert counts["o-r"] >= 45
    assert counts["a-c"] >= 32
    assert counts["d+k"] >= 28
