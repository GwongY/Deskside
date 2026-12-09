from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from secretary.agents.ports import SqliteLmsLookupPort
from secretary.domain import ItemRow
from secretary.pipeline.deadlines import has_explicit_calendar_date, resolve_relative_date
from secretary.pipeline.extract import (
    ExtractedItem,
    ExtractResult,
    _extract_clock_time,
    extract_from_text,
    parse_due,
)
from secretary.store import repo
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
THU = datetime(2026, 12, 10, 9, 0, tzinfo=HK)  # Thursday


class _StubLLM:
    def __init__(self, items: list[ExtractedItem]) -> None:
        self.items = items
        self.last_system = ""

    def complete_json(self, *, system: str, user: str, schema, step: str, private: bool = True,
                      max_tokens: int = 2000):
        self.last_system = system
        return ExtractResult(items=self.items)


def _one(text: str, item: ExtractedItem, received: datetime = THU) -> ItemRow:
    llm = _StubLLM([item])
    items, _ = extract_from_text(llm, text=text, source="outlook:t", received=received, now=received, tz=HK)
    assert len(items) == 1
    return items[0]


# --- tests from the pasted batch ------------------------------------------------------------------

def test_parse_due_preserves_default_no_guess_and_supports_opt_in():
    assert parse_due("next Friday", tz=HK, reference=THU, evidence="due next Friday") == (None, False)
    dt, known = parse_due("next Friday", tz=HK, reference=THU, evidence="due next Friday 17:30",
                          resolve_relative=True)
    assert dt == datetime(2026, 12, 18, 17, 30, tzinfo=HK)
    assert known is True


def test_extract_recovers_hk_working_days_and_fixes_llm_holiday_error():
    # Thu 24 Dec 2026: 25 Dec (Christmas), 26 Dec (Sat), 27 Dec (Sun) skipped -> Mon 28, Tue 29
    received = datetime(2026, 12, 24, 10, 0, tzinfo=HK)
    llm = _StubLLM([ExtractedItem(type="deadline", title="Signed declaration", due_at="2026-12-26",
                                  evidence_quote="submit the signed declaration within 2 working days")])
    items, _ = extract_from_text(llm, text="Dear student, please submit the signed declaration within 2 working days.",
                                 source="outlook:dept", received=received, now=received, tz=HK)
    assert items[0].due_date == "2026-12-29"
    assert items[0].time_known is False
    assert "(Thursday)" in llm.last_system
    assert "2026-12-24" in llm.last_system  # the ISO date is still there for the model


def test_extract_recovers_cantonese_relative_date_and_clock_time_when_null():
    received = datetime(2026, 12, 10, 14, 0, tzinfo=HK)
    it = _one("各位同學，請於聽日下午5點半前交實驗報告。",
              ExtractedItem(type="deadline", title="實驗報告", due_at=None, evidence_quote="請於聽日下午5點半前交實驗報告"),
              received)
    assert it.due_at == datetime(2026, 12, 11, 17, 30, tzinfo=HK)
    assert it.time_known is True and it.due_time == "17:30"


def test_extract_never_clobbers_explicit_subject_date_when_quote_is_relative():
    it = _one("Subject: ABCT2326 Lab 4 (Due 18 Dec 2026)\n\nPlease make sure you submit by Friday at 23:59.",
              ExtractedItem(type="deadline", title="Lab 4", course="ABCT2326", due_at="2026-12-18T23:59",
                            time_known=True, evidence_quote="submit by Friday at 23:59"))
    assert it.due_date == "2026-12-18" and it.due_time == "23:59"


def test_extract_does_not_add_due_date_to_mark_or_noise():
    it = _one("Quiz 1 grades were released today; check tomorrow for solutions.",
              ExtractedItem(type="mark", title="Quiz 1 grades released", due_at=None,
                            evidence_quote="Quiz 1 grades were released today; check tomorrow"))
    assert it.due_at is None


def test_lms_lookup_port_includes_moodle(tmp_path: Path):
    conn = connect(tmp_path / "sec.db")
    src_id = repo.upsert_source(conn, "moodle", "moodle:hku")
    raw_id, _ = repo.insert_raw_item(conn, source_id=src_id, external_id="m1", fetched_at=THU,
                                     title="COMP2119 Lab 2", body_text="Due 2026-12-18", url=None,
                                     label="simulated")
    repo.insert_item(conn, raw_id, ItemRow(type="deadline", title="Lab 2", course="COMP2119",
                                           due_at=datetime(2026, 12, 18, 23, 59, tzinfo=HK), time_known=True,
                                           evidence_quote="Due 2026-12-18"), now=THU)
    match = SqliteLmsLookupPort(conn=conn, tz=HK).find_matching_lms_deadline("COMP2119", "Lab 2")
    conn.close()
    assert match is not None and match[1].startswith("2026-12-18")


# --- regression tests added in review -------------------------------------------------------------

@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("submit by Friday", date(2026, 12, 11)),
        ("submit this Friday", date(2026, 12, 11)),
        ("due next Friday", date(2026, 12, 18)),
        ("due Friday next week", date(2026, 12, 18)),
        ("due tomorrow", date(2026, 12, 11)),
        ("due the day after tomorrow", date(2026, 12, 12)),
        ("聽日交", date(2026, 12, 11)),
        ("大後日交", date(2026, 12, 13)),
        ("下星期五前交", date(2026, 12, 18)),
        ("星期五前交", date(2026, 12, 11)),
        ("registration opens tomorrow and closes next Friday", None),  # two different days: ambiguous
        ("tomorrow, i.e. Friday", date(2026, 12, 11)),                   # same day twice: fine
        ("submit by Friday 18 Dec", None),                         # explicit date wins
        ("see you next week", None),
        ("I sat the exam", None),                                  # abbreviations need this/next
    ],
)
def test_resolve_relative_date(text: str, expected: date | None):
    assert resolve_relative_date(text, THU.date()) == expected


@pytest.mark.parametrize(
    ("text", "explicit"),
    [("Due 18 Dec", True), ("Dec 18th", True), ("2026-12-18", True), ("18/12", True), ("12月18日", True),
     ("within 2 working days", False), ("at 17.30", False), ("Lab 4", False)],
)
def test_has_explicit_calendar_date(text: str, explicit: bool):
    assert has_explicit_calendar_date(text) is explicit


def test_pm_with_dots_is_a_clock_time():
    assert _extract_clock_time("by 5 p.m. tomorrow") == (17, 0)
    assert _extract_clock_time("by 9am") == (9, 0)
    assert _extract_clock_time("this afternoon") is None


def test_relative_phrase_does_not_override_an_ordinal_day_elsewhere():
    # "Friday 18th" names the day without a month; the model's 18 Dec must stand.
    it = _one("Lab 4 is due Friday 18th.\nReminder: submit by Friday.",
              ExtractedItem(type="deadline", title="Lab 4", due_at="2026-12-18", evidence_quote="submit by Friday"))
    assert it.due_date == "2026-12-18"


def test_relative_phrase_corrects_wrong_model_arithmetic():
    it = _one("Please submit the form by next Friday.",
              ExtractedItem(type="deadline", title="Form", due_at="2026-12-11",
                            evidence_quote="submit the form by next Friday"))
    assert it.due_date == "2026-12-18"


def test_extract_ports_title_fallback_is_per_pass():
    """Two items with one title in a pass are ambiguous; a later pass still restores its own items."""
    from secretary.agents.ports import PipelineExtractorPort
    from secretary.config import Settings
    from secretary.pipeline import collect as collect_mod

    a = ItemRow(type="deadline", title="Quiz", evidence_quote="Quiz on Friday", due_at=datetime(2026, 12, 11, tzinfo=HK))
    b = ItemRow(type="deadline", title="Quiz", evidence_quote="Quiz next Friday", due_at=datetime(2026, 12, 18, tzinfo=HK))
    c = ItemRow(type="deadline", title="Essay", evidence_quote="Essay due soon")
    passes = iter([([a, b, c], 0), ([c], 0)])
    row = {"kind": "outlook", "name": "outlook:t"}
    port = PipelineExtractorPort(llm=None, settings=Settings(), row=row, received=THU, now=THU)  # type: ignore[arg-type]
    orig = collect_mod.extract_from_text
    collect_mod.extract_from_text = lambda *a_, **k: next(passes)
    try:
        port.extract("Quiz on Friday. Quiz next Friday. Essay due soon", "")
        assert port.items_by_title[("deadline", "quiz")] is None
        assert port.items_by_title[("deadline", "essay")] is c
        port.extract("Essay due soon", "", repair_feedback=[{"code": "invalid_due_at_format"}])
        assert port.items_by_title[("deadline", "essay")] is c
    finally:
        collect_mod.extract_from_text = orig
