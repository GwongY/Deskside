"""Phase 5 tests: opportunity eligibility engine and timetable-aware crunch planner."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from secretary.bot import commands
from secretary.domain import Opportunity
from secretary.pipeline.opportunities import (
    evaluate_eligibility,
    parse_eligibility_rules,
    rank_opportunities_with_eligibility,
)
from secretary.pipeline.plan import (
    compute_workload_plan,
    detect_crunch_clusters,
    export_study_blocks_ics,
    parse_timetable_ics,
)
from secretary.store import repo

TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 11, 18, 9, 0, tzinfo=TZ)


def test_eligibility_engine_evaluates_and_sorts_ineligible_to_bottom(conn):
    repo.set_profile(
        conn,
        {
            "degree_level": "BSc Undergraduate",
            "year": "Year 1",
            "major": "Radiography",
            "gpa": "3.60",
        },
    )

    elig_id = repo.insert_opportunity(
        conn,
        Opportunity(
            name="UG MedTech Challenge",
            eligibility=["Full-time undergraduate students in Year 1-3, min GPA 3.2"],
            fit_score=0.70,
            deadline=NOW + timedelta(days=10),
        ),
    )
    inelig_id = repo.insert_opportunity(
        conn,
        Opportunity(
            name="Senior Postgraduate Grant",
            eligibility=["Postgraduate PhD students only, min GPA 3.8"],
            fit_score=0.95,
            deadline=NOW + timedelta(days=8),
        ),
    )
    check_id = repo.insert_opportunity(
        conn,
        Opportunity(
            name="Open Campus Idea Jam",
            eligibility=["Open to creative teams"],
            fit_score=0.80,
            deadline=NOW + timedelta(days=12),
        ),
    )

    profile = repo.get_profile(conn)
    ranked = rank_opportunities_with_eligibility(repo.list_opportunities(conn), profile)
    assert [o.id for o, _ in ranked] == [elig_id, check_id, inelig_id]
    assert ranked[0][1].badge.startswith("✅ Eligible")
    assert ranked[1][1].badge.startswith("⚠️ Check Eligibility")
    assert ranked[2][1].badge.startswith("❌ Ineligible")

    opps_reply = commands.cmd_opps(conn, now=NOW)
    assert "✅ Eligible" in opps_reply
    assert "❌ Ineligible" in opps_reply
    assert opps_reply.index("UG MedTech Challenge") < opps_reply.index("Senior Postgraduate Grant")
    assert "✅ Eligible" in commands.cmd_opp(conn, elig_id)

    # Ambiguous profile -> Check Eligibility
    v_missing = evaluate_eligibility(parse_eligibility_rules(["Year 2 Computer Science students"]), {})
    assert v_missing.status == "check"


def test_timetable_ics_and_non_overlapping_crunch_planner():
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "BEGIN:VEVENT\r\n"
        "SUMMARY:COMP2011 Lecture\r\n"
        "DTSTART:20261119T140000\r\n"
        "DTEND:20261119T160000\r\n"
        "RRULE:FREQ=WEEKLY;BYDAY=TH\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    ).encode("utf-8")

    busy = parse_timetable_ics(ics, start_dt=NOW, days=14)
    assert len(busy) == 2  # Thu Nov 19 and Thu Nov 26
    assert busy[0][0] == datetime(2026, 11, 19, 14, 0, tzinfo=TZ)

    items = [
        {"id": 1, "title": "Lab 1", "course": "COMP2011", "due_at": datetime(2026, 11, 20, 23, 59, tzinfo=TZ)},
        {"id": 2, "title": "Quiz 2", "course": "RS1010", "due_at": datetime(2026, 11, 21, 18, 0, tzinfo=TZ)},
        {"id": 3, "title": "Essay 3", "course": "AMA1110", "due_at": datetime(2026, 11, 22, 23, 59, tzinfo=TZ)},
    ]
    clusters = detect_crunch_clusters(items, window_hours=72.0)
    assert len(clusters) == 1
    assert clusters[0]["count"] == 3

    report = compute_workload_plan(items, start_dt=NOW, days=14, busy_slots=busy)
    assert len(report["crunch_clusters"]) == 1
    blocks = report["suggested_blocks"]
    assert len(blocks) == 3

    # Assert study blocks do not overlap class slots or each other
    for b in blocks:
        b_start = b["block_start"]
        b_end = b_start + timedelta(hours=b["duration_hours"])
        for c_start, c_end, _ in busy:
            assert not (b_start < c_end and b_end > c_start)
    for i in range(len(blocks)):
        for j in range(i + 1, len(blocks)):
            a0 = blocks[i]["block_start"]
            a1 = a0 + timedelta(hours=blocks[i]["duration_hours"])
            b0 = blocks[j]["block_start"]
            b1 = b0 + timedelta(hours=blocks[j]["duration_hours"])
            assert not (a0 < b1 and a1 > b0)

    bundle = export_study_blocks_ics(blocks, now=NOW).decode("utf-8")
    assert bundle.count("BEGIN:VEVENT") == 3
    assert "Prep: Lab 1" in bundle
