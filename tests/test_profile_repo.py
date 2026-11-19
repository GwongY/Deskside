"""Tests for profile and opportunity store repo."""
from datetime import datetime, timezone
from secretary.domain import Opportunity
from secretary.store import repo
from secretary.store.db import connect


def test_profile_crud(tmp_path):
    conn = connect(tmp_path / "test.db")
    try:
        assert repo.get_profile(conn) == {}
        repo.set_profile(conn, {
            "name": "Bosco",
            "programme": "BSc Radiography",
            "year": "3",
            "interests": "AI, hackathons, medical imaging",
        })
        prof = repo.get_profile(conn)
        assert prof["name"] == "Bosco"
        assert prof["programme"] == "BSc Radiography"
        assert prof["year"] == "3"

        # Update key
        repo.set_profile(conn, {"year": "4"})
        assert repo.get_profile(conn)["year"] == "4"
    finally:
        conn.close()


def test_opportunity_crud(tmp_path):
    conn = connect(tmp_path / "test.db")
    try:
        now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
        opp = Opportunity(
            name="HK AI Agents Challenge 2026",
            organiser="Cyberport",
            official_url="https://cyberport.hk/aiagents",
            deadline=now,
            deadline_time_known=False,
            eligibility=["tertiary student", "Hong Kong resident"],
            deliverables=["PPT proposal", "Demo video"],
            prizes=["Cash HKD 50,000", "Incubation fast-track"],
            conflicts=["TC handbook 3 working days vs EN handbook 5 working days"],
            missing_items=["student proof upload channel"],
            fit_score=0.95,
            fit_reason="Fits AI interest and student status",
            status="new",
        )
        opp_id = repo.insert_opportunity(conn, opp)
        assert opp_id > 0

        fetched = repo.get_opportunity(conn, opp_id)
        assert fetched is not None
        assert fetched.name == "HK AI Agents Challenge 2026"
        assert fetched.deliverables == ["PPT proposal", "Demo video"]
        assert fetched.fit_score == 0.95
        assert fetched.conflicts[0].startswith("TC handbook")

        repo.update_opportunity_status(conn, opp_id, "interested")
        assert repo.get_opportunity(conn, opp_id).status == "interested"

        opps = repo.list_opportunities(conn, status="interested")
        assert len(opps) == 1
        assert opps[0].id == opp_id
    finally:
        conn.close()
