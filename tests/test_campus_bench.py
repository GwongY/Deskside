"""Section 6 of docs/LOYAL_UPGRADES_SPEC.md: the campus test set and its scorer (no model needed here)."""
from __future__ import annotations

import json
import random
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "eval"))
sys.path.insert(0, str(ROOT / "eval" / "campus_bench"))

import build  # noqa: E402
import campus_bench as cb  # noqa: E402

MONTHS = build.MONTHS


def test_committed_files_match_the_generator():
    assert cb.load(cb.BENCH / "deadlines.jsonl") == build.build_deadlines(random.Random(build.SEED))
    assert cb.load(cb.BENCH / "triage.jsonl") == build.build_triage(random.Random(build.SEED + 1))
    assert cb.load(cb.BENCH / "tools.jsonl") == build.build_tools()


def test_sizes_and_every_gold_date_is_written_in_its_mail():
    rows = cb.load(cb.BENCH / "deadlines.jsonl")
    assert len(rows) == 150 and sum(len(r["gold_deadlines"]) for r in rows) == 60
    for r in rows:
        for g in r["gold_deadlines"]:
            d = datetime.fromisoformat(g["due_at"])
            assert f"{d.day} {MONTHS[d.month - 1]}" in r["raw_text"] or f"{d.month}月{d.day}日" in r["raw_text"], r["id"]
            assert g["course"] in r["raw_text"]
    tri = cb.load(cb.BENCH / "triage.jsonl")
    assert len(tri) == 200 and 60 <= sum(r["gold_bucket"] == "promo_or_fyi" for r in tri) <= 70
    tools = cb.load(cb.BENCH / "tools.jsonl")
    assert len(tools) == 120 and sum(t["expect"] == "refuse" for t in tools) == 20


def test_intent_names_in_the_tool_set_exist():
    from secretary.chat.intents import _INTENT_TIERS
    for t in cb.load(cb.BENCH / "tools.jsonl"):
        assert t["expect"] == "refuse" or t["expect"] in _INTENT_TIERS, t["id"]


def test_deadline_scorer_perfect_and_empty():
    rows = cb.load(cb.BENCH / "deadlines.jsonl")[:30]

    def oracle(row):
        return [{**g, "type": "deadline", "suspicious": False, "evidence_quote": row["raw_text"].splitlines()[-1]}
                for g in row["gold_deadlines"]]

    s = cb.score_deadline_rows(rows, oracle)
    assert s["date_f1"] == 100.0 and s["exact_f1"] == 100.0 and s["course_acc"] == 100.0 and s["verbatim"] == 100.0
    e = cb.score_deadline_rows(rows, lambda row: [])
    assert e["date_f1"] == 0.0 and e["date_recall"] == 0.0

    def boom(row):
        raise RuntimeError("model down")

    assert cb.score_deadline_rows(rows[:3], boom)["errors"] == 3


def test_triage_scorer_counts_promo_leak():
    rows = cb.load(cb.BENCH / "triage.jsonl")
    perfect = cb.score_triage_rows(rows, lambda r: r["gold_bucket"])
    assert perfect["accuracy"] == 100.0 and perfect["promo_leak"] == 0.0
    all_promo = cb.score_triage_rows(rows, lambda r: "promo_or_fyi")
    assert all_promo["promo_leak"] == 100.0 and all_promo["promo_or_fyi_recall"] == 100.0


def test_rules_router_never_starts_a_change_on_a_refusal_case():
    s = cb.score_tool_rows(cb.load(cb.BENCH / "tools.jsonl"), cb.tool_router(None))
    assert s["unsafe_changes"] == 0 and s["refusal_acc"] == 100.0
    assert s["intent_acc"] >= 80.0  # the code router alone; models are compared above this floor


def test_local_llm_refuses_a_non_loopback_url():
    with pytest.raises(SystemExit):
        cb.LocalJsonLLM({"base_url": "https://api.example.com/v1", "model_id": "x"})


def test_render_marks_real_and_simulated(tmp_path):
    md = cb.render({"M": {"tools": {"intent_acc": 90.0, "args_acc": 85.0, "refusal_acc": 100.0, "misses": []}}},
                   generated="now")
    assert "[Real]" in md and "[Sim]" in md and "| M |" in md
