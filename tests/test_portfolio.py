"""Tests for Portfolio log recording and Markdown export."""
from datetime import datetime, timezone
from secretary.domain import Opportunity
from secretary.pipeline.portfolio import export_portfolio_markdown
from secretary.store import repo
from secretary.store.db import connect


def test_portfolio_entry_and_markdown_export(tmp_path):
    conn = connect(tmp_path / "test_portfolio.db")
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)

    try:
        # Create an opportunity
        opp = Opportunity(
            name="Hong Kong AI Agents Challenge 2026/27",
            organiser="Cyberport",
            official_url="https://cyberport.hk/aiagents",
            deadline=datetime(2027, 1, 3, tzinfo=timezone.utc),
            deliverables=["PPT proposal", "Demo video"],
            status="submitted",
        )
        opp_id = repo.insert_opportunity(conn, opp)

        # Record portfolio entry
        entry_id = repo.add_portfolio_entry(
            conn,
            opportunity_id=opp_id,
            role="Solo Developer & Architect",
            outcome="submitted",
            evidence_url="https://github.com/bosco/campus-secretary",
            notes="Submitted PPT proposal and 3-minute demo video",
        )
        assert entry_id > 0

        entries = repo.list_portfolio_entries(conn)
        assert len(entries) == 1
        assert entries[0]["opportunity_name"] == "Hong Kong AI Agents Challenge 2026/27"
        assert entries[0]["role"] == "Solo Developer & Architect"

        # Generate markdown export
        md = export_portfolio_markdown(conn)
        assert "# Student Opportunity & Competition Portfolio" in md
        assert "Hong Kong AI Agents Challenge 2026/27" in md
        assert "Cyberport" in md
        assert "Solo Developer & Architect" in md
        assert "Submitted PPT proposal" in md
    finally:
        conn.close()
