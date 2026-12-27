"""Date fact-checking (`date_patterns`) and deduplication (`apply_item_rules`). No model.

The three word-list rules (period, event, invitation) were removed after dev ablation showed
they cost 0 correct answers when disabled; the AI's judgment now stands while code keeps date
fact-checking and deduplication.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from secretary.pipeline import extract, item_rules
from secretary.pipeline.extract import ExtractedItem, ExtractResult
from tests.helpers import TZ

NOW = datetime(2026, 12, 20, 9, 0, tzinfo=TZ)


def read(text: str, *items: dict):
    result = ExtractResult(items=[ExtractedItem(**{"type": "deadline", **i}) for i in items])
    llm = SimpleNamespace(complete_json=lambda **_kw: result)
    kept, _ = extract.extract_from_text(llm, text=text, source="outlook:outlook:office", received=NOW, now=NOW, tz=TZ)
    return kept


def when(item) -> str:
    return f"{item.due_at.astimezone(TZ):%Y-%m-%d %H:%M}" if item.time_known else f"{item.due_at.astimezone(TZ):%Y-%m-%d}"


@pytest.mark.parametrize(("d", "text"), [
    (date(2027, 1, 4), "Due 2027-01-04"),
    (date(2027, 1, 4), "Due 4/1/2027"),
    (date(2027, 1, 4), "Due 4 January 2027"),
    (date(2027, 1, 4), "Due Jan 4, 2027"),
    (date(2027, 1, 4), "截止日期：2027年1月4日"),
    (date(2026, 9, 18), "Due Sept 18"),
])
def test_date_patterns_match_written_dates(d, text):
    assert any(re.search(p, text, re.IGNORECASE) for p in item_rules.date_patterns(d))


def test_apply_item_rules_deduplicates_identical_items():
    text = "Submit essay by 4 January 2027."
    kept = read(
        text,
        {"title": "Submit essay", "due_at": "2027-01-04", "evidence_quote": text},
        {"title": "  submit   essay ", "due_at": "2027-01-04", "evidence_quote": text},
    )
    assert len(kept) == 1
    assert when(kept[0]) == "2027-01-04"


def test_apply_item_rules_lets_ai_judgment_stand():
    text = "Guest talk on MRI safety: 15 Jan 2027, 6:30 pm, venue: V322."
    kept = read(text, {"title": "MRI safety talk", "due_at": "2027-01-15T18:30", "evidence_quote": text})
    assert len(kept) == 1
    assert kept[0].type == "deadline"
    assert kept[0].title == "MRI safety talk"
    assert when(kept[0]) == "2027-01-15 18:30"


def test_the_campus_test_set_keeps_every_true_deadline():
    from eval.item_rules_check import DEFAULT, check
    total, changed = check(DEFAULT)
    assert total >= 50 and changed == []
