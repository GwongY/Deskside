"""Offline tests for PART 4: mail and chat training data makers [Simulated]."""
from __future__ import annotations

from collections import Counter
from datetime import date

from training.make_examples import estimate_dry_run
from training.scenarios.chat import FOCUS_GROUPS, build_chat_examples
from training.scenarios.mail import (
    build_mail_examples,
    convert_legacy_batch,
    validate_mail_example,
)


def test_mail_maker_ratios_grounding_and_legacy_converter():
    examples = build_mail_examples(count=80)
    assert len(examples) == 80
    jobs = Counter(x["job"] for x in examples)
    # ~1/4 triage + eligibility
    assert 16 <= jobs["triage"] + jobs["eligibility"] <= 24
    assert jobs["extract"] >= 56

    # Grounding validator rejects ungrounded dates or amounts
    ok, err = validate_mail_example(
        "Submit SYN2101 report by 15 June 2027.",
        [{"due_date": "2027-06-20", "evidence_quote": "Submit SYN2101 report by 15 June 2027."}],
        received=date(2027, 6, 1),
    )
    assert ok is False and "ungrounded due_date" in err

    ok_bill, err_bill = validate_mail_example(
        "NorthStar Power due 15 June 2027: HKD 450.",
        [{"due_date": "2027-06-15", "life_kind": "bill", "payee": "NorthStar Power", "amount": 999.0, "evidence_quote": "NorthStar Power due 15 June 2027: HKD 450."}],
        received=date(2027, 6, 1),
    )
    assert ok_bill is False and "bill amount" in err_bill

    # Legacy converter keeps deterministically fillable rows and drops & counts incomplete ones
    legacy = [
        {"items": [{"title": "SYN2101 HW1", "type": "deadline", "course_code": "SYN2101", "evidence_quote": "Due Friday"}]},
        {"items": [{"title": "Talk", "type": "event", "evidence_quote": "Join us"}]},
        {"items": [{"title": "Bill", "type": "deadline", "life_kind": "bill", "evidence_quote": "Pay now"}]},
    ]
    kept, dropped = convert_legacy_batch(legacy)
    assert len(kept) == 1
    assert kept[0]["items"][0]["life_kind"] == "other"
    assert dropped["missing_invited_only"] == 1
    assert dropped["missing_bill_fields"] == 1


def test_chat_maker_uses_live_ai_router_and_balances_focus_groups():
    examples = build_chat_examples(count=80)
    assert len(examples) == 80
    steps = {x["step"] for x in examples}
    assert steps <= {"chat_group", "chat_action"}
    assert "chat_group" in steps and "chat_action" in steps
    # Includes second-look schema when triggered
    assert any(x["schema"] in ("NotHealthPick", "PlainGroupPick", "GroupPick") for x in examples)
    # Varies 11 & 12 on/off
    assert any(x["apps_enabled"] for x in examples) and any(not x["apps_enabled"] for x in examples)
    assert any(x["friends_enabled"] for x in examples) and any(not x["friends_enabled"] for x in examples)
    # ~1/2 to calendar_and_tasks, mail, settings
    focus_n = sum(1 for x in examples if x["group"] in FOCUS_GROUPS)
    assert focus_n >= 35

    est = estimate_dry_run("chat", examples)
    assert est["count"] == 80 and est["input_tokens"] > 0
