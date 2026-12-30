"""Offline verification tests for TRAINING_TASK.md Steps 2, 3, and 4 across all 4 experts [Simulated]."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from secretary.agent_loop import app_choice
from secretary.chat import ai_router
from training.adaption_client import CreditLedger
from training.make_examples import (
    SkeletonVarietyError,
    check_skeleton_variety,
    run_teacher_send,
    split_train_dev_by_scenario,
)
from training.scenarios.agent import build_apps_examples
from training.scenarios.chat import (
    SCENARIO_BANK,
    action_number_for,
    build_chat_examples,
    group_number_for,
)
from training.scenarios.mail import (
    apply_teacher_mail_body,
    build_mail_examples,
    build_mail_teacher_prompt,
)
from training.train_expert import IGNORE, encode, normalize_messages, render_pair


# ---- Step 2: Chat table test & key lookups ----

CHAT_KEY_TABLE: list[tuple[str, str, str | None]] = [
    ("What do I have on my calendar on Tuesday?", "calendar_tasks", "calendar"),
    ("Show only assignments and bills due by Friday.", "calendar_tasks", "read_deadlines"),
    ("Give me my morning email digest.", "mail", "show_digest"),
    ("Unsubscribe me from promotional mail by deals@shop-promo.example.", "mail", "unsubscribe"),
    ("Turn on quiet hours after 10pm so popups stop.", "settings", "app_setting"),
    ("Just open northstar-u.example in the browser.", "websites", "open_sites"),
    ("Undo the last task change you just made.", "correction_undo", "undo_last"),
    ("Search my local study notes for chemistry lab.", "notes_files", "ask_notes"),
    ("Check if this SMS demanding a parcel clearance fee is phishing.", "scam_check", None),
    ("Where do I find the vault settings in this app?", "app_help", None),
    ("thanks a lot!", "small_talk", None),
    ("Compare my notes with northstar-u.example and draft a summary.", "something_bigger", None),
    ("Open ChatterBox and tell Winnie about the meeting.", "pc_apps", None),
    ("Ask my connected friend Marcus if they are free.", "friends", None),
    ("Show my sleep log from my health vault.", "health", None),
    ("Find notes_march.pdf in my Downloads folder on this PC.", "this_pc", None),
]


@pytest.mark.parametrize("request_text,group_key,action_key", CHAT_KEY_TABLE)
def test_chat_table_maps_keys_against_live_ai_router(
    request_text: str, group_key: str, action_key: str | None
) -> None:
    gnum = group_number_for(group_key)
    assert isinstance(gnum, int) and gnum >= 1
    if action_key is not None:
        anum = action_number_for(group_key, action_key)
        assert ai_router.GROUP_ACTIONS[group_key][anum - 1][0] == action_key
    assert request_text.strip()


def test_chat_unknown_keys_raise_and_all_live_groups_actions_covered() -> None:
    with pytest.raises(ValueError):
        group_number_for("calendar_and_tasks")
    with pytest.raises(ValueError):
        group_number_for("website")
    with pytest.raises(ValueError):
        action_number_for("mail", "nonexistent_action")

    live_groups = {k for k, _ in ai_router.GROUPS} | {"pc_apps", "friends", "health", "this_pc"}
    bank_groups = {b[1] for b in SCENARIO_BANK}
    assert live_groups == bank_groups
    for gk, acts in ai_router.GROUP_ACTIONS.items():
        live_acts = {a[0] for a in acts}
        bank_acts = {b[2] for b in SCENARIO_BANK if b[1] == gk}
        assert live_acts == bank_acts


# ---- Step 2: Apps live begin/suffix & zero overlap with app_choice.py ----

def test_apps_live_begin_format_none_share_and_no_app_choice_reuse() -> None:
    rows = build_apps_examples(count=1200, seed=20261229)
    choice_rows = [r for r in rows if r["step"] == "app_choice"]
    missing_rows = [r for r in rows if r["step"] == "app_missing"]
    assert len(choice_rows) == 900
    assert len(missing_rows) == 300

    none_count = sum(1 for r in choice_rows if r["target"] == "none")
    assert 0.30 <= none_count / len(choice_rows) <= 0.36

    # Exact live prefixes matching secretary/agent_loop/app_choice.py
    assert all(r["begin"] == "Apps: **" and r["assistant"].endswith("**") for r in choice_rows)
    assert all(r["begin"] == "Missing: **" and r["assistant"].endswith("**") for r in missing_rows)

    # Never reuse example apps or people from app_choice.py
    forbidden = ("pingo", "trip map", "paint pad", "plant care", "gym log", "radio one", "scribble", "hiking team")
    for r in rows:
        last_user = r["messages"][-1]["content"].casefold()
        for tok in forbidden:
            assert tok not in last_user, f"Found forbidden app_choice.py token {tok!r} in {r['id']}"

    stats = check_skeleton_variety(rows, enforce=True)
    assert stats["passed"] and stats["max_share"] <= 0.02


# ---- Step 2 & 3: Mail no-deadline share & teacher-writes-mail-body --send path ----

def test_mail_has_many_no_deadline_cases_and_passes_variety() -> None:
    rows = build_mail_examples(count=3000, seed=20261229)
    ext_rows = [r for r in rows if r["job"] == "extract"]
    noop_rows = [r for r in ext_rows if json.loads(r["assistant"])["items"] == []]
    assert len(noop_rows) / len(ext_rows) >= 0.30

    stats = check_skeleton_variety(rows, enforce=True)
    assert stats["passed"] and stats["max_share"] <= 0.02

    # Train/dev split by (builder, seed) has zero scenario overlap
    tr, dv = split_train_dev_by_scenario(rows)
    tr_keys = {(r["builder"], r["seed"]) for r in tr}
    dv_keys = {(r["builder"], r["seed"]) for r in dv}
    assert tr_keys.isdisjoint(dv_keys)


def test_mail_send_teacher_writes_mail_body_and_rejects_extra_date(tmp_path: Path) -> None:
    rows = [r for r in build_mail_examples(count=60, seed=42) if r["job"] == "extract"]
    with_item = next(r for r in rows if json.loads(r["assistant"])["items"])
    quote = json.loads(with_item["assistant"])["items"][0]["evidence_quote"]

    # 1. Valid teacher-written email body is accepted and re-rendered via live build_extract_parts
    sys_txt, usr_txt = build_mail_teacher_prompt(with_item)
    assert "evidence_quote" in sys_txt
    assert "required_gold_answer" in usr_txt

    good_body = f"Hello,\n{quote}\nThanks,\nAdmin"
    ok, err, updated = apply_teacher_mail_body(with_item, good_body)
    assert ok and not err and updated is not None
    assert quote in updated["messages"][-1]["content"]

    # 2. Teacher injecting an unexpected extra date is rejected
    bad_extra_date_body = f"Hello,\n{quote}\nAlso note 29 December 2028.\nThanks."
    ok2, err2, _ = apply_teacher_mail_body(with_item, bad_extra_date_body)
    assert not ok2 and "unexpected extra date" in err2

    # 3. Full async run_teacher_send with a fake teacher (attempt 1 injects extra date, attempt 2 succeeds)
    class _FakeMailTeacher:
        def __init__(self) -> None:
            self.calls = 0

        async def complete_with_model(
            self, *, model: str, instructions: str, user_input: str, max_output_tokens: int = 600
        ) -> tuple[str, dict[str, int]]:
            self.calls += 1
            if self.calls == 1:
                return bad_extra_date_body, {"input_tokens": 100, "output_tokens": 40}
            return good_body, {"input_tokens": 100, "output_tokens": 40}

    teacher = _FakeMailTeacher()
    ledger = CreditLedger(tmp_path / "ledger.json", max_credits=400.0)
    res = asyncio.run(
        run_teacher_send(
            "mail",
            [with_item],
            teacher=teacher,
            ledger=ledger,
            out_dir=tmp_path / "mail",
            concurrency=2,
        )
    )
    assert teacher.calls == 2
    assert res["kept_count"] == 1
    assert res["refused_count"] == 0
    assert res["kept"][0]["teacher_attempt"] == 2


def test_skeleton_variety_refuses_when_above_2_percent() -> None:
    dup_rows = [
        {"messages": [{"role": "user", "content": "same prompt"}], "assistant": "same reply"}
        for _ in range(60)
    ]
    with pytest.raises(SkeletonVarietyError):
        check_skeleton_variety(dup_rows, enforce=True)


# ---- Step 4: llama-server chat template parity test ----

class _LlamaServerMirrorTokenizer:
    """Mirrors llama-server's Jinja chat template with enable_thinking=False and assistant prefill (`begin`)."""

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
        out: list[str] = []
        for idx, m in enumerate(messages):
            is_last_assistant = (
                idx == len(messages) - 1
                and m["role"] == "assistant"
                and not add_generation_prompt
            )
            if is_last_assistant and m["content"] in ("Apps: **", "Missing: **"):
                # llama-server continues an open assistant prefill message without closing <|im_end|>
                out.append(f"<|im_start|>assistant\n<think>\n\n</think>\n\n{m['content']}")
            elif is_last_assistant:
                out.append(f"<|im_start|>assistant\n<think>\n\n</think>\n\n{m['content']}<|im_end|>\n")
            else:
                out.append(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n")
        if add_generation_prompt:
            out.append("<|im_start|>assistant\n<think>\n\n</think>\n\n")
        return "".join(out)

    def __call__(self, text: str, *, add_special_tokens: bool = False) -> dict[str, list[int]]:
        return {"input_ids": [ord(c) % 250 + 1 for c in text]}


def test_training_prompt_matches_llama_server_short_reply_prefill() -> None:
    """Verify train_expert.render_pair prompt == llama-server rendered prompt for live app_choice & app_missing."""
    tok = _LlamaServerMirrorTokenizer()
    apps_rows = build_apps_examples(count=12, seed=7)
    choice_row = next(r for r in apps_rows if r["step"] == "app_choice")
    missing_row = next(r for r in apps_rows if r["step"] == "app_missing")

    for row, expected_begin in ((choice_row, "Apps: **"), (missing_row, "Missing: **")):
        # What secretary/llm/client.py:short_reply sends to llama-server:
        live_messages = [*row["messages"], {"role": "assistant", "content": expected_begin}]
        llama_server_prompt = tok.apply_chat_template(
            live_messages, add_generation_prompt=False, tokenize=False, enable_thinking=False
        )

        # What train_expert.py feeds to training:
        train_msgs, begin = normalize_messages(row)
        train_prompt, train_completion = render_pair(tok, train_msgs, begin=begin)
        assert train_prompt == llama_server_prompt
        assert train_completion.startswith(row["target"] + "**")

        # Loss is strictly on completion (prompt + begin prefix masked with IGNORE; mock uses 1 tok/char)
        enc = encode(tok, train_msgs, max_len=20000, begin=begin)
        assert enc is not None
        p_len = len(tok(train_prompt, add_special_tokens=False)["input_ids"])
        assert all(x == IGNORE for x in enc["labels"][:p_len])
        assert enc["labels"][p_len:] == enc["input_ids"][p_len:]
