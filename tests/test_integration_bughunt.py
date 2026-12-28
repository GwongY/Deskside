"""Regression tests for cross-feature integration bugs:
1. Health detector regex / routing collisions stealing deadlines, skills, reminders, unsubscribe, friends, notes.
2. Lecture command parser treating singular 'get the transcript for <COURSE>' as follow, and missing Cantonese '攞'.
3. Friends outbound guard missing saved personal_detail values when vault is not passed by callers.
4. Vault split-lock leaving /api/health open and not cancelling HealthImportManager on lock/shutdown.
"""
from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from secretary.bot.natural import NaturalChat
from secretary.chat.intents import (
    AddReminderIntent,
    GeneralHelpIntent,
    GetCourseFileIntent,
    LectureCommandIntent,
    UnsubscribeIntent,
)
from secretary.chat.service import UnifiedChatService
from secretary.collectors import health_drop
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.friends import invite as finvite
from secretary.friends import send as fsend
from secretary.friends import store as fstore
from secretary.lectures import commands as lecture_cmds
from secretary.pipeline import health as health_pipe
from secretary.store import finance_db, repo, vault_lock
from secretary.store.db import connect

TZ_HK = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 25, 10, 0, tzinfo=TZ_HK)
HDR = {"X-Secretary-Request": "1"}


def _settings(tmp_path: Path, **kw: Any) -> Settings:
    base = dict(
        db_path=tmp_path / "secretary.db",
        finance_db_path=tmp_path / "finance.db",
        data_label="simulated",
        notes_dir=None,
        gmail_address="",
        gmail_app_password="",
        discord_bot_token="",
        discord_owner_id=0,
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


def _setup_friend(conn, db_path: Path, name: str = "Alex") -> int:
    fid, _inv = finvite.make_invite(conn, address="http://127.0.0.1:9999", peer_name=name, now=NOW)
    fstore.confirm_friend(conn, fid, side="local", now=NOW)
    fstore.confirm_friend(conn, fid, side="remote", now=NOW)
    conn.execute("UPDATE friend SET status = 'active' WHERE id = ?", (fid,))
    conn.commit()
    return fid


# ---------------------------------------------------------------------------
# Bug 1: Health regex & routing collisions
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("phrase", [
    "the rest of my deadlines",
    "show me the rest of my deadlines",
    "what are the rest of the deadlines this week?",
    "get the rest of the week 3 slides for BIO101",
    "walk me through my skills",
    "walk me through the deadlines",
    "make a skill for walking me through my deadlines",
    "check if this cold email is safe",
    "tell Alex to walk the dog tomorrow",
    "tell Alex about the cold email",
])
def test_non_health_phrases_do_not_trigger_health_detector(phrase: str) -> None:
    assert health_pipe.is_health_question(phrase) is False, f"wrongly matched health: {phrase!r}"


def test_cross_feature_routing_does_not_get_stolen_by_health(tmp_path: Path) -> None:
    from fake_router import SimRouterLLM
    s = _settings(tmp_path)
    svc = UnifiedChatService(db_path=s.db_path, settings=s, llm=SimRouterLLM(), allow_network=False)

    # 1. "the rest of my deadlines" must NOT become topic="health" or redact request_log
    env_rest = asyncio.run(svc.parse_intent("the rest of my deadlines"))
    assert not (isinstance(env_rest.parsed, GeneralHelpIntent) and env_rest.parsed.topic == "health")

    # 2. "get the rest of the week 3 slides for BIO101" -> GetCourseFileIntent
    env_slides = asyncio.run(svc.parse_intent("get the rest of the week 3 slides for BIO101"))
    assert isinstance(env_slides.parsed, GetCourseFileIntent)
    assert env_slides.parsed.course == "BIO101" and env_slides.parsed.week == 3 and env_slides.parsed.kind == "slides"

    # 3. "remind me to walk tomorrow" / "remind me about the health clinic on Friday" / Cantonese -> AddReminderIntent
    for r_text in (
        "remind me to walk tomorrow",
        "remind me about the health clinic on Friday",
        "remind me to exercise on Monday",
        "提我聽日行路",
    ):
        env_rem = asyncio.run(svc.parse_intent(r_text))
        assert isinstance(env_rem.parsed, AddReminderIntent), f"{r_text!r} routed to {env_rem.parsed!r}"

    # 4. "unsubscribe from Apple Health emails" -> UnsubscribeIntent
    env_unsub = asyncio.run(svc.parse_intent("unsubscribe from Apple Health emails"))
    assert isinstance(env_unsub.parsed, UnsubscribeIntent)

    # 5. Skills commands mentioning "rest" / "health" / "sleep" / "walk" -> NOT topic="health"
    for sk_text in (
        "turn off skill rest",
        "turn off skill health summary",
        "make a skill for walking me through my deadlines",
        "create a skill for checking my sleep summary",
    ):
        env_sk = asyncio.run(svc.parse_intent(sk_text))
        assert not (isinstance(env_sk.parsed, GeneralHelpIntent) and env_sk.parsed.topic == "health"), (
            f"{sk_text!r} wrongly routed to health"
        )

    # 6. Discord DM for "the rest of my deadlines" must NOT return DISCORD_HEALTH_REPLY
    dc = NaturalChat(s, svc)
    rep = asyncio.run(dc.respond("the rest of my deadlines"))
    assert rep.text != health_pipe.DISCORD_HEALTH_REPLY

    # 7. Real health questions & verification code refusals stay intact
    assert health_pipe.is_health_question("how did I sleep this week?") is True
    assert health_pipe.is_health_question("my resting heart rate") is True
    assert health_pipe.is_health_question("I have a bad cold and fever") is True
    env_otp = asyncio.run(svc.parse_intent("make a skill to read verification codes"))
    assert isinstance(env_otp.parsed, GeneralHelpIntent)
    assert "verification code" in env_otp.parsed.clarification_prompt.lower()


# ---------------------------------------------------------------------------
# Bug 2: Lecture command parser misclassifies singular 'get the transcript for X'
#        and misses Cantonese '攞'
# ---------------------------------------------------------------------------

def test_lecture_get_transcript_not_confused_with_follow() -> None:
    cmd = lecture_cmds.detect_lecture_command("get the transcript for BIO101")
    assert cmd is not None
    assert cmd.action == "get_transcript", f"expected get_transcript, got {cmd.action}"
    assert cmd.course == "BIO101"

    cmd_zh = lecture_cmds.detect_lecture_command("幫我攞 BIO101 第三週嘅逐字稿")
    assert cmd_zh is not None
    assert cmd_zh.action == "get_transcript", f"expected get_transcript, got {cmd_zh}"
    assert cmd_zh.course == "BIO101"

    # Existing follow wording must remain follow
    assert lecture_cmds.detect_lecture_command("get transcripts for BIO 101").action == "follow"
    assert lecture_cmds.detect_lecture_command("start getting the transcript for BIO101").action == "follow"


def test_lecture_cantonese_transcript_not_stolen_by_course_files(tmp_path: Path) -> None:
    from fake_router import SimRouterLLM
    s = _settings(tmp_path)
    svc = UnifiedChatService(db_path=s.db_path, settings=s, llm=SimRouterLLM(), allow_network=False)
    env = asyncio.run(svc.parse_intent("幫我攞 BIO101 第三週嘅逐字稿"))
    assert isinstance(env.parsed, LectureCommandIntent)
    assert env.parsed.action == "get_transcript"
    assert env.parsed.course == "BIO101"


# ---------------------------------------------------------------------------
# Bug 3: Friend outbound guard skips saved vault personal_detail values
# ---------------------------------------------------------------------------

def test_friend_send_route_blocks_saved_vault_personal_detail(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    vault = finance_db.connect(s.finance_db_path)
    try:
        # Save a passport value that does NOT match HKID/HK-phone/card shape regexes
        finance_db.set_personal_detail(vault, "passport_no", "KJ894210Z", NOW)
    finally:
        vault.close()

    conn = connect(s.db_path)
    try:
        fid = _setup_friend(conn, s.db_path, "Alex")
        from secretary.safety import outbound

        # Confirm shape-only check (vault=None) would miss this value
        assert outbound.check_outbound(conn, None, "My passport number is KJ894210Z.", channel="friend").ok is True
    finally:
        conn.close()

    app = create_dashboard_app(s.db_path, settings=s, now_fn=lambda: NOW)
    client = TestClient(app)
    res = client.post(
        f"/api/friends/{fid}/send",
        headers=HDR,
        json={"text": "My passport number is KJ894210Z, see you at the airport."},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is False, f"saved passport leaked past friend outbound guard: {body}"
    assert "privacy guard" in body["status"].lower()


def test_friend_group_send_route_blocks_saved_vault_personal_detail(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    vault = finance_db.connect(s.finance_db_path)
    try:
        finance_db.set_personal_detail(vault, "passport_no", "KJ894210Z", NOW)
    finally:
        vault.close()

    conn = connect(s.db_path)
    try:
        fid = _setup_friend(conn, s.db_path, "Alex")
        grp = fstore.create_group(conn, name="Trip", member_friend_ids=[fid], now=NOW)
        gid = int(grp["id"])
    finally:
        conn.close()

    app = create_dashboard_app(s.db_path, settings=s, now_fn=lambda: NOW)
    client = TestClient(app)
    res = client.post(
        f"/api/friend-groups/{gid}/send",
        headers=HDR,
        json={"text": "My passport number is KJ894210Z."},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is False, f"saved passport leaked past group outbound guard: {body}"
    assert "privacy guard" in body["status"].lower()


# ---------------------------------------------------------------------------
# Bug 4: Vault split-lock does not gate /api/health, and HealthImportManager
#        is not cancelled on lock
# ---------------------------------------------------------------------------

def test_vault_split_lock_gates_api_health_and_cancels_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if not vault_lock.sqlcipher_installed():
        pytest.skip("sqlcipher3 not installed")
    monkeypatch.setattr(vault_lock, "_SCRYPT_N", 16)
    s = _settings(tmp_path)
    conn = connect(s.db_path)
    conn.close()
    vault = finance_db.connect(s.finance_db_path)
    vault.close()

    vault_lock.enable_passphrase(
        tmp_path, "1234", db_path=s.db_path, finance_db_path=s.finance_db_path, scope="vault",
    )
    app = create_dashboard_app(s.db_path, settings=s, now_fn=lambda: NOW)
    client = TestClient(app)

    # Start a mock long-running health import before locking
    mgr = getattr(app.state, "health_import_manager", None)
    assert mgr is not None, "health_import_manager should be exposed on app.state for lock/shutdown cancellation"
    cancelled = threading.Event()
    started = threading.Event()

    def worker(cancel_ev: threading.Event, _prog: Any) -> dict[str, Any]:
        started.set()
        cancel_ev.wait(timeout=5.0)
        if cancel_ev.is_set():
            cancelled.set()
            raise health_drop.ImportCancelledError("cancelled")
        return {"ok": True}

    assert mgr.start(worker) is True
    assert started.wait(timeout=2.0)

    # Lock the vault
    lock_res = client.post("/api/vault/lock", headers=HDR)
    assert lock_res.status_code == 200
    assert cancelled.wait(timeout=2.0), "locking the vault must cancel an in-flight health import"

    # In scope='vault' lock mode, /api/health* MUST return 423
    assert client.get("/api/health").status_code == 423
    assert client.get("/api/health/import-status").status_code == 423
    assert client.post("/api/health/settings", headers=HDR, json={"lighter_day": True}).status_code == 423
