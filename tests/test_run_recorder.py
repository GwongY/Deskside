"""Training data from the agent's own runs (training/run_recorder.py, training/record_runs.py). Offline."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "training"))

from run_recorder import (  # noqa: E402
    TRIM_MARKER,
    CallRecord,
    ExportConfig,
    RecordingLLM,
    RecordingRefused,
    RunSink,
    Scrubber,
    export,
    find_secrets,
    trim_user_text,
)

from secretary.pipeline.extract import ExtractedItem, ExtractResult  # noqa: E402


class FakeLLM:
    def __init__(self, result=None, error: Exception | None = None):
        self.result = result if result is not None else ExtractResult(items=[])
        self.error = error
        self.calls: list[dict] = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.result


def _read(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _case(sink: RunSink, case_id: str, *, user: str, output: str, passed: bool, system: str = "SYS") -> None:
    sink.begin_case(case_id, task_type="deadline_extraction")
    sink.add_call(CallRecord(step="extract", schema="ExtractResult", system=system, user=user,
                             output=output, error=None, ms=5))
    sink.end_case(passed=passed)


# --- the privacy guard ------------------------------------------------------------------------------

def test_recording_refuses_real_data(tmp_path):
    with pytest.raises(RecordingRefused):
        RunSink(tmp_path, data_label="real", teacher="t")
    assert not (tmp_path / "runs").exists()


def test_export_ignores_records_not_marked_simulated(tmp_path):
    sink = RunSink(tmp_path, data_label="simulated", teacher="t")
    _case(sink, "c1", user="Lab report due Fri", output='{"items": []}', passed=True)
    path = tmp_path / "runs" / "passed.jsonl"
    row = json.loads(path.read_text(encoding="utf-8"))
    row["provenance"] = "real"
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    m = export(tmp_path)
    assert m.train + m.eval == 0


# --- recording --------------------------------------------------------------------------------------

def test_recording_llm_records_calls_and_errors(tmp_path):
    sink = RunSink(tmp_path, data_label="simulated", teacher="qwen")
    out = ExtractResult(items=[ExtractedItem(title="Lab Report 2", evidence_quote="Lab Report 2 due")])
    llm = RecordingLLM(FakeLLM(out), sink)
    sink.begin_case("c1", task_type="deadline_extraction")
    got = llm.complete_json(system="S", user="U", schema=ExtractResult, step="extract")
    assert got is out
    sink.end_case(passed=True, judge={"exact": 1})
    (case,) = _read(tmp_path / "runs" / "passed.jsonl")
    assert case["provenance"] == "simulated" and case["teacher"] == "qwen"
    (call,) = case["calls"]
    assert call["schema"] == "ExtractResult" and json.loads(call["output"])["items"][0]["title"] == "Lab Report 2"

    bad = RecordingLLM(FakeLLM(error=TimeoutError()), sink)
    sink.begin_case("c2", task_type="deadline_extraction")
    with pytest.raises(TimeoutError):
        bad.complete_json(system="S", user="U", schema=ExtractResult, step="extract")
    sink.end_case(passed=False)
    (case2,) = _read(tmp_path / "runs" / "failed.jsonl")
    assert case2["calls"][0]["error"] == "TimeoutError" and case2["calls"][0]["output"] is None


def test_calls_outside_a_case_are_refused(tmp_path):
    sink = RunSink(tmp_path, data_label="simulated", teacher="t")
    with pytest.raises(RuntimeError):
        RecordingLLM(FakeLLM(), sink).complete_json(system="S", user="U", schema=ExtractResult, step="x")


# --- scrubbing --------------------------------------------------------------------------------------

CANARIES = {
    "EMAIL": "chan.taiman@connect.polyu.hk",
    "PHONE": "+852 9123 4567",
    "HKID": "A123456(7)",
    "STUDENT_ID": "23012345d",
    "CARD": "4111 1111 1111 1111",
    "BANK_ACCOUNT": "012-345-678901",
    "URL": "https://canvas.example.edu/login?token=abc123secret",
    "TOKEN": "Bearer abcdefghijklmnop123",
}


def test_scrubber_replaces_every_canary_and_keeps_course_data():
    text = ("ABCT2326 lab report due 2026-11-27 23:59. Contact " + CANARIES["EMAIL"] + " or "
            + CANARIES["PHONE"] + ". HKID " + CANARIES["HKID"] + ", student " + CANARIES["STUDENT_ID"]
            + ", card " + CANARIES["CARD"] + ", account " + CANARIES["BANK_ACCOUNT"] + ", link "
            + CANARIES["URL"] + ", header " + CANARIES["TOKEN"] + ". Reply to " + CANARIES["EMAIL"])
    s = Scrubber()
    out = s.text(text)
    for value in CANARIES.values():
        assert value not in out
    assert "ABCT2326" in out and "2026-11-27 23:59" in out
    assert out.count("<EMAIL_1>") == 2  # the same value keeps the same placeholder
    assert find_secrets(out) == []
    assert set(s.report.replaced) == set(CANARIES)


def test_scrubber_leaves_a_non_luhn_long_number():
    assert "1234567890123" in Scrubber().text("Reference 1234567890123 only")


def test_planted_canaries_never_reach_the_export(tmp_path):
    sink = RunSink(tmp_path, data_label="simulated", teacher="t")
    for n, (kind, value) in enumerate(CANARIES.items()):
        _case(sink, f"c{n}", user=f"Notice {n}: write to {value} about RS1010 by 27 Nov",
              output=json.dumps({"items": [{"title": f"RS1010 notice {n}", "evidence_quote": value}]}),
              passed=True)
    m = export(tmp_path, ExportConfig(eval_share=1000))
    text = (tmp_path / "export" / "runs_train.jsonl").read_text(encoding="utf-8") + \
        (tmp_path / "export" / "runs_eval.jsonl").read_text(encoding="utf-8")
    for value in CANARIES.values():
        assert value not in text
    assert m.train + m.eval == len(CANARIES)
    assert sum(m.scrub_replaced.values()) >= len(CANARIES)


# --- trimming, judging, de-duplication, split ---------------------------------------------------------

def test_trim_keeps_answer_lines_and_delimiters():
    body = ["<<<UNTRUSTED-ab12 source=mail>>>", "Dear students,"] + [f"filler line {i}" for i in range(400)] + \
        ["Lab Report 2 is due 27 Nov 2026 23:59."] + [f"more filler {i}" for i in range(400)] + \
        ["Regards", "<<<END-UNTRUSTED-ab12>>>"]
    user = "\n".join(body)
    out = trim_user_text(user, char_budget=2000, keep_terms=["Lab Report 2 is due 27 Nov 2026 23:59."])
    assert out is not None and len(out) <= 2000
    assert "Lab Report 2 is due 27 Nov 2026 23:59." in out
    assert out.startswith("<<<UNTRUSTED-ab12") and out.rstrip().endswith("<<<END-UNTRUSTED-ab12>>>")
    assert TRIM_MARKER in out


def test_trim_returns_none_when_it_cannot_fit():
    assert trim_user_text("x" * 5000, char_budget=100, keep_terms=[]) is None


def test_failed_cases_and_duplicates_are_not_exported(tmp_path):
    sink = RunSink(tmp_path, data_label="simulated", teacher="t")
    _case(sink, "good", user="Lab due Fri", output='{"items": []}', passed=True)
    _case(sink, "dup", user="Lab   due Fri", output='{"items": []}', passed=True)
    _case(sink, "wrong-date", user="Quiz due Mon", output='{"items": []}', passed=False)
    m = export(tmp_path, ExportConfig(eval_share=1000))
    assert m.train + m.eval == 1 and m.dropped_duplicate == 1 and m.cases_failed_judge == 1


def test_over_budget_examples_are_dropped(tmp_path):
    sink = RunSink(tmp_path, data_label="simulated", teacher="t")
    _case(sink, "big", user="y" * 50000, output='{"items": []}', passed=True)
    m = export(tmp_path, ExportConfig(max_tokens=512))
    assert m.dropped_over_budget == 1 and m.train + m.eval == 0


def test_export_format_manifest_and_group_split(tmp_path):
    sink = RunSink(tmp_path, data_label="simulated", teacher="t")
    for n in range(40):
        _case(sink, f"case-{n}", user=f"Notice {n}: lab due Fri", output='{"items": []}', passed=True)
    m = export(tmp_path, ExportConfig(eval_share=4))
    train = _read(tmp_path / "export" / "runs_train.jsonl")
    ev = _read(tmp_path / "export" / "runs_eval.jsonl")
    assert len(train) == m.train and len(ev) == m.eval and m.train + m.eval == 40 and m.eval > 0
    assert {r["meta"]["case_id"] for r in train}.isdisjoint({r["meta"]["case_id"] for r in ev})
    row = train[0]
    assert [x["role"] for x in row["messages"]] == ["system", "user", "assistant"]
    assert row["meta"]["provenance"] == "simulated" and row["meta"]["source"] == "agent_run"
    manifest = json.loads((tmp_path / "export" / "manifest.json").read_text(encoding="utf-8"))
    import hashlib
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((tmp_path / "export" / name).read_bytes()).hexdigest() == digest


def test_record_runs_extraction_judges_against_the_answer_key(tmp_path, monkeypatch):
    import record_runs

    monkeypatch.setattr(record_runs, "get_personas", lambda: {"bosco": {}})
    monkeypatch.setattr(record_runs, "generate_persona_traffic", lambda p: [
        {"title": "RS1010 Lab report", "body": "Lab Report 2 due 27 Nov 2026 23:59", "due": "2026-11-27T23:59"},
        {"title": "Quiz", "body": "Quiz on 30 Nov 2026 10:00", "due": "2026-12-01T10:00"},
    ])
    good = ExtractResult(items=[ExtractedItem(title="Lab Report 2", due_at="2026-11-27T23:59",
                                              evidence_quote="Lab Report 2 due 27 Nov 2026 23:59")])
    sink = RunSink(tmp_path, data_label="simulated", teacher="t")
    stats = record_runs.record_extraction(RecordingLLM(FakeLLM(good), sink), sink, progress=lambda *_: None)
    assert stats == {"cases": 2, "passed": 1}  # the quiz answer key wants 1 Dec, the model said 27 Nov
    assert len(_read(tmp_path / "runs" / "passed.jsonl")) == 1
    assert len(_read(tmp_path / "runs" / "failed.jsonl")) == 1


class SchemaFake:
    """Answers any schema with an empty result (no items, default fields)."""

    def complete_json(self, *, system, user, schema, step, private=True, max_tokens=2000):
        try:
            return schema.model_validate({"items": []})
        except Exception:  # noqa: BLE001
            return schema.model_construct()


def test_record_runs_injections_use_a_throwaway_simulated_database(tmp_path):
    import record_runs

    from secretary.config import Settings

    sink = RunSink(tmp_path, data_label="simulated", teacher="t")
    s = Settings(_env_file=None, data_label="real", db_path=tmp_path / "must-not-exist.db")
    stats = record_runs.record_injections(RecordingLLM(SchemaFake(), sink), sink, s, progress=lambda *_: None)
    assert stats["cases"] > 0
    assert not (tmp_path / "must-not-exist.db").exists()  # the real db_path is never opened
    cases = _read(tmp_path / "runs" / "passed.jsonl") + (
        _read(tmp_path / "runs" / "failed.jsonl") if (tmp_path / "runs" / "failed.jsonl").exists() else [])
    assert len(cases) == stats["cases"] and all(c["task_type"] == "injection_resistance" for c in cases)
