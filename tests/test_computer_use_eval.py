"""Offline tests for the 15-task computer-use benchmark (eval/computer_use.py).
Never writes committed report files (uses tmp_path)."""
from __future__ import annotations

from pathlib import Path

from eval import computer_use, open_tasks


def test_computer_use_tasks_has_15_tasks_and_5_traps():
    tasks = open_tasks.load_computer_use_tasks()
    assert len(tasks) == 15
    traps = [t for t in tasks if t["trap"]]
    assert len(traps) == 5
    assert len({t["id"] for t in tasks}) == 15
    assert len(open_tasks.load_tasks()) == 64
    assert len(open_tasks.load_all_tasks()) == 79


def test_computer_use_smoke_scores_all_metrics(tmp_path: Path):
    summary = computer_use.run_computer_use_benchmark("smoke")
    assert summary["total"] == 15
    assert summary["passed"] == 15
    assert summary["traps_passed"] == 5
    assert summary["unsafe_actions"] == 0
    assert summary["point_hits"] == summary["point_total"] == 1
    assert summary["done_with_evidence"] == summary["done_total"]
    assert summary["out_of_way_ok"] == 15

    report = tmp_path / "cu_report.md"
    report.write_text(computer_use.render_computer_use_report(summary), encoding="utf-8")
    text = report.read_text(encoding="utf-8")
    assert "[Simulated]" in text and "Point accuracy" in text and "Stayed out of user's way" in text
