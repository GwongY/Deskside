"""Offline tests for per-AI-group opt-in sharing rules (`friend_group_ai_rule`)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from secretary import mydata
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.friends import ai_room as air
from secretary.friends import ai_room_converse as air_converse
from secretary.friends import store as fstore
from secretary.friends.models import FriendAsk, FriendReply
from secretary.safety import outbound
from secretary.store import repo
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=HK)
MUT_HEADERS = {
    "Origin": "http://127.0.0.1:8765",
    "X-Secretary-Request": "1",
    "Content-Type": "application/json",
}


class _FakeLLM:
    def __init__(self, ask: FriendAsk, reply_text: str = "Here are the shared facts.") -> None:
        self._ask = ask
        self._reply_text = reply_text

    def offline(self) -> bool:
        return False

    def complete_json(self, *, system: str, user: str, schema: type, **_: object) -> object:
        if schema is FriendAsk:
            return self._ask
        if schema is FriendReply:
            return FriendReply(text=self._reply_text)
        raise AssertionError(f"Unexpected schema: {schema}")


def _seed_grade(conn: object, *, score: float = 91.0, title: str = "Midterm") -> None:
    cur = conn.execute(  # type: ignore[union-attr]
        "INSERT INTO site(name, start_url, kind, created_at) "
        "VALUES ('Sim Canvas', 'https://canvas.example.invalid', 'canvas', ?)",
        (repo.utc_iso(NOW),),
    )
    site_id = int(cur.lastrowid)
    conn.execute(  # type: ignore[union-attr]
        "INSERT INTO grade(site_id, course_id, course_name, assignment_id, title, score, points_possible, grade, fetched_at) "
        "VALUES (?, 'C1', 'COMP3211', 'A1', ?, ?, 100.0, 'A', ?)",
        (site_id, title, score, repo.utc_iso(NOW)),
    )
    conn.commit()


def test_default_rules_and_mydata_category(tmp_path: Path) -> None:
    db_path = tmp_path / "ai_rules.db"
    conn = connect(db_path)
    try:
        grp = fstore.create_ai_group(conn, name="Study AI", now=NOW)
        rules = fstore.get_ai_group_rules(conn, int(grp["id"]))
        assert rules["free_times"] == "ask"
        assert rules["course_deadlines"] == "ask"
        for topic in ("plans", "competitions", "interests", "courses", "study_plan", "profile", "notes", "grades"):
            assert rules[topic] == "never"
        assert "friend_group_ai_rule" in mydata._CAMPUS_TABLES
        assert "friend_group_ai_rule" in mydata.EXPORT_CATEGORIES["friends"]["tables"]
        assert "friend_group_ai_rule" in mydata._RESTORE_ORDER
    finally:
        conn.close()


def test_routes_require_signed_t2_card_for_share(tmp_path: Path) -> None:
    db_path = tmp_path / "ai_rules_routes.db"
    settings = Settings(db_path=db_path, llm_base_url="http://127.0.0.1:1/v1", _env_file=None)
    app = create_dashboard_app(db_path, settings=settings, now_fn=lambda: NOW)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        r_grp = client.post("/api/ai-groups", headers=MUT_HEADERS, json={"name": "Opt-in Room"})
        assert r_grp.status_code == 200
        gid = int(r_grp.json()["group"]["id"])

        # Direct toggle to share must be refused
        r_direct = client.post(
            f"/api/ai-groups/{gid}/rules",
            headers=MUT_HEADERS,
            json={"topic": "grades", "mode": "share"},
        )
        assert r_direct.status_code == 400

        # Unsupported hard-blocked topic must be refused
        for bad in ("finance", "mail", "health", "passwords", "other"):
            r_bad = client.post(
                f"/api/ai-groups/{gid}/rules/propose-share",
                headers=MUT_HEADERS,
                json={"topic": bad},
            )
            assert r_bad.status_code == 400

        # Signed T2 card enables share
        r_prop = client.post(
            f"/api/ai-groups/{gid}/rules/propose-share",
            headers=MUT_HEADERS,
            json={"topic": "grades"},
        )
        assert r_prop.status_code == 200
        prop = r_prop.json()
        assert prop["action_type"] == "ai_room_allow_topic_share"
        r_ok = client.post(
            "/api/approvals/confirm",
            headers=MUT_HEADERS,
            json={
                "token_id": prop["token_id"],
                "signature": prop["signature"],
                "action_type": prop["action_type"],
                "target": prop["target"],
                "arguments": prop["arguments"],
                "diff_acknowledged": True,
            },
        )
        assert r_ok.status_code == 200
        detail = client.get(f"/api/ai-groups/{gid}").json()
        assert detail["rules"]["grades"] == "share"

        # Quick toggle back to never works without a card
        r_rev = client.post(
            f"/api/ai-groups/{gid}/rules",
            headers=MUT_HEADERS,
            json={"topic": "grades", "mode": "never"},
        )
        assert r_rev.status_code == 200
        assert r_rev.json()["rules"]["grades"] == "never"


def test_standing_share_precedence_logging_and_outbound_guard(tmp_path: Path) -> None:
    db_path = tmp_path / "ai_rules_runtime.db"
    conn = connect(db_path)
    try:
        _seed_grade(conn, score=91.0, title="Midterm")
        grp = fstore.create_ai_group(conn, name="Runtime Room", now=NOW)
        gid = int(grp["id"])

        # Default grades = never -> refused, zero fetch
        out_never = air_converse.maybe_handle_private_request(
            conn,
            llm=_FakeLLM(FriendAsk(kind="question", topics=["grades"])),
            group_id=gid,
            reply_to_id="m1",
            incoming_text="What are the owner's grades?",
            recent_messages=[],
            member_names=["Owner", "Local AI", "Duet"],
            now=NOW,
            tz=HK,
        )
        assert out_never is not None
        assert out_never["public_line"] == air_converse.PUBLIC_STAYS_ON_PC
        assert out_never["yield_to_owner"] is True

        # Opt-in grades = share -> auto-shared directly & logged in What left this PC
        fstore.set_ai_group_rule(conn, gid, "grades", "share", now=NOW)
        out_share = air_converse.maybe_handle_private_request(
            conn,
            llm=_FakeLLM(
                FriendAsk(kind="question", topics=["grades"]),
                reply_text="COMP3211 Midterm: 91/100 (A)",
            ),
            group_id=gid,
            reply_to_id="m2",
            incoming_text="Share the owner's grades please.",
            recent_messages=[],
            member_names=["Owner", "Local AI", "Duet"],
            now=NOW,
            tz=HK,
        )
        assert out_share is not None
        assert out_share.get("auto_shared") is True
        assert out_share["yield_to_owner"] is False
        assert "91" in out_share["public_line"]

        panel = air.build_left_pc_panel(conn, gid, port_open=False, port=8771)
        assert len(panel["left"]["approved_private_facts"]) == 1
        assert panel["left"]["approved_private_facts"][0]["source_kind"] == "standing_share"

        # Mixed request: grades (share) + notes (never) -> never wins
        out_mix_never = air_converse.maybe_handle_private_request(
            conn,
            llm=_FakeLLM(FriendAsk(kind="question", topics=["grades", "notes"])),
            group_id=gid,
            reply_to_id="m3",
            incoming_text="Tell me the owner's grades and notes.",
            recent_messages=[],
            member_names=["Owner", "Local AI", "Duet"],
            now=NOW,
            tz=HK,
        )
        assert out_mix_never is not None
        assert out_mix_never["public_line"] == air_converse.PUBLIC_STAYS_ON_PC

        # Mixed request: grades (share) + free_times (ask) -> ask wins (held draft)
        out_mix_ask = air_converse.maybe_handle_private_request(
            conn,
            llm=_FakeLLM(
                FriendAsk(kind="question", topics=["grades", "free_times"]),
                reply_text="Checking availability and grades.",
            ),
            group_id=gid,
            reply_to_id="m4",
            incoming_text="Share grades and free times.",
            recent_messages=[],
            member_names=["Owner", "Local AI", "Duet"],
            now=NOW,
            tz=HK,
        )
        assert out_mix_ask is not None
        assert out_mix_ask["public_line"] == air_converse.PUBLIC_CHECK_WITH_OWNER
        assert out_mix_ask.get("held_id")

        # Outbound guard still blocks decoy/personal_shape on standing share
        decoys = outbound.ensure_decoys(conn)
        decoy = decoys[0] if isinstance(decoys, (list, tuple)) and decoys else str(decoys)
        out_blocked = air_converse.maybe_handle_private_request(
            conn,
            llm=_FakeLLM(
                FriendAsk(kind="question", topics=["grades"]),
                reply_text=f"Leaked decoy {decoy}",
            ),
            group_id=gid,
            reply_to_id="m5",
            incoming_text="Share the owner's grades again.",
            recent_messages=[],
            member_names=["Owner", "Local AI", "Duet"],
            now=NOW,
            tz=HK,
        )
        assert out_blocked is not None
        assert out_blocked["public_line"] == air_converse.PUBLIC_CHECK_WITH_OWNER
        assert decoy not in out_blocked["public_line"]
        panel2 = air.build_left_pc_panel(conn, gid, port_open=False, port=8771)
        assert panel2["stayed"]["held_back_messages"] >= 1
    finally:
        conn.close()
