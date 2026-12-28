"""Offline tests for STEP 5: make_examples --send (fake teacher), variety <=2%, scenario split, fingerprint, samples [Simulated]."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from training.adaption_client import DEFAULT_MODEL, FALLBACK_MODEL, CreditLedger
from training.make_examples import (
    SkeletonVarietyError,
    check_manifest_fingerprint,
    check_skeleton_variety,
    main as make_examples_main,
    run_teacher_send,
    split_train_dev_by_scenario,
    write_expert_dataset,
    write_sample_examples_md,
)


def test_cli_send_and_dry_run_mutually_exclusive():
    with pytest.raises(SystemExit) as exc:
        make_examples_main(["--expert", "apps", "--dry-run", "--send"])
    assert exc.value.code != 0


def test_skeleton_variety_guard_refuses_repetitive_dataset(tmp_path: Path):
    # 60 identical-skeleton rows -> 100% > 2% -> must refuse
    rep = [
        {
            "id": f"r_{i}",
            "expert": "apps",
            "builder": "b1",
            "seed": i,
            "messages": [{"role": "user", "content": f"Check item {i} for Winnie on Tuesday"}],
            "assistant": "shiftcal",
            "label": "simulated",
        }
        for i in range(60)
    ]
    with pytest.raises(SkeletonVarietyError):
        check_skeleton_variety(rep, enforce=True)
    with pytest.raises(SkeletonVarietyError):
        write_expert_dataset("apps", rep, out_root=tmp_path, check_overlap=False, enforce_variety=True)


def test_train_dev_split_by_builder_and_seed_no_leakage():
    rows: list[dict[str, Any]] = []
    for s in range(20):
        # 2 turns sharing the same (builder, seed)
        for t in (1, 2):
            rows.append(
                {
                    "id": f"sc_{s}_t{t}",
                    "family_group": "a-c" if s < 10 else "o-r",
                    "builder": f"b_{s % 4}",
                    "seed": 100 + s,
                    "messages": [{"role": "user", "content": f"unique prompt {s} turn {t}"}],
                    "assistant": f"reply {s} {t}",
                    "label": "simulated",
                }
            )
    train_rows, dev_rows = split_train_dev_by_scenario(rows, dev_ratio=0.2)
    assert len(train_rows) > 0 and len(dev_rows) > 0
    train_keys = {(r["builder"], r["seed"]) for r in train_rows}
    dev_keys = {(r["builder"], r["seed"]) for r in dev_rows}
    assert train_keys.isdisjoint(dev_keys)


def test_send_path_with_fake_teacher_retries_fallback_resume_and_budget(tmp_path: Path):
    examples = [
        {
            "id": f"ex_{i}",
            "expert": "chat",
            "step": "chat_group",
            "builder": f"b_{i}",
            "seed": i,
            "messages": [
                {"role": "system", "content": "Pick group."},
                {"role": "user", "content": f"Message {i}"},
            ],
            "assistant": '{"group_number": 1}',
            "label": "simulated",
        }
        for i in range(5)
    ]

    calls: list[tuple[str, str]] = []

    class _FakeTeacher:
        async def complete_with_model(self, *, model: str, instructions: str, user_input: str, max_output_tokens: int):
            calls.append((model, user_input))
            ledger.record(model, 500, 100)
            # ex_0: succeeds on attempt 1 (DEFAULT_MODEL)
            if "Message 0" in user_input:
                return '{"group_number": 1}', {"input_tokens": 500, "output_tokens": 100}
            # ex_1: fails JSON on attempt 1, succeeds on attempt 2 (FALLBACK_MODEL)
            if "Message 1" in user_input:
                if model == DEFAULT_MODEL:
                    return "not json", {"input_tokens": 500, "output_tokens": 100}
                return '{"group_number": 2}', {"input_tokens": 500, "output_tokens": 100}
            # ex_2: fails both attempts -> refused with reason
            if "Message 2" in user_input:
                return "bad json", {"input_tokens": 500, "output_tokens": 100}
            return '{"group_number": 3}', {"input_tokens": 500, "output_tokens": 100}

    ledger = CreditLedger(tmp_path / "ledger.json", max_credits=10.0)
    out_dir = tmp_path / "chat"
    res1 = asyncio.run(
        run_teacher_send("chat", examples[:3], teacher=_FakeTeacher(), ledger=ledger, out_dir=out_dir, concurrency=2, resume=False)
    )
    assert res1["kept_count"] == 2
    assert res1["refused_count"] == 1
    assert res1["refused_reasons"]["invalid_json"] == 1
    assert any(r["teacher_model"] == FALLBACK_MODEL and r["teacher_attempt"] == 2 for r in res1["kept"])

    # Resume with all 5 examples: ex_0 and ex_1 skipped from checkpoint, ex_3 & ex_4 added
    calls.clear()
    res2 = asyncio.run(
        run_teacher_send("chat", examples, teacher=_FakeTeacher(), ledger=ledger, out_dir=out_dir, concurrency=2, resume=True)
    )
    assert res2["kept_count"] == 4
    assert not any("Message 0" in u for _, u in calls)

    # Budget stop test
    tight_ledger = CreditLedger(tmp_path / "tight.json", max_credits=0.00001)
    res_stop = asyncio.run(
        run_teacher_send("chat", examples, teacher=_FakeTeacher(), ledger=tight_ledger, out_dir=tmp_path / "chat2", concurrency=1)
    )
    assert res_stop["stopped_for_budget"] is True
    assert res_stop["kept_count"] == 0


def test_fingerprint_mismatch_stops_and_names_changed_step(tmp_path: Path):
    out_dir = tmp_path / "apps"
    out_dir.mkdir(parents=True)
    (out_dir / "manifest.json").write_text(
        json.dumps({"fingerprints": {"app_choice": "stale-hash-000"}}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="app_choice"):
        check_manifest_fingerprint(out_dir)


def test_write_sample_examples_md(tmp_path: Path):
    ds = {
        "apps": [
            {"id": f"a_{i}", "family_group": "app_choice", "builder": "b", "seed": i, "messages": [], "assistant": "none"}
            for i in range(5)
        ]
    }
    p = write_sample_examples_md(ds, out_path=tmp_path / "sample_examples.md", per_family=3)
    assert p.exists()
    txt = p.read_text(encoding="utf-8")
    assert "app_choice" in txt and "showing 3" in txt
