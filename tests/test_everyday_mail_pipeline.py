"""Offline tests for everyday mail prompts, life_kind, bill vault routing, and AI-first triage."""
from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from secretary import mydata, user_kind
from secretary.agent_loop.schemas import SearchArgs
from secretary.agent_loop.tools import ToolContext, run_search
from secretary.chat.intents import ReadDeadlinesIntent
from secretary.chat.routing import FlatIntentCall
from secretary.chat.service import UnifiedChatService
from secretary.collectors.base import FetchedPage
from secretary.collectors.gmail import is_finance_email
from secretary.config import Settings
from secretary.domain import ItemRow
from secretary.pipeline import briefing, model_input, triage, weekly_review
from secretary.pipeline.collect import MODEL, ingest, mail_skip_decision
from secretary.pipeline.extract import (
    ExtractedItem,
    ExtractResult,
    build_extract_parts,
    extract_from_text,
)
from secretary.prefs import Interests
from secretary.store import finance_db, repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 27, 10, 0, tzinfo=HKT)


class _FakeLLM:
    def __init__(self, responses: dict[str, object]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, str]] = []

    def complete_json(self, *, system: str, user: str, schema, step: str = "", **kwargs):
        self.calls.append((step, system, user))
        resp = self.responses[step]
        return resp(system, user, schema) if callable(resp) else resp


# --- Part 1: prompts for everyone -----------------------------------------------------------------


def test_prompts_speak_about_owner_and_include_owner_kind():
    assert "a university student" not in triage.SYSTEM.lower()
    assert "a university student" not in briefing.SYSTEM.lower()
    assert "a university student" not in weekly_review.WEEKLY_SYSTEM_PROMPT.lower()

    ((t_sys, _),) = triage.build_triage_messages(
        sender="clp@clp.com.hk", title="Electricity bill", body="Due 10 Jan",
        interests=Interests(), owner_kind="family",
    )
    assert "The owner is a parent." in t_sys
    assert "something the owner must do, pay, renew, collect, attend or answer" in t_sys

    parts = build_extract_parts(
        text="Electricity bill due 10 Jan", source="outlook:clp@clp.com.hk",
        received=NOW, now=NOW, tz=HKT, owner_kind="retired",
    )
    assert len(parts) == 1
    assert "one person's action items" in parts[0].system
    assert "The owner is retired." in parts[0].system


def test_training_to_expert_format_uses_product_prompts_and_new_fields():
    from training import to_expert_format as tef

    rng = random.Random(7)
    raw = "From: clp@clp.com.hk\nSubject: Monthly electricity bill\n\nPlease pay HKD 420.50 by 15 Jan 2027."
    ex, err = tef.build_deadline_example(
        {"raw_text": raw, "sent_at": "2026-12-27T09:00:00+08:00", "owner_kind": "working"},
        {"items": [{
            "type": "deadline", "title": "Pay CLP bill", "due_at": "2027-01-15",
            "evidence_quote": "Please pay HKD 420.50 by 15 Jan 2027.",
            "life_kind": "bill", "invited_only": "no", "payee": "CLP", "amount": 420.5, "currency": "HKD",
        }]},
        rng=rng,
    )
    assert err == "" and ex is not None
    assert "one person's action items" in ex["messages"][0]["content"]
    assert "The owner is a working adult." in ex["messages"][0]["content"]
    out = json.loads(ex["messages"][2]["content"])["items"][0]
    assert out["life_kind"] == "bill"
    assert out["payee"] == "CLP"
    assert out["amount"] == 420.5
    assert out["currency"] == "HKD"
    assert out["invited_only"] == "no"

    tex, terr = tef.build_triage_example(
        {"raw_text": raw, "owner_kind": "family"},
        {"decision": "keep", "reason": "utility bill to pay"},
        "Student profile: working",
        rng=rng,
    )
    assert terr == "" and tex is not None
    assert "The owner is a parent." in tex["messages"][0]["content"]


def test_model_input_shows_stored_owner_kind(tmp_path):
    conn = connect(tmp_path / "sec.db")
    settings = Settings(db_path=tmp_path / "sec.db", llm_triage=True)
    user_kind.set_kind(conn, "family", now=NOW)
    sid = repo.upsert_source(conn, "outlook", "outlook:clinic@example.com")
    rid, _ = repo.insert_raw_item(
        conn, source_id=sid, external_id="m1", title="Clinic checkup",
        body_text="Your checkup is on 2027-01-05 at 10:00.", url=None,
        fetched_at=NOW, label="simulated", received_at=NOW,
    )
    iid = repo.insert_item(conn, rid, ItemRow(
        type="event", title="Clinic checkup", evidence_quote="Your checkup is on 2027-01-05 at 10:00.",
        due_at=datetime(2027, 1, 5, 10, 0, tzinfo=HKT), time_known=True, life_kind="appointment",
    ), now=NOW)
    shown = model_input.build(conn, settings, iid, now=NOW)
    assert shown["available"] is True
    assert "The owner is a parent." in shown["system"]
    assert shown["triage"] is not None
    assert "The owner is a parent." in shown["triage"]["system"]
    conn.close()


# --- Part 2: life_kind schema, DB migration, My data, read_deadlines, search tool -----------------


def test_extracted_item_schema_requires_every_field_and_normalizes_life_kind():
    schema = ExtractedItem.model_json_schema()
    for field in ("life_kind", "invited_only", "payee", "amount", "currency"):
        assert field in schema["required"]

    # bill/renewal/pickup force type='deadline'; appointment forces type='event'
    b = ExtractedItem(type="event", title="Pay CLP bill", evidence_quote="due 15 Jan", life_kind="bill")
    assert b.type == "deadline" and b.life_kind == "bill"
    a = ExtractedItem(type="deadline", title="Dental checkup", evidence_quote="on 15 Jan", life_kind="appointment")
    assert a.type == "event" and a.life_kind == "appointment"
    # course code forces life_kind='none'
    c = ExtractedItem(type="deadline", title="COMP2011 lab", course="COMP2011",
                      evidence_quote="COMP2011 due", life_kind="bill", payee="PolyU", amount=100.0)
    assert c.life_kind == "none" and c.payee is None and c.amount is None


def test_life_kind_persists_through_db_and_mydata_export_restore(tmp_path):
    db1 = tmp_path / "orig.db"
    conn1 = connect(db1)
    sid = repo.upsert_source(conn1, "outlook", "outlook:clp@clp.com.hk")
    rid, _ = repo.insert_raw_item(
        conn1, source_id=sid, external_id="b1", title="CLP bill",
        body_text="Due 2027-01-15", url=None, fetched_at=NOW, label="simulated", received_at=NOW,
    )
    iid = repo.insert_item(conn1, rid, ItemRow(
        type="deadline", title="Pay CLP bill", evidence_quote="Due 2027-01-15",
        due_at=datetime(2027, 1, 15, 0, 0, tzinfo=HKT), time_known=False, life_kind="bill",
    ), now=NOW)
    assert conn1.execute("SELECT life_kind FROM item WHERE id = ?", (iid,)).fetchone()["life_kind"] == "bill"

    data = mydata.build_export(conn1, Settings(db_path=db1), None, now=NOW)
    exported, _, _ = mydata.export_bytes(data, now=NOW)
    conn1.close()

    db2 = tmp_path / "restored.db"
    conn2 = connect(db2)
    plan = mydata.plan_restore(conn2, exported)
    mydata.execute_restore(conn2, None, exported, expected_sha256=plan.sha256, now=NOW)
    row = conn2.execute("SELECT title, life_kind FROM item WHERE id = ?", (iid,)).fetchone()
    assert row["title"] == "Pay CLP bill" and row["life_kind"] == "bill"
    conn2.close()


def test_read_deadlines_and_search_tool_handle_life_kind(tmp_path):
    db = tmp_path / "sec.db"
    conn = connect(db)
    sid = repo.upsert_source(conn, "outlook", "outlook:info@example.com")
    rid, _ = repo.insert_raw_item(
        conn, source_id=sid, external_id="x1", title="Items",
        body_text="CLP bill and dental checkup", url=None, fetched_at=NOW, label="simulated", received_at=NOW,
    )
    repo.insert_item(conn, rid, ItemRow(
        type="deadline", title="Pay CLP bill", evidence_quote="CLP bill",
        due_at=datetime(2026, 12, 30, 0, 0, tzinfo=HKT), time_known=False, life_kind="bill",
    ), now=NOW)
    repo.insert_item(conn, rid, ItemRow(
        type="event", title="Dental checkup", evidence_quote="dental checkup",
        due_at=datetime(2026, 12, 31, 14, 0, tzinfo=HKT), time_known=True, life_kind="appointment",
    ), now=NOW)
    conn.close()

    call = FlatIntentCall(intent="read_deadlines", window_days=7, life_kind="bill")
    env = call.to_envelope("any bills this week?")
    assert isinstance(env.parsed, ReadDeadlinesIntent) and env.parsed.life_kind == "bill"

    svc = UnifiedChatService(db, Settings(db_path=db), llm=_FakeLLM({}))
    svc._now = lambda: NOW
    res = svc._execute_safe_sync(ReadDeadlinesIntent(window_days=7, life_kind="bill"))
    assert [it["title"] for it in res.card_payload["items"]] == ["Pay CLP bill"]
    assert res.card_payload["items"][0]["life_kind"] == "bill"

    ctx = ToolContext(db_path=db, settings=Settings(db_path=db), llm=_FakeLLM({}), owner_request="upcoming", now_fn=lambda: NOW)
    sres = run_search(SearchArgs(query="CLP", scope="deadlines"), ctx)
    assert "(deadline, bill)" in sres.text
    sres_up = run_search(SearchArgs(query="upcoming", scope="deadlines"), ctx)
    assert "(deadline, bill)" in sres_up.text
    assert "(event, appointment)" in sres_up.text


# --- Part 3: bill vault storage, invited_only, mail_skip_decision, offline requeue ----------------


def test_bill_amount_checked_in_text_stored_in_vault_never_in_item(tmp_path, monkeypatch):
    fdb_path = tmp_path / "finance.db"
    monkeypatch.setenv("FINANCE_DB_PATH", str(fdb_path))
    monkeypatch.setenv("FINANCE_DB_ENCRYPT", "0")
    monkeypatch.setenv("FINANCE_DB_DPAPI", "0")

    body = "Dear customer, your CLP electricity bill for account 1234567890 is HKD 580.40, due on 2027-01-12."
    fake = _FakeLLM({
        "triage": triage.TriageDecision(bucket="course_or_deadline", reason="electricity bill"),
        "extract": ExtractResult(items=[ExtractedItem(
            type="deadline",
            title="Pay CLP bill HKD 580.40 acct 1234567890",
            due_at="2027-01-12",
            evidence_quote="CLP electricity bill for account 1234567890 is HKD 580.40, due on 2027-01-12.",
            life_kind="bill",
            payee="CLP",
            amount=580.40,
            currency="HKD",
        )]),
    })
    conn = connect(tmp_path / "sec.db")
    settings = Settings(db_path=tmp_path / "sec.db", llm_triage=True, account_vaults=False)
    page = FetchedPage(
        kind="outlook", source_name="outlook:billing@clp.com.hk", external_id="clp-1",
        title="CLP electricity bill", body_text=body, url=None, received=NOW,
    )
    ingest(conn, fake, settings, [page], now=NOW)
    row = conn.execute("SELECT title, life_kind, type FROM item").fetchone()
    assert row["life_kind"] == "bill"
    assert row["type"] == "deadline"
    assert row["title"] == "Pay CLP bill"
    assert "580" not in row["title"]
    assert "1234567890" not in row["title"]
    conn.close()

    fconn = finance_db.connect(fdb_path)
    bills = finance_db.list_bills(fconn)
    assert len(bills) == 1
    assert bills[0].biller == "CLP"
    assert bills[0].amount_hkd == pytest.approx(580.40)
    assert bills[0].due_date == "2027-01-12"
    fconn.close()


def test_invented_bill_amount_is_dropped():
    body = "Your Towngas bill is due on 2027-01-18."
    fake = _FakeLLM({
        "extract": ExtractResult(items=[ExtractedItem(
            type="deadline", title="Pay Towngas bill", due_at="2027-01-18",
            evidence_quote="Your Towngas bill is due on 2027-01-18.",
            life_kind="bill", payee="Towngas", amount=999.0, currency="HKD",
        )]),
    })
    items, _ = extract_from_text(fake, text=body, source="outlook:towngas", received=NOW, now=NOW, tz=HKT)
    assert len(items) == 1
    assert items[0].bill_amount is None


def test_invited_only_prefixes_invitation_without_word_list():
    body = "Tech Meetup on 2027-01-20 at 18:00."
    fake = _FakeLLM({
        "extract": ExtractResult(items=[ExtractedItem(
            type="event", title="Tech Meetup", due_at="2027-01-20T18:00", time_known=True,
            evidence_quote="Tech Meetup on 2027-01-20 at 18:00.",
            life_kind="none", invited_only="yes",
        )]),
    })
    items, _ = extract_from_text(
        fake, text=body, source="outlook:events@example.com", received=NOW, now=NOW, tz=HKT,
        disabled_item_rules=frozenset({"invitation"}),
    )
    assert len(items) == 1
    assert items[0].title == "Invitation: Tech Meetup"
    assert items[0].is_mandatory is False


def test_mail_skip_decision_skips_keyword_filter_when_ai_on_and_requeues_offline(tmp_path):
    conn = connect(tmp_path / "sec.db")
    sid = repo.upsert_source(conn, "outlook", "outlook:promo@shop.example")
    rid, _ = repo.insert_raw_item(
        conn, source_id=sid, external_id="p1", title="Flash sale 50% discount",
        body_text="Limited offer, unsubscribe here.", url=None, fetched_at=NOW, label="simulated", received_at=NOW,
    )
    row = repo.pending_raw_items(conn)[0]

    # AI on -> goes to MODEL, never keyword-skipped
    assert mail_skip_decision(row, Interests(), use_model=True) == (False, MODEL)

    # AI off -> keyword-skipped with offline: prefix
    skip, reason = mail_skip_decision(row, Interests(), use_model=False)
    assert skip is True and reason.startswith("offline:")

    # Ingest with AI off marks it "Not read by the AI yet"; ingest with AI on requeues it for the AI
    fake_off = _FakeLLM({})
    ingest(conn, fake_off, Settings(db_path=tmp_path / "sec.db", llm_triage=False, account_vaults=False), [], now=NOW)
    skipped = repo.filtered_raw_items(conn)
    assert len(skipped) == 1
    assert skipped[0]["filtered_reason"].startswith("offline:")
    assert skipped[0]["filtered_detail"] == "Not read by the AI yet"

    fake_on = _FakeLLM({
        "triage": triage.TriageDecision(bucket="promo_or_fyi", reason="shop discount advert"),
    })
    ingest(conn, fake_on, Settings(db_path=tmp_path / "sec.db", llm_triage=True, account_vaults=False), [], now=NOW)
    assert any(step == "triage" for step, _, _ in fake_on.calls)
    skipped_after = repo.filtered_raw_items(conn)
    assert len(skipped_after) == 1
    assert skipped_after[0]["filtered_reason"] == "triage:promo"
    conn.close()


def test_is_finance_email_keeps_banks_and_lets_non_bank_bills_through():
    assert is_finance_email("HSBC <alerts@hsbc.com.hk>", "Your e-statement") is True
    assert is_finance_email("CLP <ebill@clp.com.hk>", "Your electricity bill due 15 Jan") is False
    assert is_finance_email("Vendor <billing@vendor.example>", "Invoice #12345 due") is False
