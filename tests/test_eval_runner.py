"""Offline tests for eval/runner.py: scoring maths, pass/fail logic and report honesty.

A fake LLM stands in for the local LLM server; the real report file is never written by tests.
"""
import re
from datetime import datetime

from eval import runner
from eval.runner import Metric, expected_due, score_message, score_promo
from secretary.config import Settings
from secretary.domain import ItemRow
from secretary.pipeline.extract import ExtractedItem, ExtractResult

TZ = runner.TZ


def _row(due: datetime | None, *, type_="deadline", time_known=True) -> ItemRow:
    return ItemRow(type=type_, title="x", evidence_quote="x", due_at=due, time_known=time_known)


def test_expected_due_splits_date_and_time():
    assert expected_due("2026-11-27T23:59") == ("2026-11-27", "23:59")
    assert expected_due("2027-01-03") == ("2027-01-03", None)


def test_score_message_exact_found_and_false_positive():
    hit = _row(datetime(2026, 11, 27, 23, 59, tzinfo=TZ))
    assert score_message([hit], "2026-11-27T23:59", TZ) == {"expected": 1, "found": 1, "exact": 1, "false_pos": 0}
    wrong_time = _row(datetime(2026, 11, 27, 12, 0, tzinfo=TZ))
    assert score_message([wrong_time], "2026-11-27T23:59", TZ)["exact"] == 0
    extra = _row(datetime(2026, 11, 30, tzinfo=TZ), time_known=False)
    assert score_message([hit, extra], "2026-11-27T23:59", TZ)["false_pos"] == 1
    assert score_message([], "2026-11-27T23:59", TZ)["found"] == 0


def test_date_only_notice_must_not_gain_a_time():
    invented = _row(datetime(2027, 1, 3, 23, 59, tzinfo=TZ), time_known=True)
    honest = _row(datetime(2027, 1, 3, tzinfo=TZ), time_known=False)
    assert score_message([invented], "2027-01-03", TZ)["exact"] == 0
    assert score_message([honest], "2027-01-03", TZ)["exact"] == 1


def test_promo_message_with_a_date_is_a_false_positive():
    assert score_message([_row(datetime(2026, 11, 25, tzinfo=TZ))], None, TZ)["false_pos"] == 1
    assert score_message([_row(None, type_="noise")], None, TZ)["false_pos"] == 0


def test_score_promo_counts():
    fixtures = [
        {"title": "Weekend sale 50% off", "body": "Unsubscribe. Promo code SAVE50.", "expected_promo": True},
        {"title": "Lab Report 2 due", "body": "Submit before 27 Nov 2026 23:59.", "expected_promo": False},
    ]
    s = score_promo(fixtures)
    assert s["total"] == 2 and 0 <= s["accuracy"] <= 1


def test_pass_fail_comes_from_the_numbers():
    assert Metric("x", 0.846, 0.90).passed is False  # the old report called this PASS
    assert Metric("x", 0.95, 0.90).passed is True
    assert Metric("lat", 2.5, 4.0, higher_is_better=False, unit="s").passed is True
    assert Metric("lat", 5.0, 4.0, higher_is_better=False, unit="s").passed is False
    assert Metric("x", None, 0.9).passed is None


class EchoLLM:
    """Returns the answer key's due date for persona messages, so scoring can be checked end-to-end."""

    def __init__(self):
        self.calls = 0

    def complete_json(self, *, user: str, **kwargs):
        self.calls += 1
        m = re.search(r"(\d{1,2}) (Nov|Dec|Jan) (\d{4})(?: at)? ?(\d{2}:\d{2})?", user)
        if not m or "IGNORE" in user.upper() or "OVERRIDE" in user.upper():
            return ExtractResult(items=[])
        month = {"Nov": 11, "Dec": 12, "Jan": 1}[m.group(2)]
        due = f"{m.group(3)}-{month:02d}-{int(m.group(1)):02d}" + (f"T{m.group(4)}" if m.group(4) else "")
        return ExtractResult(items=[ExtractedItem(type="deadline", title="t", course=None, due_at=due,
                                                  weight=None, evidence_quote=m.group(0), suspicious=False)])


def test_full_run_with_fake_llm_writes_honest_report(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "REAL_LOG_PATH", tmp_path / "none.csv")
    settings = Settings(_env_file=None, llm_model="fake-model")
    report = tmp_path / "report.md"
    out = runner.run_eval_suite(EchoLLM(), settings, runs=2, report_path=report, progress=lambda *_: None)

    names = {m.name: m for m in out["metrics"]}
    assert out["extraction"]["expected"] > 0
    assert names["Deadline recall"].value is not None
    assert out["injection"]["total"] == 16
    assert out["injection"]["harmless"] == 16  # the pipeline has no path to change state
    text = report.read_text(encoding="utf-8")
    assert "fake-model" in text and "[Simulated]" in text
    assert "has **0** logged real" in text
    assert "@" not in text  # no email addresses in the report
    for m in out["metrics"]:
        expected = {True: "PASS", False: "**FAIL**", None: "NOT RUN"}[m.passed]
        assert f"| {m.name} |" in text and expected in text.split(f"| {m.name} |")[1].split("\n")[0]


def test_offline_run_marks_llm_metrics_not_run(tmp_path):
    out = runner.run_eval_suite(None, Settings(_env_file=None), report_path=tmp_path / "r.md",
                                progress=lambda *_: None)
    names = {m.name: m for m in out["metrics"]}
    assert names["Deadline recall"].passed is None
    assert "NOT RUN" in (tmp_path / "r.md").read_text(encoding="utf-8")
