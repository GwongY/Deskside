"""Tests for Workload Planner and Suggested Work Blocks."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from secretary.pipeline.plan import compute_workload_plan

TZ = ZoneInfo("Asia/Hong_Kong")


def test_compute_workload_plan_clashes_and_blocks():
    now = datetime(2026, 11, 20, 9, 0, tzinfo=TZ)

    items = [
        {
            "id": 1,
            "title": "Lab Report 2",
            "course": "RS1010",
            "due_at": datetime(2026, 11, 27, 23, 59, tzinfo=TZ),
            "weight": "20%",
        },
        {
            "id": 2,
            "title": "Anatomy Quiz 3",
            "course": "RS1020",
            "due_at": datetime(2026, 11, 28, 12, 0, tzinfo=TZ),
            "weight": "15%",
        },
        {
            "id": 3,
            "title": "Radiation Science Problem Set",
            "course": "RS1030",
            "due_at": datetime(2026, 11, 30, 18, 0, tzinfo=TZ),
            "weight": "10%",
        },
    ]

    report = compute_workload_plan(items, start_dt=now, days=14)

    assert report["items_count"] == 3
    assert report["load_level"] in ("moderate", "heavy")

    # Clashes: Lab Report 2 and Anatomy Quiz 3 are within ~12 hours of each other
    assert len(report["clashes"]) >= 1
    assert "Lab Report 2" in report["clashes"][0]
    assert "Anatomy Quiz 3" in report["clashes"][0]

    # Suggested work blocks: prep sessions before deadlines
    assert len(report["suggested_blocks"]) >= 2
    block = report["suggested_blocks"][0]
    assert "Prep: Lab Report 2" in block["title"]
    assert block["duration_hours"] == 2
