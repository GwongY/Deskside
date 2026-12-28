"""Study plan through the chat: propose (T0), owner commands (T1), signed calendar export (T2)."""
from __future__ import annotations

import base64
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from secretary.chat.intents import _INTENT_TIERS, IntentTier
from secretary.chat.study_commands import detect_study_command
from secretary.dashboard.app import create_dashboard_app
from secretary.store import repo
from secretary.store.db import connect
from test_email_send import NOW, _add_item, _chat, _confirm, _settings


@pytest.fixture
def make(tmp_path: Path):
    db = tmp_path / "s.db"
    conn = connect(db)
    ids = {"lab": _add_item(conn, "Lab report 3"), "quiz": _add_item(conn, "Week 5 quiz", "AMA1110")}
    conn.close()

    def _make():
        from fake_router import SimRouterLLM
        return TestClient(create_dashboard_app(db, settings=_settings(db, tmp_path, email_send_mode="off"), llm=SimRouterLLM()))
    return db, ids, _make


def test_tiers():
    assert _INTENT_TIERS["export_study_plan"] == IntentTier.T2_APPROVAL
    for name in ("set_effort", "update_study_prefs", "study_block_status"):
        assert _INTENT_TIERS[name] == IntentTier.T1_STATE
    assert _INTENT_TIERS["plan_study"] == IntentTier.T0_READ


@pytest.mark.parametrize("text,intent,field,value", [
    ("Add study plan #12 to my calendar", "export_study_plan", "plan_id", 12),
    ("add the plan to my calendar", "export_study_plan", "plan_id", None),
    ("加入溫書計劃去日曆", "export_study_plan", "plan_id", None),
    ("ABCT2326 lab report needs 8 hours", "set_effort", "hours", 8.0),
    ("#14 takes about 2.5 hrs", "set_effort", "item_id", "14"),
    ("呢份功課要5個鐘", "set_effort", "hours", 5.0),
    ("the essay will take two hours", "set_effort", "hours", 2.0),
    ("done studying for ABCT2326", "study_block_status", "course_code", "ABCT2326"),
    ("block #7 done", "study_block_status", "block_id", 7),
    ("skip today's study", "study_block_status", "status", "skipped"),
    ("唔溫ABCT1101", "study_block_status", "course_code", "ABCT1101"),
    ("don't study after 9pm", "update_study_prefs", "window_end", "21:00"),
    ("don't plan after 21:30", "update_study_prefs", "window_end", "21:30"),
    ("don't study before 10", "update_study_prefs", "window_start", "10:00"),
    ("no more than 3 hours a day", "update_study_prefs", "max_hours_per_day", 3.0),
    ("I prefer to study in the mornings", "update_study_prefs", "prefer", "morning"),
    ("don't study on sundays", "update_study_prefs", "days", "mon,tue,wed,thu,fri,sat"),
    ("don't plan on weekends", "update_study_prefs", "days", "mon,tue,wed,thu,fri"),
    ("唔好排過11點", "update_study_prefs", "window_end", "23:00"),
    ("每日最多3個鐘", "update_study_prefs", "max_hours_per_day", 3.0),
    ("星期日唔好排", "update_study_prefs", "days", "mon,tue,wed,thu,fri,sat"),
])
def test_detect_study_command(text, intent, field, value):
    got = detect_study_command(text)
    assert got is not None and got.intent == intent
    assert getattr(got, field) == value


@pytest.mark.parametrize("text", ["plan my week", "add #12 to my calendar", "I'm done with the lab report",
                                  "What's due this week?", "Draft an email about the lab report", ""])
def test_other_messages_are_not_study_commands(text):
    assert detect_study_command(text) is None


def test_plan_card_then_signed_export(make):
    db, ids, _make = make
    client = _make()
    reply, cards = _chat(client, "plan my week")
    assert "study block" in reply
    plan = next(c for c in cards if c.get("plan_id"))
    assert plan["status"] == "proposed" and plan["blocks"] and plan["markdown"]
    assert {i["item_id"] for i in plan["items"]} == {ids["lab"], ids["quiz"]}

    reply, cards = _chat(client, f"add study plan #{plan['plan_id']} to my calendar")
    card = next(c for c in cards if c.get("action_type") == "export_study_plan")
    assert card["target"] == str(plan["plan_id"])
    assert card["arguments"]["inputs_hash"] == plan["inputs_hash"]
    assert "study block" in card["diff_summary"] and "nothing is sent" in card["diff_summary"]
    r = _confirm(client, card)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["ok"] and result["filename"] == f"study-plan-{plan['plan_id']}.ics"
    ics = base64.b64decode(result["ics_base64"]).decode()
    assert ics.count("\r\nBEGIN:VEVENT\r\n") == len(plan["blocks"])
    conn = connect(db)
    try:
        assert repo.get_study_plan(conn, plan["plan_id"])["status"] == "approved"
        row = conn.execute("SELECT payload_json FROM action WHERE kind = 'export_study_plan'").fetchone()
        assert card["token_id"] in row["payload_json"]                     # the approval token is recorded
    finally:
        conn.close()
    assert _confirm(client, card).status_code == 403                        # single use


def test_tampered_hash_is_refused_by_the_broker(make):
    _, _, _make = make
    client = _make()
    _chat(client, "plan my week")
    _, cards = _chat(client, "add the plan to my calendar")
    card = next(c for c in cards if c.get("action_type") == "export_study_plan")
    bad = dict(card["arguments"], inputs_hash="0" * 64)
    assert _confirm(client, card, arguments=bad).status_code == 403


def test_plan_that_changed_after_the_card_is_not_exported(make):
    db, ids, _make = make
    client = _make()
    _chat(client, "plan my week")
    _, cards = _chat(client, "add the plan to my calendar")
    card = next(c for c in cards if c.get("action_type") == "export_study_plan")
    conn = connect(db)
    conn.execute("UPDATE item SET due_at = ? WHERE id = ?", (repo.utc_iso(NOW + timedelta(days=5)), ids["lab"]))
    conn.commit()
    conn.close()
    result = _confirm(client, card).json()["result"]
    assert result["ok"] is False and "out of date" in result["message"] and "ics_base64" not in result


def test_export_without_a_plan_asks_instead_of_signing(make):
    _, _, _make = make
    reply, cards = _chat(_make(), "add the plan to my calendar")
    assert not any(c.get("action_type") == "export_study_plan" for c in cards)


def test_effort_prefs_and_checkoff_through_chat(make):
    db, ids, _make = make
    client = _make()
    reply, _ = _chat(client, f"#{ids['lab']} needs 6 hours")
    assert "6 h" in reply
    reply, _ = _chat(client, "no more than 3 hours a day")
    assert "at most 3 h a day" in reply
    reply, _ = _chat(client, "don't study after 25:00")
    assert "Study settings saved" not in reply                             # no clock time, nothing changed
    _, cards = _chat(client, "plan my week")
    plan = next(c for c in cards if c.get("plan_id"))
    lab = next(i for i in plan["items"] if i["item_id"] == ids["lab"])
    assert lab["effort_hours"] == 6
    assert all(v <= 3 for v in plan["day_load"].values())
    _, cards = _chat(client, "add the plan to my calendar")
    card = next(c for c in cards if c.get("action_type") == "export_study_plan")
    assert _confirm(client, card).json()["result"]["ok"]

    block = plan["blocks"][0]["id"]
    reply, _ = _chat(client, f"block #{block} done")
    assert "is done" in reply
    reply, _ = _chat(client, f"block #{block} done")
    assert "already" in reply
