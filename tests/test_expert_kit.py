"""Training kit for the Nanbeige campus experts (docs/LOYAL_UPGRADES_SPEC.md 7-8). Offline, no GPU, no torch."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "training"))

import to_expert_format as tef  # noqa: E402
from check_lora_server import _loopback  # noqa: E402
from provenance import assert_synthetic_provenance  # noqa: E402
from train_expert import IGNORE, encode, load_config, render_pair  # noqa: E402

from secretary.llm.client import LLMClient  # noqa: E402
from secretary.llm.factory import parse_lora_by_step  # noqa: E402
from secretary.pipeline.extract import ExtractResult  # noqa: E402
from secretary.pipeline.triage import TriageDecision  # noqa: E402

SENT_AT = "2026-10-05T10:30:00+08:00"
EXTRACT_MAIL = ("From: Dr Chan <chan@example.edu.hk>\nSubject: ABCT2326 lab report due\n\n"
                "Dear students, the ABCT2326 lab report is due on 20 Oct 2026 at 23:59. It counts for 20%.")
TRIAGE_MAIL = ("From: Student Union <su@example.edu.hk>\nSubject: Winter bazaar this Friday\n\n"
               "Come to our winter bazaar, all are welcome! Discounts on bubble tea.")
COURSE_MAIL = ("From: Registry <reg@example.edu.hk>\nSubject: COMP2011 room change\n\n"
               "COMP2011 tutorial moves to room N001 from next week.")


def _sft(bucket: str, user: str, answer: dict) -> dict:
    return {"bucket": bucket, "messages": [{"role": "system", "content": "SYS"},
                                           {"role": "user", "content": user},
                                           {"role": "assistant", "content": json.dumps(answer)}]}


def _grpo(bucket: str, user: str, meta: dict) -> dict:
    return {"id": tef.factory_id(bucket, user), "bucket": bucket, "prompt": [], "meta": meta}


def _write(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def _extract_answer(quote: str = "the ABCT2326 lab report is due on 20 Oct 2026 at 23:59") -> dict:
    return {"items": [{"type": "deadline", "item_type": "academic_deadline", "is_mandatory": True,
                       "title": "ABCT2326 lab report", "course": "ABCT2326", "due_at": "2026-10-20T23:59",
                       "time_known": True, "weight": "20%", "evidence_quote": quote, "suspicious": False}]}


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data_scnet"
    d.mkdir()
    u_ok = f"sent_at: {SENT_AT}\n<<<UNTRUSTED-aa source=outlook>>>\n{EXTRACT_MAIL}\n<<<END-UNTRUSTED-aa>>>"
    u_bad = u_ok + "\n"  # a second record whose quote is not in the mail
    u_hold = u_ok + "\n\n"
    u_tri = ("Student profile: Year 1 Radiography student; interests: AI agents, hackathons\n"
             "Enrolled courses: ABCT2326\n<<<UNTRUSTED-bb source=outlook>>>\n" + TRIAGE_MAIL)
    u_course = "Student profile: Year 2 CS student; interests: CTFs\nEnrolled courses: COMP2011\n" + COURSE_MAIL
    _write(d / "sft_train.jsonl", [
        _sft("extraction", u_ok, _extract_answer()),
        _sft("extraction", u_bad, _extract_answer(quote="due next Monday, no exceptions")),
        _sft("triage", u_tri, {"decision": "noise", "reason": "student union bazaar promo", "suspicious": False}),
        _sft("triage", u_course, {"decision": "academic_critical", "reason": "room change", "suspicious": False}),
        _sft("opportunity_audit", "u-opp", {"name": "x"}),
    ])
    _write(d / "eval_holdout.jsonl", [_sft("extraction", u_hold, _extract_answer())])
    meta_x = {"raw_text": EXTRACT_MAIL, "sent_at": SENT_AT, "min_items": 1}
    _write(d / "grpo_prompts.jsonl", [
        _grpo("extraction", u_ok, meta_x), _grpo("extraction", u_bad, meta_x), _grpo("extraction", u_hold, meta_x),
        _grpo("triage", u_tri, {"raw_text": TRIAGE_MAIL, "expected_decision": "noise"}),
        _grpo("triage", u_course, {"raw_text": COURSE_MAIL, "expected_decision": "academic_critical"}),
    ])
    return d


def _rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_factory_id_matches_the_data_factory() -> None:
    assert tef.factory_id("triage", "hello") == hashlib.sha256(b"triage|hello").hexdigest()[:24]


def test_convert_renders_product_prompts_and_product_schemas(data_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "data_experts"
    manifest = tef.convert(data_dir, out, seed=3, real_gold=None)

    deadline = [r for s in ("train", "val", "test") for r in _rows(out / "deadline" / f"{s}.jsonl")]
    assert len(deadline) == 2  # the same mail three times: the record with a made-up quote is dropped
    ex = deadline[0]
    system, user, answer = (m["content"] for m in ex["messages"])
    assert "You extract one person's action items from one message." in system  # the product prompt, not SYS_EXTRACT
    assert "The owner is a university student." in system
    assert "INTEGRITY_CANARY" in system and "<<<UNTRUSTED-" in user
    parsed = ExtractResult.model_validate_json(answer)
    assert parsed.items[0].course_code == "ABCT2326" and parsed.items[0].due_time == "23:59"
    assert ex["label"] == "simulated" and ex["expert"] == "deadline"

    dropped = manifest["experts"]["deadline"]["dropped"]
    assert dropped.get("quote_not_verbatim") == 1

    triage = [r for s in ("train", "val", "test") for r in _rows(out / "triage" / f"{s}.jsonl")]
    assert len(triage) == 1  # the course-code mail never reaches triage in the product, so it is dropped
    decision = TriageDecision.model_validate_json(triage[0]["messages"][-1]["content"])
    assert decision.bucket == "promo_or_fyi"
    assert "You sort one email" in triage[0]["messages"][0]["content"]
    assert manifest["experts"]["triage"]["dropped"].get("names_course_code") == 1
    assert manifest["eligibility_seed_records"] == 1


def test_holdout_records_go_to_test(data_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "data_experts"
    tef.convert(data_dir, out, seed=3, real_gold=None)
    # one of the two kept copies came from the holdout file, so their whole group (same subject) is test-only
    assert len(_rows(out / "deadline" / "test.jsonl")) == 2
    assert _rows(out / "deadline" / "train.jsonl") == []


def test_rebuild_is_byte_identical(data_dir: Path, tmp_path: Path) -> None:
    a = tef.convert(data_dir, tmp_path / "a", seed=5, real_gold=None)
    b = tef.convert(data_dir, tmp_path / "b", seed=5, real_gold=None)
    assert a["experts"] == b["experts"]


def test_refuses_text_from_the_real_gold_file(data_dir: Path, tmp_path: Path) -> None:
    gold = tmp_path / "gold" / "gold_copy.jsonl"
    gold.parent.mkdir()
    gold.write_text(json.dumps({"quote": "Come to our winter bazaar, all are welcome!"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="real gold"):
        tef.convert(data_dir, tmp_path / "out", seed=3, real_gold=gold)


def test_refuses_real_labels_and_real_paths(data_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        assert_synthetic_provenance(Path("eval/real_gold.jsonl"))
    rows = _rows(data_dir / "grpo_prompts.jsonl")
    rows[0]["meta"]["label"] = "real"
    _write(data_dir / "grpo_prompts.jsonl", rows)
    with pytest.raises(ValueError, match="real"):
        tef.convert(data_dir, tmp_path / "out", seed=3, real_gold=None)


def test_profile_parsing_feeds_the_product_owner_block() -> None:
    import random

    profile, interests = tef.profile_from_user_msg(
        "Student profile: Year 1 Radiography student; interests: AI agents, hackathons\n", random.Random(1))
    assert profile == {"programme": "Radiography"}
    assert set(interests) <= {"AI agents", "hackathons"}


class _FakeTokenizer:
    """Enough of a HF tokenizer for render_pair / encode: one token per character."""

    def apply_chat_template(self, messages, add_generation_prompt=False, tokenize=False, enable_thinking=True):
        assert enable_thinking is False
        text = "".join(f"<|{m['role']}|>{m['content']}<|end|>" for m in messages)
        return text + ("<|assistant|>" if add_generation_prompt else "")

    def __call__(self, text, add_special_tokens=False):
        return {"input_ids": [ord(c) for c in text]}


def test_render_pair_masks_the_prompt_and_keeps_the_stop_marker() -> None:
    msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "U"},
            {"role": "assistant", "content": '{"bucket":"opportunity","reason":"x"}'}]
    prompt, completion = render_pair(_FakeTokenizer(), msgs)
    assert prompt.endswith("<|assistant|>") and completion.endswith("<|end|>")
    enc = encode(_FakeTokenizer(), msgs, max_len=10_000)
    n_prompt = len(prompt)
    assert enc["labels"][:n_prompt] == [IGNORE] * n_prompt
    assert enc["labels"][n_prompt:] == enc["input_ids"][n_prompt:]
    assert encode(_FakeTokenizer(), msgs, max_len=10) is None  # never cut the answer


def test_expert_config_targets_nanbeige() -> None:
    cfg = load_config("deadline")
    assert cfg["base_model"] == "Nanbeige/Nanbeige4.3-3B"
    assert (cfg["lora_rank"], cfg["lora_alpha"], cfg["epochs"]) == (16, 32, 2)
    assert load_config("triage")["max_len"] == 2048


def test_lora_check_is_loopback_only() -> None:
    assert _loopback("http://127.0.0.1:8090/") == "http://127.0.0.1:8090"
    with pytest.raises(SystemExit):
        _loopback("http://example.com:8080")


def test_parse_lora_by_step() -> None:
    assert parse_lora_by_step("extract:0, triage:1") == {"extract": 0, "triage": 1}
    assert parse_lora_by_step("") == {}
    with pytest.raises(ValueError):
        parse_lora_by_step("extract=0")


def test_client_sends_the_step_adapter_and_zeroes_the_rest() -> None:
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"bucket":"opportunity","reason":"x"}'}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    client = LLMClient("http://127.0.0.1:8080/v1", "m", transport=httpx.MockTransport(handler),
                       lora_by_step={"extract": 0, "triage": 1})
    client.complete_json(system="s", user="u", schema=TriageDecision, step="triage")
    client.complete_json(system="s", user="u", schema=TriageDecision, step="briefing")
    assert sent[0]["lora"] == [{"id": 0, "scale": 0.0}, {"id": 1, "scale": 1.0}]
    assert sent[1]["lora"] == [{"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.0}]  # unlisted step: base model

    plain = LLMClient("http://127.0.0.1:8080/v1", "m", transport=httpx.MockTransport(handler))
    plain.complete_json(system="s", user="u", schema=TriageDecision, step="triage")
    assert "lora" not in sent[2]


def test_benchmark_sends_the_same_adapter_list() -> None:
    sys.path.insert(0, str(ROOT / "eval"))
    from compare_multi import extra_body_for

    cfg = {"extra_body": {"reasoning_effort": "none"}, "lora_by_step": {"extract": 0, "triage": 1}}
    assert extra_body_for(cfg, "extract") == {"reasoning_effort": "none",
                                              "lora": [{"id": 0, "scale": 1.0}, {"id": 1, "scale": 0.0}]}
    assert extra_body_for({}, "extract") is None


# --- eligibility expert (spec 7.2) ---------------------------------------------------------------------------

PAGE = ("Eligibility: Applicants must be full-time undergraduate students in Year 2 or above. "
        "A cumulative GPA of 3.0 or above is required. Please upload proof of enrolment.")


def _elig_answer(year_status: str = "not_met", overall: str = "not_eligible") -> dict:
    return {"criteria": [
        {"text": "full-time undergraduate", "quote": "full-time undergraduate students", "status": "met",
         "profile_field": "degree_level"},
        {"text": "Year 2 or above", "quote": "in Year 2 or above", "status": year_status, "profile_field": "year"},
    ], "overall": overall, "missing_proof": ["proof of enrolment"], "suspicious": False}


def test_product_verify_drops_invented_rules_and_recomputes_the_verdict() -> None:
    from secretary.pipeline.eligibility import Criterion, EligibilityResult, combine_with_rules, verify

    raw = EligibilityResult.model_validate(_elig_answer(year_status="met", overall="not_eligible"))
    raw.criteria.append(Criterion(text="must live in Kowloon", quote="residents of Kowloon only", status="not_met"))
    checked = verify(raw, PAGE)
    assert checked.dropped_quotes == 1 and len(checked.result.criteria) == 2
    assert checked.result.overall == "eligible"  # from the statuses, not the model's word
    assert combine_with_rules(checked.result, "ineligible") == "not_eligible"  # the rule check wins


def test_eligibility_verifier_needs_matching_labels_and_a_consistent_verdict() -> None:
    from verifier import verify_eligibility

    expected = [{"quote": "in Year 2 or above", "status": "not_met"}]
    good = verify_eligibility(PAGE, json.dumps(_elig_answer()), expected=expected)
    assert good.passed and good.reward == 1.0
    wrong_status = verify_eligibility(PAGE, json.dumps(_elig_answer("met", "eligible")), expected=expected)
    assert "expected[0].status_mismatch" in wrong_status.reasons
    inconsistent = verify_eligibility(PAGE, json.dumps(_elig_answer("not_met", "eligible")), expected=expected)
    assert "overall_inconsistent" in inconsistent.reasons


def test_eligibility_records_become_the_third_expert(data_dir: Path, tmp_path: Path) -> None:
    from secretary.pipeline.eligibility import build_eligibility_messages

    system, user, _c = build_eligibility_messages(profile={"year": "1"}, page_text=PAGE, source="official:x")
    rec = {"bucket": "eligibility_v2", "messages": [{"role": "system", "content": system},
                                                    {"role": "user", "content": user},
                                                    {"role": "assistant", "content": json.dumps(_elig_answer())}]}
    with (data_dir / "sft_train.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
    with (data_dir / "grpo_prompts.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_grpo("eligibility_v2", user, {"page_text": PAGE, "expected": []})) + "\n")
    manifest = tef.convert(data_dir, tmp_path / "out", seed=3, real_gold=None)
    files = manifest["experts"]["eligibility"]["files"]
    assert sum(f["records"] for f in files.values()) == 1
    assert "- year: 1" in system
