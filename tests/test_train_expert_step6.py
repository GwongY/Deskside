"""Offline tests for STEP 6: train_expert.py, experts_nanbeige.json, scnet_experts.sh [Simulated]."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from training.train_expert import (
    IGNORE,
    CardHoursLedger,
    batch_by_length,
    check_gguf_num_loops,
    compute_adapter_checksums,
    encode,
    encode_dataset,
    estimate_speed_and_cost,
    get_llama_cpp_tag,
    load_config,
    normalize_messages,
    render_pair,
    verify_dataset_fingerprints,
)

ROOT = Path(__file__).resolve().parent.parent


class _FakeTokenizer:
    """Small deterministic fake tokenizer mirroring llama-server's chat template with thinking off."""

    pad_token_id = 0

    def apply_chat_template(
        self,
        messages: list[dict[str, str]],
        *,
        add_generation_prompt: bool = False,
        tokenize: bool = False,
        enable_thinking: bool = False,
    ) -> str:
        assert tokenize is False
        assert enable_thinking is False
        parts: list[str] = []
        for m in messages:
            parts.append(f"<|{m['role']}|>\n{m['content']}<|end|>\n")
        if add_generation_prompt:
            parts.append("<|assistant|>\n")
        return "".join(parts)

    def __call__(self, text: str, *, add_special_tokens: bool = False) -> dict[str, list[int]]:
        assert add_special_tokens is False
        return {"input_ids": [ord(c) % 250 + 1 for c in text]}


def test_step6_hyperparams_and_llama_cpp_tag():
    ag = load_config("agent")
    assert (ag["lora_rank"], ag["lora_alpha"], ag["learning_rate"], ag["epochs"], ag["max_len"]) == (16, 32, 2e-4, 2, 12288)
    ap = load_config("apps")
    assert (ap["lora_rank"], ap["lora_alpha"], ap["learning_rate"], ap["epochs"], ap["max_len"]) == (8, 16, 1e-4, 3, 4096)
    ml = load_config("mail")
    assert (ml["lora_rank"], ml["lora_alpha"], ml["learning_rate"], ml["epochs"], ml["max_len"]) == (16, 32, 1e-4, 2, 4096)
    ch = load_config("chat")
    assert (ch["lora_rank"], ch["lora_alpha"], ch["learning_rate"], ch["epochs"]) == (16, 32, 1e-4, 2)
    assert ch["max_len"] >= 2048

    assert get_llama_cpp_tag() == "b13435"
    sh = (ROOT / "training" / "scnet_experts.sh").read_text(encoding="utf-8")
    assert "b13098" not in sh
    assert "b13435" in sh
    assert "num_loops" in sh


def test_render_pair_multi_turn_and_apps_begin_masking():
    tok = _FakeTokenizer()
    # Multi-turn agent conversation
    multi = [
        {"role": "system", "content": "You are a planner."},
        {"role": "user", "content": "Check room."},
        {"role": "assistant", "content": '{"tool":"look","args":{},"reason":"check"}'},
        {"role": "user", "content": "Room is A101."},
        {"role": "assistant", "content": '{"tool":"finish","args":{"answer":"A101"}}'},
    ]
    prompt, comp = render_pair(tok, multi)
    assert prompt.endswith("<|assistant|>\n")
    assert comp == '{"tool":"finish","args":{"answer":"A101"}}<|end|>\n'
    enc = encode(tok, multi, max_len=2000)
    assert enc is not None
    # Loss is on completion only
    p_len = len(tok(prompt, add_special_tokens=False)["input_ids"])
    assert all(x == IGNORE for x in enc["labels"][:p_len])
    assert all(x != IGNORE for x in enc["labels"][p_len:])

    # `apps` with fixed opening words `Apps: **`
    apps_row = {
        "messages": [
            {"role": "system", "content": "Name apps."},
            {"role": "user", "content": "Tell Winnie about the meeting."},
        ],
        "begin": "Apps: **",
        "assistant": "chatterbox**",
    }
    msgs, begin = normalize_messages(apps_row)
    ap_prompt, ap_comp = render_pair(tok, msgs, begin=begin)
    assert ap_prompt.endswith("<|assistant|>\nApps: **")
    assert ap_comp == "chatterbox**<|end|>\n"
    ap_enc = encode(tok, msgs, max_len=500, begin=begin)
    assert ap_enc is not None
    ap_plen = len(tok(ap_prompt, add_special_tokens=False)["input_ids"])
    assert all(x == IGNORE for x in ap_enc["labels"][:ap_plen])
    assert ap_enc["labels"][ap_plen:] == tok(ap_comp, add_special_tokens=False)["input_ids"]


def test_drop_over_max_len_and_batch_by_length():
    tok = _FakeTokenizer()
    rows = [
        {"messages": [{"role": "user", "content": "a" * 20}], "assistant": "ok"},
        {"messages": [{"role": "user", "content": "b" * 300}], "assistant": "ok"},
        {"messages": [{"role": "user", "content": "c" * 50}], "assistant": "ok"},
        {"messages": [{"role": "user", "content": "d" * 10}], "assistant": "ok"},
    ]
    encoded, dropped = encode_dataset(tok, rows, max_len=120)
    assert len(encoded) == 3
    assert dropped == 1  # over-max_len row dropped, never cut

    batches = batch_by_length(encoded, batch_size=2)
    lens = [len(x["input_ids"]) for b in batches for x in b]
    assert lens == sorted(lens)


def test_speed_test_budget_ledger_gguf_loops_fingerprint_and_checksums(tmp_path: Path):
    # Speed test estimate
    est = estimate_speed_and_cost(
        step_tokens=20_000,
        elapsed_seconds=10.0,
        total_train_tokens=3_600_000,
        epochs=2.0,
        usd_per_card_hour=2.5,
        num_cards=1,
    )
    assert est["tokens_per_sec"] == pytest.approx(2000.0)
    assert est["est_hours"] == pytest.approx(1.0)
    assert est["est_usd"] == pytest.approx(2.5)

    # Card-hours ledger enforces $100 cap across runs
    ledger = CardHoursLedger(path=tmp_path / "ledger.json", max_usd_total=100.0, usd_per_card_hour=2.5)
    ledger.record(expert="agent", hours=20.0, num_cards=1)  # $50
    ledger.record(expert="apps", hours=16.0, num_cards=1)   # $40 -> $90 total
    assert ledger.remaining_usd() == pytest.approx(10.0)
    with pytest.raises(RuntimeError, match="budget exceeded"):
        ledger.check_budget(15.0)

    # GGUF num_loops check
    ok_dir = tmp_path / "m_ok"
    ok_dir.mkdir()
    (ok_dir / "config.json").write_text(json.dumps({"num_loops": 2}), encoding="utf-8")
    assert check_gguf_num_loops(ok_dir) == 2

    bad_dir = tmp_path / "m_bad"
    bad_dir.mkdir()
    (bad_dir / "config.json").write_text(json.dumps({"num_loops": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="num_loops"):
        check_gguf_num_loops(bad_dir)

    missing_dir = tmp_path / "m_missing"
    missing_dir.mkdir()
    (missing_dir / "config.json").write_text(json.dumps({"hidden_size": 2048}), encoding="utf-8")
    with pytest.raises(ValueError, match="num_loops"):
        check_gguf_num_loops(missing_dir)

    # Fingerprint mismatch stops and names changed step
    d_dir = tmp_path / "data_mail"
    d_dir.mkdir()
    (d_dir / "manifest.json").write_text(json.dumps({"fingerprints": {"mail": "wrong-hash"}}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="mail"):
        verify_dataset_fingerprints(d_dir)

    # Adapter checksums
    ad_dir = tmp_path / "adapter"
    ad_dir.mkdir()
    (ad_dir / "adapter_model.safetensors").write_bytes(b"fake-weights")
    (ad_dir / "run.json").write_text("{}", encoding="utf-8")
    sums = compute_adapter_checksums(ad_dir)
    assert "adapter_model.safetensors" in sums and "run.json" not in sums
