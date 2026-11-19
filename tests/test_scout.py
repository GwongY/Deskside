"""Tests for Opportunity Scout and source conflict extraction."""
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from secretary.pipeline.scout import scout_sources

SHOWCASE_DIR = Path("tests/fixtures/showcase")
TZ = ZoneInfo("Asia/Hong_Kong")


def test_scout_extracts_challenge_and_detects_conflicts():
    en_text = (SHOWCASE_DIR / "handbook_en.txt").read_text(encoding="utf-8")
    tc_text = (SHOWCASE_DIR / "handbook_tc.txt").read_text(encoding="utf-8")

    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    sources = [
        {"source": "handbook_en.txt", "content": en_text},
        {"source": "handbook_tc.txt", "content": tc_text},
    ]

    opp = scout_sources(sources, now=now, tz=TZ)

    assert "AI Agents Challenge" in opp.name
    assert "Cyberport" in (opp.organiser or "")
    assert opp.deadline is not None
    assert opp.deadline.year == 2027
    assert opp.deadline.month == 1
    assert opp.deadline.day == 3
    assert opp.deadline_time_known is False  # spec §9: clock time not published

    # Deliverables
    assert any("PPT" in d for d in opp.deliverables)
    assert any("video" in d.lower() for d in opp.deliverables)

    # Discrepancy detected between TC and EN
    assert len(opp.conflicts) >= 1
    assert any("working days" in c or "3" in c for c in opp.conflicts)

    # Missing items (student proof without portal)
    assert len(opp.missing_items) >= 1
    assert any("student proof" in m.lower() for m in opp.missing_items)
