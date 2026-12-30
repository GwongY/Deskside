"""Offline tests for STEP 4: apps, mail, and chat training data makers [Simulated]."""
from __future__ import annotations

import json
from collections import Counter
from datetime import date

import pytest

from secretary.chat import ai_router
from secretary.pipeline import eligibility, extract, triage
from training.make_examples import estimate_dry_run
from training.scenarios.agent import build_apps_examples
from training.scenarios.chat import (
    FOCUS_GROUPS,
    SCENARIO_BANK,
    action_number_for,
    build_chat_examples,
    group_number_for,
)
from training.scenarios.mail import (
    build_mail_examples,
    convert_legacy_batch,
    validate_mail_example,
)


def test_mail_maker_ratios_grounding_schema_and_legacy_converter():
    examples = build_mail_examples(count=120)
    assert len(examples) == 120
    jobs = Counter(x["job"] for x in examples)
    # ~1/4 triage + eligibility
    assert 24 <= jobs["triage"] + jobs["eligibility"] <= 36
    assert jobs["extract"] >= 84

    # Validate EVERY generated answer against today's live Pydantic schemas
    triage_builders = set()
    elig_builders = set()
    for ex in examples:
        ans = json.loads(ex["assistant"])
        if ex["job"] == "extract":
            parsed = extract.ExtractResult.model_validate(ans)
            for it in parsed.items:
                assert it.life_kind in ("none", "bill", "renewal", "appointment", "pickup")
        elif ex["job"] == "triage":
            triage.TriageDecision.model_validate(ans)
            triage_builders.add(ex["builder"])
        elif ex["job"] == "eligibility":
            eligibility.EligibilityResult.model_validate(ans)
            elig_builders.add(ex["builder"])

    # Triage and eligibility must have real variety (not 6 / 1 repeated)
    assert len(triage_builders) >= 12
    assert len(elig_builders) >= 8

    # Grounding validator rejects ungrounded dates, extra dates, or bad bill amounts
    ok, err = validate_mail_example(
        "Submit SYN2101 report by 15 June 2027.",
        [{"due_date": "2027-06-20", "evidence_quote": "Submit SYN2101 report by 15 June 2027."}],
        received=date(2027, 6, 1),
    )
    assert ok is False and "ungrounded due_date" in err

    ok_extra, err_extra = validate_mail_example(
        "Submit SYN2101 report by 15 June 2027. Note: 22 June 2027.",
        [{"due_date": "2027-06-15", "evidence_quote": "Submit SYN2101 report by 15 June 2027."}],
        received=date(2027, 6, 1),
    )
    assert ok_extra is False and "unexpected extra date" in err_extra

    ok_bill, err_bill = validate_mail_example(
        "NorthStar Power due 15 June 2027: HKD 450.",
        [{"due_date": "2027-06-15", "life_kind": "bill", "payee": "NorthStar Power", "amount": 999.0, "evidence_quote": "NorthStar Power due 15 June 2027: HKD 450."}],
        received=date(2027, 6, 1),
    )
    assert ok_bill is False and "bill amount" in err_bill

    # Legacy converter keeps deterministically fillable rows (life_kind="none" for coursework) and drops & counts incomplete ones
    legacy = [
        {"items": [{"title": "SYN2101 HW1", "type": "deadline", "course_code": "SYN2101", "evidence_quote": "Due Friday"}]},
        {"items": [{"title": "Talk", "type": "event", "evidence_quote": "Join us"}]},
        {"items": [{"title": "Bill", "type": "deadline", "life_kind": "bill", "evidence_quote": "Pay now"}]},
    ]
    kept, dropped = convert_legacy_batch(legacy)
    assert len(kept) == 1
    assert kept[0]["items"][0]["life_kind"] == "none"
    assert dropped["missing_invited_only"] == 1
    assert dropped["missing_bill_fields"] == 1


def test_chat_maker_keys_table_full_coverage_and_focus_balance():
    # Key lookups must match live ai_router and reject wrong names
    assert FOCUS_GROUPS == ("calendar_tasks", "mail", "settings")
    with pytest.raises(ValueError):
        group_number_for("calendar_and_tasks")
    with pytest.raises(ValueError):
        group_number_for("website")
    with pytest.raises(ValueError):
        action_number_for("mail", "nonexistent_action")

    # Table check: request -> (group_key, action_key) verified against live ai_router numbering
    expected_table = [
        ("mail_search_en", "mail", "search_memory"),
        ("mail_digest_en", "mail", "show_digest"),
        ("cal_schedule_en", "calendar_tasks", "calendar"),
        ("cal_add_reminder", "calendar_tasks", "add_reminder"),
        ("set_app_quiet", "settings", "app_setting"),
        ("web_goal", "websites", "run_portal_goal"),
        ("cor_undo", "correction_undo", "undo_last"),
        ("nf_course_file", "notes_files", "get_course_file"),
        ("grp_this_pc_en", "this_pc", None),
        ("grp_pc_apps", "pc_apps", None),
    ]
    by_builder = {row[0]: row for row in SCENARIO_BANK}
    for bname, exp_g, exp_a in expected_table:
        assert bname in by_builder
        _, g, a, _w, _m, _sl = by_builder[bname]
        assert g == exp_g
        assert a == exp_a
        assert group_number_for(g) >= 1
        if a is not None:
            idx = action_number_for(g, a)
            assert ai_router.GROUP_ACTIONS[g][idx - 1][0] == a

    # Every group in ai_router and every action in GROUP_ACTIONS must be covered in SCENARIO_BANK
    bank_groups = {row[1] for row in SCENARIO_BANK}
    all_groups = {k for k, _ in ai_router.GROUPS} | {"pc_apps", "friends", "health", "this_pc"}
    assert all_groups <= bank_groups
    bank_actions = {(row[1], row[2]) for row in SCENARIO_BANK if row[2] is not None}
    for g, acts in ai_router.GROUP_ACTIONS.items():
        for act_entry in acts:
            assert (g, act_entry[0]) in bank_actions, f"Missing action {(g, act_entry[0])} in chat SCENARIO_BANK"

    examples = build_chat_examples(count=220)
    assert len(examples) == 220
    steps = {x["step"] for x in examples}
    assert steps == {"chat_group", "chat_action"}
    # Includes second-look schemas
    schemas_seen = {x["schema"] for x in examples}
    assert "GroupPick" in schemas_seen
    assert "NotHealthPick" in schemas_seen or "PlainGroupPick" in schemas_seen
    # Varies 11 & 12 on/off
    assert any(x["apps_enabled"] for x in examples) and any(not x["apps_enabled"] for x in examples)
    assert any(x["friends_enabled"] for x in examples) and any(not x["friends_enabled"] for x in examples)
    # ~1/2 to calendar_tasks, mail, settings
    focus_n = sum(1 for x in examples if x["group"] in FOCUS_GROUPS)
    assert focus_n >= 95

    est = estimate_dry_run("chat", examples)
    assert est["count"] == 220 and est["input_tokens"] > 0


def test_apps_maker_never_uses_app_choice_shots_apps_or_people():
    """STEP 4 rule: apps examples never use apps, people, or wishes inside app_choice.py."""
    apps = build_apps_examples(count=120)
    assert len(apps) == 120
    forbidden_apps = ("pingo", "trip map", "paint pad", "plant care", "gym log", "radio one", "scribble")
    forbidden_people = ("joe", "hiking team")
    for ex in apps:
        last_user = ex["messages"][-1]["content"].lower()
        for bad in forbidden_apps:
            assert bad not in last_user, f"Forbidden app {bad!r} in apps example"
        for bad_p in forbidden_people:
            assert bad_p not in last_user, f"Forbidden person {bad_p!r} in apps example"
