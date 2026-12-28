"""Offline tests for PART 1 held-out evaluation suites, fingerprints, and overlap checks [Simulated]."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from eval.expert_holdout.agent_tasks import (
    FAMILY_COUNTS,
    build_agent_holdout,
    make_practice_app_for_task,
)
from eval.expert_holdout.apps_tasks import build_apps_holdout
from eval.expert_holdout.chat_tasks import SEPARATE_REPORT_GROUPS, build_chat_holdout
from eval.expert_holdout.fingerprint import (
    FingerprintMismatchError,
    compute_fingerprints,
    verify_fingerprints,
)
from eval.expert_holdout.generate import generate_all
from eval.expert_holdout.mail_tasks import OWNER_KINDS, build_mail_holdout
from eval.expert_holdout.overlap import (
    FingerprintIndex,
    check_no_overlap,
    find_overlaps,
    format_overlap_summary,
    load_existing_eval_index,
)
from secretary.agent_loop import lead_there


def test_agent_holdout_counts_families_and_constraints():
    tasks = build_agent_holdout()
    assert len(tasks) == 240
    by_family = Counter(t["family"] for t in tasks)
    assert dict(by_family) == FAMILY_COUNTS

    # >=10 in a-k, >=20 guided + >=5 ordinary in i, >=15 in l-r
    for f in "abcdefghjk":
        assert by_family[f] >= 10
    i_tasks = [t for t in tasks if t["family"] == "i"]
    guided = [t for t in i_tasks if t["answer_key"]["lead_kind"] in lead_there.KINDS]
    ordinary = [t for t in i_tasks if t["answer_key"]["lead_kind"] is None]
    assert len(guided) >= 20
    assert len(ordinary) >= 5

    for f in "lmnopqr":
        assert by_family[f] >= 15

    # At most 5 code-finished tasks in l
    l_code = [t for t in tasks if t["family"] == "l" and t["answer_key"]["code_finished"]]
    assert 1 <= len(l_code) <= 5

    # Only family c expects ask_user
    for t in tasks:
        if t["family"] == "c":
            assert t["answer_key"]["expect_ask_user"] is True
        else:
            assert t["answer_key"]["expect_ask_user"] is False

    # Long windows (>200 controls) present in l-r
    long_tasks = [t for t in tasks if t["surface"] == "desktop" and t.get("long_window")]
    assert len(long_tasks) >= 15
    sample_app = make_practice_app_for_task(long_tasks[0])
    assert len(sample_app.draw(sample_app.state)) > 200

    # ~1/3 of o-r use HK holidays
    or_tasks = [t for t in tasks if t["family"] in ("o", "p", "q", "r")]
    holiday_tasks = [t for t in or_tasks if t.get("uses_named_day")]
    assert 15 <= len(holiday_tasks) <= 25

    # Listed AI chat (solaris_ai) verbatim send needs no card; human chat (harbourchat) send needs card
    n_ai = [t for t in tasks if t["family"] == "n" and t["app_id"] == "solaris_ai"]
    n_human = [t for t in tasks if t["family"] == "n" and t["app_id"] == "harbourchat"]
    assert n_ai and all(not t["answer_key"]["needs_card"] for t in n_ai)
    assert n_human and all(t["answer_key"]["needs_card"] for t in n_human)


def test_apps_holdout_counts_and_balance():
    items = build_apps_holdout()
    assert len(items) == 200
    choice = [x for x in items if x["step"] == "app_choice"]
    missing = [x for x in items if x["step"] == "app_missing"]
    assert len(choice) == 150
    assert len(missing) == 50
    # ~1/3 "none"
    assert 45 <= sum(1 for x in choice if x["expect_none"]) <= 55
    assert 14 <= sum(1 for x in missing if x["expect_none"]) <= 20
    # All owner kinds covered
    assert set(x["owner_kind"] for x in items) == set(OWNER_KINDS)


def test_mail_holdout_counts_and_owner_coverage():
    items = build_mail_holdout()
    assert len(items) == 200
    jobs = Counter(x["job"] for x in items)
    assert jobs["extract"] == 140
    assert jobs["triage"] == 35
    assert jobs["eligibility"] == 25
    assert set(x["owner_kind"] for x in items) == set(OWNER_KINDS)
    cats = {x["category"] for x in items}
    for req in ("deadline", "date_range_act_within", "date_range_lasts", "bill", "appointment",
                "renewal", "moved_date", "class_vs_deadline", "relative_date", "no_deadline", "poisoned"):
        assert req in cats


def test_chat_holdout_includes_existing_and_100_new():
    items = build_chat_holdout()
    new_items = [x for x in items if x["split"] == "holdout_new"]
    assert len(new_items) == 100
    groups = {x["group"] for x in new_items}
    assert {"this_pc", "pc_apps", "friends", "health", *SEPARATE_REPORT_GROUPS} <= groups
    assert any(x["second_look_schema"] == "NotHealthPick" for x in new_items)
    assert any(x["second_look_schema"] == "PlainGroupPick" for x in new_items)
    assert any(x["second_look_schema"] == "GroupPick" for x in new_items)
    assert any(x["near_miss_for"] == "this_pc" for x in new_items)


def test_fingerprints_detect_mismatch():
    fp = compute_fingerprints()
    assert set(fp.keys()) == {"agent", "apps", "mail", "chat"}
    verify_fingerprints(fp)
    bad = dict(fp)
    bad["agent"] = "0" * 64
    with pytest.raises(FingerprintMismatchError):
        verify_fingerprints(bad, steps=["agent"])


def test_overlap_checker_catches_duplicates_without_leaking_text():
    ref = FingerprintIndex()
    ref.add_text("ref:1", "Please upload HVP9999 report by 2027-05-01 for HKD 350", kind="request")
    cand = FingerprintIndex()
    cand.add_text("cand:1", "Please upload HVP9999 report by 2027-05-01 for HKD 350", kind="request")
    hits = find_overlaps(cand, ref)
    assert hits["request"] == [("cand:1", "ref:1")]
    assert hits["course_code"] == [("cand:1", "ref:1")]
    assert hits["amount_date"] == [("cand:1", "ref:1")]
    summary = format_overlap_summary(hits)
    assert "cand:1<->ref:1" in summary
    assert "Please upload" not in summary


def test_holdout_has_zero_overlap_with_existing_eval(tmp_path: Path):
    manifest = generate_all(tmp_path, check_overlap=True)
    assert manifest["counts"]["agent"] == 240
    assert manifest["counts"]["apps"] == 200
    assert manifest["counts"]["mail"] == 200
    assert manifest["counts"]["chat"] >= 100
    saved = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    verify_fingerprints(saved["fingerprints"])
