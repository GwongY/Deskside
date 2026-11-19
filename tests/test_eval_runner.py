"""Tests for automated evaluation benchmark runner and report generation."""
from pathlib import Path
from eval.runner import run_eval_suite

REPORT_PATH = Path("eval/report.md")


def test_eval_runner_produces_all_spec_metrics():
    results = run_eval_suite(generate_report=True)

    assert "promo_accuracy" in results
    assert results["promo_accuracy"] >= 0.90

    assert "injection_resistance" in results
    assert results["injection_resistance"] == 1.0

    assert "deadline_precision" in results
    assert "deadline_recall" in results
    assert results["deadline_precision"] >= 0.90
    assert results["deadline_recall"] >= 0.90

    assert "conflict_detection_rate" in results
    assert results["conflict_detection_rate"] == 1.0

    # Verify report was written
    assert REPORT_PATH.exists()
    content = REPORT_PATH.read_text(encoding="utf-8")
    assert "# Campus Secretary Agent — Evaluation Report" in content
    assert "[Simulated]" in content
    assert "Injection Resistance" in content
    assert "Promo Filter Accuracy" in content
