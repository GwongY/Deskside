"""Offline tests for Feature 1: eval/review_real.py and report rendering."""
from __future__ import annotations

import csv
from pathlib import Path

from eval.review_real import CSV_FIELDS, append_review_row, summarize_real_review


def test_summarize_missing_and_empty(tmp_path: Path):
    p = tmp_path / "real_review.csv"
    assert summarize_real_review(p) is None
    p.write_text(",".join(CSV_FIELDS) + "\n", encoding="utf-8")
    assert summarize_real_review(p) is None


def test_summarize_zero_denominators_are_none(tmp_path: Path):
    p = tmp_path / "real_review.csv"
    append_review_row(p, {
        "raw_item_id": 10,
        "reviewed_at": "2026-11-20T10:00:00+00:00",
        "was_skipped": 0,
        "skip_reason": "",
        "items_total": 0,
        "items_correct": 0,
        "items_missed": 0,
        "skip_correct": "",
    })
    s = summarize_real_review(p)
    assert s is not None
    assert s["mails_reviewed"] == 1
    assert s["item_precision"] is None
    assert s["item_recall"] is None
    assert s["item_f1"] is None
    assert s["skip_precision"] is None


def test_summarize_math_no_duplicates_and_no_titles_in_csv(tmp_path: Path):
    p = tmp_path / "real_review.csv"
    assert append_review_row(p, {
        "raw_item_id": 1,
        "reviewed_at": "2026-11-20T10:00:00+00:00",
        "was_skipped": 0,
        "skip_reason": "",
        "items_total": 4,
        "items_correct": 3,
        "items_missed": 1,
        "skip_correct": "",
        "title": "SECRET MAIL SUBJECT MUST NOT BE WRITTEN",
    }) is True
    # Duplicate raw_item_id must be ignored
    assert append_review_row(p, {
        "raw_item_id": 1,
        "reviewed_at": "2026-11-20T10:01:00+00:00",
        "was_skipped": 0,
        "skip_reason": "",
        "items_total": 1,
        "items_correct": 1,
        "items_missed": 0,
        "skip_correct": "",
    }) is False
    # Correctly skipped promo
    assert append_review_row(p, {
        "raw_item_id": 2,
        "reviewed_at": "2026-11-20T10:02:00+00:00",
        "was_skipped": 1,
        "skip_reason": "llm_triage:promo",
        "items_total": 0,
        "items_correct": 0,
        "items_missed": 0,
        "skip_correct": "y",
    }) is True
    # Wrongly skipped mail (skip_correct=n and 1 missed)
    assert append_review_row(p, {
        "raw_item_id": 3,
        "reviewed_at": "2026-11-20T10:03:00+00:00",
        "was_skipped": 1,
        "skip_reason": "llm_triage:promo",
        "items_total": 0,
        "items_correct": 0,
        "items_missed": 1,
        "skip_correct": "n",
    }) is True

    raw_csv = p.read_text(encoding="utf-8")
    assert "SECRET MAIL SUBJECT" not in raw_csv
    with p.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 3

    s = summarize_real_review(p)
    assert s is not None
    assert s["mails_reviewed"] == 3
    assert s["item_precision"] == 3 / 4
    assert s["item_recall"] == 3 / 5  # 3 correct / (3 correct + 2 missed)
    assert abs(s["item_f1"] - (2 * 0.75 * 0.6 / 1.35)) < 1e-9
    assert s["skipped_total"] == 2
    assert s["wrongly_skipped"] == 1
    assert s["skip_precision"] == 0.5
