"""Workload planner: analyzes deadlines, detects deadline clusters, and suggests work blocks."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any


def compute_workload_plan(
    items: list[dict[str, Any]],
    *,
    start_dt: datetime,
    days: int = 7,
) -> dict[str, Any]:
    """Compute workload level, identify clashing deadlines, and suggest preparation blocks."""
    end_dt = start_dt + timedelta(days=days)

    # Filter deadlines within window
    active_items = []
    for item in items:
        due = item.get("due_at")
        if due and start_dt <= due <= end_dt:
            active_items.append(item)

    active_items.sort(key=lambda x: x["due_at"])
    count = len(active_items)

    # Determine load level
    if count >= 4:
        load_level = "heavy"
    elif count >= 2:
        load_level = "moderate"
    elif count == 1:
        load_level = "light"
    else:
        load_level = "clear"

    # Clash detection: any two deadlines within 24 hours of each other
    clashes: list[str] = []
    for i in range(len(active_items)):
        for j in range(i + 1, len(active_items)):
            a = active_items[i]
            b = active_items[j]
            diff_hours = abs((a["due_at"] - b["due_at"]).total_seconds()) / 3600.0
            if diff_hours <= 36.0:
                a_time = a["due_at"].strftime("%d %b %H:%M")
                b_time = b["due_at"].strftime("%d %b %H:%M")
                clashes.append(
                    f"Clash: '{a['title']}' ({a_time}) and '{b['title']}' ({b_time}) are within {int(diff_hours)} hours."
                )

    # Suggested work blocks: 2-hour focused study blocks scheduled 1-2 days before due date
    suggested_blocks: list[dict[str, Any]] = []
    for item in active_items:
        due = item["due_at"]
        prep_time = due - timedelta(days=1)
        # Schedule between 14:00 - 16:00
        block_start = prep_time.replace(hour=14, minute=0, second=0, microsecond=0)
        suggested_blocks.append({
            "title": f"Prep: {item['title']}",
            "course": item.get("course"),
            "target_deadline": item["title"],
            "block_start": block_start,
            "duration_hours": 2,
        })

    return {
        "start_date": start_dt,
        "end_date": end_dt,
        "items_count": count,
        "load_level": load_level,
        "clashes": clashes,
        "suggested_blocks": suggested_blocks,
    }
