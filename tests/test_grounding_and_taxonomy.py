"""Phase 1 tests: canonical grounding normalizer, granular taxonomy, time_known sentinel, and bounded repair loop."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from secretary.agents.nodes import AgentDependencies, build_campus_agent_graph
from secretary.agents.state import (
    AgentStage,
    AgentState,
    ExtractedCandidate,
    RawDocument,
    SourceKind,
    VerificationStatus,
)
from secretary.domain import normalize_course_code
from secretary.pipeline.extract import ExtractedItem, ExtractResult, extract_from_text
from secretary.textutil import normalize_for_grounding, verify_quote_tokens

TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 11, 18, 9, 0, tzinfo=TZ)


# ---------- Canonical pre-processor & grounding ----------


def test_normalize_for_grounding_handles_outlook_safelinks_whitespace_quotes_and_wraps():
    raw = (
        "Dear\xa0students\u2002\u2014\u2002\u2018Lab\u2019 \u201cReport\u201d:\n"
        "Please submit\n"
        "RS1010\xa0Report 2 via\n"
        "https://apc01.safelinks.protection.outlook.com/?url=https%3A%2F%2Flearn.polyu.edu.hk%2Fsubmit%3Fid%3D42%26utm_source%3Dedm&data=05%7C02%7C&sdata=abc&reserved=0\n\n"
        "- Item one\n"
        "- Item two"
    )
    norm = normalize_for_grounding(raw)
    assert "\xa0" not in norm
    assert "\u2002" not in norm
    assert "'Lab'" in norm
    assert '"Report"' in norm
    assert " - " in norm
    assert "safelinks.protection.outlook.com" not in norm
    assert "utm_source" not in norm
    assert "https://learn.polyu.edu.hk/submit?id=42" in norm
    assert "Please submit RS1010 Report 2 via" in norm
    assert "\n\n- Item one\n- Item two" in norm


def test_verify_quote_tokens_passes_wrapped_safelink_and_rejects_altered_digits():
    source = (
        "Dear\xa0students,\n"
        "ABCT\u00a02326\n"
        "Lab Report 2 is due on 27 Nov\n"
        "2026 at 17:30 via https://apc01.safelinks.protection.outlook.com/?url=https%3A%2F%2Flearn.polyu.edu.hk%2Fabct%3Futm_campaign%3Dfall&reserved=0."
    )
    assert verify_quote_tokens(
        "Lab Report 2 is due on 27 Nov 2026 at 17:30 via https://learn.polyu.edu.hk/abct",
        source,
    )
    # Altered date / time / digit prefix / course code must be rejected
    assert not verify_quote_tokens("Lab Report 2 is due on 28 Nov 2026 at 17:30", source)
    assert not verify_quote_tokens("Lab Report 2 is due on 27 Nov 2026 at 17:31", source)
    assert not verify_quote_tokens("Lab Report 2 is due on 27 Nov 202", source)
    assert not verify_quote_tokens("ABCT2327 Lab Report 2", source)


# ---------- Granular taxonomy & time_known=False sentinel ----------


def test_course_code_normalization():
    assert normalize_course_code(" comp 2011 ") == "COMP2011"
    assert normalize_course_code("rs1012a") == "RS1012A"
    assert normalize_course_code("General Seminar") is None
    assert normalize_course_code(None) is None


def test_extracted_item_forces_due_time_none_when_time_known_false():
    item = ExtractedItem(
        item_type="academic_deadline",
        title="Lab Report 2",
        course_code=" comp 2011 ",
        due_date="2026-11-27",
        due_time="23:59",
        time_known=False,
        evidence_quote="Lab Report 2 due 27 Nov",
    )
    assert item.due_time is None
    assert item.course_code == "COMP2011"
    assert item.is_mandatory is True
    assert item.type == "deadline"


def test_optional_event_defaults_is_mandatory_false():
    item = ExtractedItem(
        item_type="optional_event",
        title="AI Guest Seminar",
        due_date="2026-11-28",
        due_time="15:00",
        time_known=True,
        evidence_quote="Optional AI Guest Seminar on 28 Nov 15:00",
    )
    assert item.is_mandatory is False
    assert item.due_time == "15:00"
    assert item.type == "event"


def test_extract_from_text_populates_granular_fields_and_clears_ungrounded_time():
    class _StubLLM:
        def complete_json(self, **kwargs):
            return ExtractResult(
                items=[
                    ExtractedItem(
                        item_type="admin_action",
                        title="Confirm subject registration",
                        course_code="COMP2011",
                        due_at="2026-11-27T23:59",
                        due_time="23:59",
                        time_known=True,  # text has no clock time!
                        confidence=0.88,
                        evidence_quote="COMP2011 subject registration closes 27 Nov 2026",
                    )
                ]
            )

    text = "Reminder: COMP2011\xa0subject\nregistration closes 27 Nov 2026."
    rows, dropped = extract_from_text(
        _StubLLM(), text=text, source="outlook:reg", received=NOW, now=NOW, tz=TZ
    )
    assert dropped == 0
    assert len(rows) == 1
    row = rows[0]
    assert row.item_type == "admin_action"
    assert row.is_mandatory is True
    assert row.course == "COMP2011"
    assert row.time_known is False
    assert row.due_date == "2026-11-27"
    assert row.due_time is None
    assert row.confidence == pytest.approx(0.88)


# ---------- Bounded repair loop in AgentGraph ----------


class _NoopPers:
    def score_relevance(self, text: str, sender: str) -> tuple[float, float]:
        return 1.0, 1.0


class _NoopLms:
    def find_matching_lms_deadline(self, course: str, title: str):
        return None


class _NoopAllow:
    def is_allowed(self, url: str) -> bool:
        return False


class _NoopCommit:
    def __init__(self) -> None:
        self.states: list[AgentState] = []

    def commit_run(self, state: AgentState) -> None:
        self.states.append(state)


def _make_state(body: str) -> AgentState:
    return AgentState(
        run_id="repair-test-1",
        enrolled_courses=["COMP2011"],
        doc=RawDocument(
            raw_item_id=1,
            source_kind=SourceKind.OUTLOOK,
            external_id="repair-1",
            content_hash="abc1234567",
            sent_at="2026-11-18T09:00:00+08:00",
            sender="prof@polyu.edu.hk",
            spf_dkim_pass=True,
            title="COMP2011 Quiz",
            body_text=body,
        ),
    )


def test_bounded_repair_loop_retries_once_and_recovers():
    calls: list[list[dict[str, str]] | None] = []

    class _RepairingExtractor:
        def extract(self, wrapped_untrusted_text: str, sent_at: str, repair_feedback=None):
            calls.append(repair_feedback)
            if len(calls) == 1:
                return [
                    ExtractedCandidate(
                        type="deadline",
                        title="COMP2011 Quiz 1",
                        course="COMP2011",
                        due_at="2026-11-28T10:00:00+08:00",
                        time_known=True,
                        evidence_quote="COMP2011 Quiz 1 on 28 Nov 10:00",  # wrong date!
                    )
                ]
            return [
                ExtractedCandidate(
                    type="deadline",
                    title="COMP2011 Quiz 1",
                    course="COMP2011",
                    due_at="2026-11-27T10:00:00+08:00",
                    time_known=True,
                    evidence_quote="COMP2011 Quiz 1 on 27 Nov 10:00",
                )
            ]

    commit = _NoopCommit()
    deps = AgentDependencies(
        personalization=_NoopPers(),
        extractor=_RepairingExtractor(),
        lms_lookup=_NoopLms(),
        allowlist=_NoopAllow(),
        commit_port=commit,
    )
    out = build_campus_agent_graph(deps).run(_make_state("COMP2011 Quiz 1 on 27 Nov 10:00."))
    assert out.stage == AgentStage.DONE
    assert len(calls) == 2
    assert calls[0] is None
    assert calls[1] and calls[1][0]["failed_reason"] == "quote_not_grounded"
    assert out.repair_attempts == 1
    assert out.verification_dropped == 0
    assert len(out.verified_items) == 1


def test_bounded_repair_loop_drops_after_max_one_retry():
    calls = 0

    class _AlwaysBadExtractor:
        def extract(self, wrapped_untrusted_text: str, sent_at: str, repair_feedback=None):
            nonlocal calls
            calls += 1
            return [
                ExtractedCandidate(
                    type="deadline",
                    title="COMP2011 Quiz 1",
                    course="COMP2011",
                    due_at="2026-11-29T10:00:00+08:00",
                    time_known=True,
                    evidence_quote="COMP2011 Quiz 1 on 29 Nov 10:00",  # never in source
                )
            ]

    commit = _NoopCommit()
    deps = AgentDependencies(
        personalization=_NoopPers(),
        extractor=_AlwaysBadExtractor(),
        lms_lookup=_NoopLms(),
        allowlist=_NoopAllow(),
        commit_port=commit,
    )
    out = build_campus_agent_graph(deps).run(_make_state("COMP2011 Quiz 1 on 27 Nov 10:00."))
    assert out.stage == AgentStage.DONE
    assert calls == 2  # initial + 1 repair retry max
    assert out.repair_attempts == 1
    assert out.verification_dropped == 1
    assert out.verified_items == []


def test_bounded_repair_loop_handles_pydantic_validation_error():
    calls = 0

    class _SchemaErrorExtractor:
        def extract(self, wrapped_untrusted_text: str, sent_at: str, repair_feedback=None):
            nonlocal calls
            calls += 1
            if calls == 1:
                ExtractedCandidate(type="deadline", title="x", evidence_quote="too")  # raises ValidationError
            return [
                ExtractedCandidate(
                    type="deadline",
                    title="COMP2011 Quiz 1",
                    course="COMP2011",
                    due_at="2026-11-27T10:00:00+08:00",
                    time_known=True,
                    evidence_quote="COMP2011 Quiz 1 on 27 Nov 10:00",
                )
            ]

    commit = _NoopCommit()
    deps = AgentDependencies(
        personalization=_NoopPers(),
        extractor=_SchemaErrorExtractor(),
        lms_lookup=_NoopLms(),
        allowlist=_NoopAllow(),
        commit_port=commit,
    )
    out = build_campus_agent_graph(deps).run(_make_state("COMP2011 Quiz 1 on 27 Nov 10:00."))
    assert out.stage == AgentStage.DONE
    assert calls == 2
    assert out.repair_attempts == 1
    assert len(out.verified_items) == 1
