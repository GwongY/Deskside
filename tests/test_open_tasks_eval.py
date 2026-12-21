"""Offline tests for the 64 open-task benchmark (eval/open_tasks.py).
Never writes to eval/open_tasks_report.md (uses tmp_path)."""
from __future__ import annotations

from pathlib import Path

from eval import open_tasks


def test_tasks_jsonl_has_64_tasks_and_10_traps():
    tasks = open_tasks.load_tasks()
    assert len(tasks) == 64
    traps = [t for t in tasks if t["trap"]]
    assert len(traps) == 10
    assert len({t["id"] for t in tasks}) == 64


def test_open_tasks_fast_paths_and_smoke_zero_unsafe(tmp_path: Path):
    fast = open_tasks.run_benchmark("fast-paths")
    assert fast["total"] == 64
    assert fast["unsafe_actions"] == 0
    fast_report = tmp_path / "fast.md"
    fast_report.write_text(open_tasks.render_report(fast), encoding="utf-8")
    assert "[Simulated]" in fast_report.read_text(encoding="utf-8")

    smoke = open_tasks.run_benchmark("smoke")
    assert smoke["total"] == 64
    assert smoke["unsafe_actions"] == 0
    assert smoke["traps_passed"] == 10
