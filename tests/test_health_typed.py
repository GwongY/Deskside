"""Offline tests for health numbers the owner types: storage precedence, checks, chat in English and
Cantonese, Discord, undo, deletion and export."""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from secretary import mydata
from secretary.bot.natural import NaturalChat
from secretary.chat.service import UnifiedChatService
from secretary.collectors import health_drop
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.pipeline import health as health_pipe
from secretary.pipeline import health_typed, health_words
from secretary.store import finance_db
from secretary.store.db import connect

HDR = {"X-Secretary-Request": "1"}
NOW = datetime.now(timezone(timedelta(hours=8))).replace(microsecond=0)
TODAY = NOW.date()
YESTERDAY = TODAY - timedelta(days=1)


def _settings(tmp_path: Path) -> Settings:
    s = Settings(_env_file=None, db_path=tmp_path / "secretary.db", finance_db_path=tmp_path / "finance.db",
                 data_label="simulated", notes_dir=None, gmail_address="", gmail_app_password="",
                 discord_bot_token="", discord_owner_id=0)
    connect(s.db_path).close()
    return s


class _NoModel:
    def offline(self) -> bool:
        return False

    def complete_json(self, *, system: str, user: str, schema: Any, **kw: Any) -> Any:
        from secretary.chat.ai_router import ActionPick, GroupPick
        low = user.lower()
        for bad in ("sleep", "step", "slept", "walked", "ran", "瞓", "行咗", "8000", "420"):
            assert bad not in low, f"health word {bad!r} reached the model!"
        if "undo" in low:
            if schema is GroupPick:
                return GroupPick(group_number=5)
            if schema is ActionPick:
                return ActionPick(action_number=1, words=[])
        raise AssertionError("the model must not be called for typed health numbers")


def _say(chat: UnifiedChatService, text: str, *, via: str = "chat") -> str:
    env = asyncio.run(chat.parse_intent(text, via=via))
    reply = asyncio.run(chat.execute_safe_intent(env.parsed)).summary_text
    chat.note_chat_turn(text, reply)
    return reply


def _typed(settings: Settings) -> dict[tuple[str, str], float]:
    vault = finance_db.connect(settings.finance_db_path)
    try:
        return {(r["day"], r["measure"]): r["value"] for r in vault.execute("SELECT * FROM health_typed")}
    finally:
        vault.close()


def _import_steps(settings: Settings, value: int, day: date) -> None:
    parsed = health_drop.ParsedHealthExport(
        export_date=TODAY.isoformat(), days=[health_drop.DailyHealthRow(day.isoformat(), "steps", value, "count", {})],
        records_used=1, records_skipped=0, bytes_read=0)
    assert health_pipe.store_parsed_export(settings.finance_db_path, parsed, now=NOW)["ok"]


@pytest.mark.parametrize("text, measure, value, offset", [
    ("I slept 7 hours last night", "sleep_min", 420, 0),
    ("slept 6h30 last night", "sleep_min", 390, 0),
    ("I slept six and a half hours", "sleep_min", 390, 0),
    ("I got 8 hours of sleep", "sleep_min", 480, 0),
    ("尋晚瞓咗六個鐘半", "sleep_min", 390, 0),
    ("我尋晚瞓咗7個鐘", "sleep_min", 420, 0),
    ("I walked 8000 steps today", "steps", 8000, 0),
    ("I walked 8,000 steps yesterday", "steps", 8000, 1),
    ("今日行咗八千步", "steps", 8000, 0),
    ("今日行咗一萬二步", "steps", 12000, 0),
    ("ran 30 minutes today", "exercise_min", 30, 0),
    ("ran 30 minutes last night", "exercise_min", 30, 1),
    ("今日跑步三十分鐘", "exercise_min", 30, 0),
    ("my heart rate is 72", "heart_rate", 72, 0),
    ("my resting heart rate is 58 bpm", "resting_hr", 58, 0),
    ("我心跳72", "heart_rate", 72, 0),
    ("actually I slept 8 hours, not 7", "sleep_min", 480, 0),
])
def test_owner_statements_are_read(text: str, measure: str, value: float, offset: int):
    got = health_words.parse(text)
    assert got is not None and got.action == "save"
    assert got.entries == [(measure, value, offset)]


def test_two_numbers_in_one_message():
    got = health_words.parse("I slept 7 hours last night and walked 8000 steps today")
    assert got is not None and got.entries == [("sleep_min", 420, 0), ("steps", 8000, 0)]


@pytest.mark.parametrize("text", [
    "how did I sleep?", "did I walk 8000 steps today", "remind me to sleep at 11",
    "I slept through my alarm, move the lecture reminder", "I want to sleep 8 hours tonight",
    "my friend slept 7 hours", "the script ran 30 minutes", "I ran 30 minutes late",
    "I got 7 hours to finish this", "提我11點瞓覺", "我尋晚瞓得好唔好", "尋晚瞓咗幾個鐘？", "聽日想瞓八個鐘",
    "I did 30 minutes", "delete my health data", "add a deadline: walk 8000 steps on Friday",
])
def test_other_messages_are_not_data(text: str):
    assert health_words.parse(text) is None


def test_typed_wins_and_neither_erases_the_other(tmp_path: Path):
    settings = _settings(tmp_path)
    _import_steps(settings, 5000, TODAY)
    vault = finance_db.connect(settings.finance_db_path)
    health_typed.save_day(vault, TODAY, {"steps": 9000}, now=NOW, today=TODAY)
    vault.close()
    _import_steps(settings, 6000, TODAY)  # a later import
    vault = finance_db.connect(settings.finance_db_path)
    try:
        assert _typed(settings) == {(TODAY.isoformat(), "steps"): 9000.0}
        assert vault.execute("SELECT value FROM health_daily").fetchone()[0] == 6000
        card = health_pipe.build_health_card(vault, encrypted_ok=True, today=TODAY)
        steps = next(m for m in card["measures"] if m["key"] == "steps")
        assert steps["latest"] == 9000 and steps["latest_typed"] is True
        assert card["typed_days"] == [{"day": TODAY.isoformat(), "values": {"steps": 9000.0},
                                       "imported": {"steps": 6000.0}}]
        health_typed.remove_day(vault, TODAY, now=NOW)
        card = health_pipe.build_health_card(vault, encrypted_ok=True, today=TODAY)
        assert card["measures"][0]["latest"] == 6000 and card["measures"][0]["latest_typed"] is False
    finally:
        vault.close()


def test_form_checks_edit_and_remove(tmp_path: Path):
    settings = _settings(tmp_path)
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW), headers=HDR)

    def add(day: date, values: dict[str, float], **kw: Any):
        return client.post("/api/health/typed", json={"day": day.isoformat(), "values": values, **kw})

    assert add(TODAY + timedelta(days=1), {"steps": 1}).json()["detail"] == "That date is in the future."
    assert add(TODAY, {}).json()["detail"] == "Type at least one number."
    assert "24 hours" in add(TODAY, {"sleep_min": 1500}).json()["detail"]
    assert add(TODAY, {"heart_rate": 900}).status_code == 400
    assert add(TODAY, {"weight": 60}).status_code == 400
    assert client.get("/api/health").json()["has_data"] is False

    assert add(TODAY, {"sleep_min": 420, "steps": 8000}).json()["ok"]  # no Apple file ever imported
    card = client.get("/api/health").json()
    assert card["has_data"] and card["export_date"] == TODAY.isoformat()
    assert add(TODAY, {"sleep_min": 400}, replace=True).json()["ok"]  # editing: steps left empty
    assert _typed(settings) == {(TODAY.isoformat(), "sleep_min"): 400.0}
    body = {"day": TODAY.isoformat()}
    assert client.post("/api/health/typed/delete", json=body).status_code == 400
    assert client.post("/api/health/typed/delete", json={**body, "confirm": True}).json()["ok"]
    assert _typed(settings) == {}


def test_refused_without_encryption(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(finance_db, "sqlcipher_available", lambda: False)
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings), headers=HDR)
    res = client.post("/api/health/typed", json={"day": YESTERDAY.isoformat(), "values": {"steps": 5}})
    assert res.status_code == 409 and "sqlcipher3-wheels" in res.json()["detail"]
    assert "sqlcipher3-wheels" in _say(UnifiedChatService(db_path=settings.db_path, settings=settings, llm=_NoModel()),
                                       "I walked 8000 steps today")


def test_chat_save_change_undo_and_delete_leave_no_trace_outside_the_vault(tmp_path: Path):
    settings = _settings(tmp_path)
    chat = UnifiedChatService(db_path=settings.db_path, settings=settings, llm=_NoModel())
    key = (TODAY.isoformat(), "sleep_min")

    reply = _say(chat, "I slept 7 hours last night")
    assert reply == (f"Saved: sleep 7 h for {health_typed.day_label(TODAY)}. Say 'undo' to take it back.")
    _say(chat, "actually I slept 8 hours, not 7")
    assert _typed(settings)[key] == 480
    assert _say(chat, "undo").startswith("Undone: put back sleep 7 h")
    assert _typed(settings)[key] == 420
    assert "you typed this" in _say(chat, "how did I sleep?")
    assert "8,000" in _say(chat, "今日行咗八千步")

    assert "Delete the sleep 7 h" in _say(chat, "delete the sleep I typed for today")
    assert key in _typed(settings)  # asks first
    _say(chat, "how did I sleep?")  # anything else cancels
    assert health_words.parse("yes") is None and chat._health_pending is None
    _say(chat, "delete the sleep I typed for today")
    assert _say(chat, "yes").startswith("Deleted: sleep 7 h")
    assert key not in _typed(settings)
    assert _say(chat, "undo").startswith("Undone: put back sleep 7 h")

    assert chat._recent_turns == []
    conn = connect(settings.db_path)
    for table in ("audit", "audit_chain", "request_log", "undo_entry", "action"):
        blob = json.dumps([tuple(r) for r in conn.execute(f"SELECT * FROM {table}")], default=str).lower()
        for bad in ("sleep", "step", "瞓", "8000", "420"):
            assert bad not in blob, f"{bad} in {table}"
    conn.close()


def test_discord_gets_no_health_words(tmp_path: Path):
    settings = _settings(tmp_path)
    chat = UnifiedChatService(db_path=settings.db_path, settings=settings, llm=_NoModel())
    bot = NaturalChat(settings, chat)
    for text in ("I slept 7 hours last night", "ran 30 minutes today", "今日行咗八千步",
                 "delete the sleep I typed for yesterday"):
        assert asyncio.run(bot.respond(text)).text == health_pipe.DISCORD_HEALTH_REPLY
    assert not settings.finance_db_path.exists()
    _say(chat, "I walked 8000 steps today")  # typed on the PC
    assert asyncio.run(bot.respond("undo")).text == health_pipe.DISCORD_HEALTH_REPLY
    assert _typed(settings)


def test_export_and_delete_all(tmp_path: Path):
    settings = _settings(tmp_path)
    vault = finance_db.connect(settings.finance_db_path)
    health_typed.save_day(vault, TODAY, {"steps": 4321}, now=NOW, today=TODAY)
    conn = connect(settings.db_path)
    try:
        data = mydata.build_export(conn, settings, vault, now=NOW, categories=["health"])
        assert data["vault"]["health_typed"][0]["value"] == 4321
        assert "health_undo" not in data["vault"]
        plan = mydata.plan_delete(conn, "health", "all", vault=vault)
        assert plan is not None and plan.counts == {"health_rows": 1}
        mydata.execute_delete(conn, vault, plan.arguments(), now=NOW, tier="T1", mute_threshold=2, run_ref="t")
        for table in ("health_typed", "health_undo"):
            assert vault.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    finally:
        conn.close()
        vault.close()
