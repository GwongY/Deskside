"""Tests for Opportunity Checker: eligibility, clash detection, and fit scoring."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from secretary.domain import Opportunity
from secretary.pipeline.check import check_opportunity

TZ = ZoneInfo("Asia/Hong_Kong")


def test_check_opportunity_eligibility_clash_and_fit():
    opp_deadline = datetime(2027, 1, 3, 23, 59, tzinfo=TZ)
    opp = Opportunity(
        name="Hong Kong AI Agents Challenge 2026/27",
        organiser="Cyberport",
        deadline=opp_deadline,
        eligibility=["Open Challenge – Student Stream: Full-time tertiary students in Hong Kong"],
        deliverables=["PPT proposal", "Demo video"],
        conflicts=["TC 3 working days vs EN 5 working days"],
        missing_items=["Student proof upload channel"],
    )

    profile = {
        "name": "Bosco Leung",
        "role": "student",
        "full_time": "true",
        "institution": "PolyU",
        "programme": "BSc in Radiography",
        "interests": "AI, agents, hackathons",
    }

    existing_deadlines = [
        {
            "title": "Techathon Slide Deck",
            "due_at": datetime(2027, 1, 11, 23, 59, tzinfo=TZ),
        }
    ]

    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    evaluated = check_opportunity(opp, profile=profile, existing_deadlines=existing_deadlines, now=now)

    # 1. Fit score & reason
    assert evaluated.fit_score is not None
    assert evaluated.fit_score >= 0.90
    assert "Student Stream fits" in (evaluated.fit_reason or "")

    # 2. Clash detection: flags clash with Techathon on 11 Jan
    assert len(evaluated.conflicts) >= 2
    assert any("Techathon" in c and "clash" in c.lower() for c in evaluated.conflicts)
