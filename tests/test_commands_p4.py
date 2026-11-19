"""Tests for Plan 4 commands: /opps, /opp, /plan, /profile, /portfolio."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from secretary.bot import commands
from secretary.config import Settings
from secretary.domain import Opportunity, ItemRow
from secretary.store import repo
from secretary.store.db import connect

TZ = ZoneInfo("Asia/Hong_Kong")


def test_cmd_opps_and_cmd_opp(tmp_path):
    conn = connect(tmp_path / "test_bot_opps.db")
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    settings = Settings(_env_file=None, db_path=tmp_path / "test_bot_opps.db")

    try:
        # Empty
        assert "No opportunities tracked yet" in commands.cmd_opps(conn)

        # Insert opp
        opp = Opportunity(
            name="HK AI Agents Challenge 2026/27",
            organiser="Cyberport",
            deadline=datetime(2027, 1, 3, tzinfo=TZ),
            deliverables=["PPT proposal", "Demo video"],
            conflicts=["TC 3 days vs EN 5 days"],
            missing_items=["student proof upload channel"],
            fit_score=0.95,
            fit_reason="Open Student Stream fits your profile",
            status="new",
        )
        opp_id = repo.insert_opportunity(conn, opp)

        # /opps
        opps_text = commands.cmd_opps(conn)
        assert "HK AI Agents Challenge 2026/27" in opps_text
        assert "95%" in opps_text

        # /opp <id>
        card_text = commands.cmd_opp(conn, opp_id)
        assert "**HK AI Agents Challenge 2026/27**" in card_text
        assert "Cyberport" in card_text
        assert "PPT proposal" in card_text
        assert "TC 3 days vs EN 5 days" in card_text

        # Unknown id
        assert "No opportunity #999" in commands.cmd_opp(conn, 999)
    finally:
        conn.close()


def test_cmd_profile(tmp_path):
    conn = connect(tmp_path / "test_profile.db")
    try:
        # View empty profile
        assert "Profile is currently empty" in commands.cmd_profile(conn)

        # Update profile key=value
        res = commands.cmd_profile(conn, update_str="programme=BSc Radiography, year=3")
        assert "Updated profile" in res

        # View profile
        view = commands.cmd_profile(conn)
        assert "programme: BSc Radiography" in view
        assert "year: 3" in view
    finally:
        conn.close()


def test_cmd_plan(tmp_path):
    conn = connect(tmp_path / "test_plan.db")
    now = datetime(2026, 11, 20, 12, 0, tzinfo=TZ)
    settings = Settings(_env_file=None, db_path=tmp_path / "test_plan.db")

    try:
        source_id = repo.upsert_source(conn, "blackboard", "RS1010")
        raw_id, _ = repo.insert_raw_item(
            conn, source_id=source_id, external_id="x1", title="Lab 1",
            body_text="", url=None, fetched_at=now, label="simulated"
        )
        repo.insert_item(
            conn, raw_id,
            ItemRow(type="deadline", title="Lab Report 2", evidence_quote="q",
                    due_at=datetime(2026, 11, 27, 23, 59, tzinfo=TZ)),
            now=now
        )
        repo.insert_item(
            conn, raw_id,
            ItemRow(type="deadline", title="Anatomy Quiz 3", evidence_quote="q",
                    due_at=datetime(2026, 11, 28, 12, 0, tzinfo=TZ)),
            now=now
        )

        plan_text = commands.cmd_plan(conn, settings, now=now, days=14)
        assert "**Workload Plan" in plan_text
        assert "Clash" in plan_text
        assert "Prep: Lab Report 2" in plan_text
    finally:
        conn.close()
