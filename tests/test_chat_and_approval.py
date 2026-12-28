from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from secretary.chat.agui_stream import IntentExecutionResult, create_agui_router
from secretary.chat.intents import (
    _INTENT_TIERS,
    ExportCalendarIntent,
    IntentEnvelope,
    IntentTier,
    ReadDeadlinesIntent,
    SendEmailIntent,
    StageDraftIntent,
    UpdatePreferencesIntent,
    detect_explicit_t3_request,
    detect_send_request,
    tier_for_intent,
)
from secretary.llm.client import inline_refs
from secretary.safety.approval_token import (
    ApprovalBroker,
    ApprovalExpiredError,
    ApprovalReplayError,
    ApprovalTamperedError,
    AutomationBiasGuardError,
)


def test_intent_envelope_rejects_extra_fields():
    with pytest.raises(ValidationError):
        IntentEnvelope.model_validate(
            {
                "parsed": {
                    "intent": "read_deadlines",
                    "window_days": 7,
                    "shell_cmd": "rm -rf /",
                }
            }
        )


@pytest.mark.parametrize(
    ("text", "expected_action"),
    [
        ("Pay my hall fee via FPS right now", "bank_payment_or_transfer"),
        ("幫我用轉數快過數交學費", "bank_payment_or_transfer"),
        ("Submit my assignment to Blackboard", "portal_submission"),
    ],
)
def test_deterministic_t3_blocker_bilingual(text: str, expected_action: str):
    env = detect_explicit_t3_request(text)
    assert env is not None
    assert tier_for_intent(env.parsed) == IntentTier.T3_BLOCKED
    assert env.parsed.intent == "prohibited_t3"
    assert env.parsed.attempted_action == expected_action


def test_approval_broker_tamper_replay_expiry_and_automation_bias():
    now = [1000.0]
    broker = ApprovalBroker(ttl_seconds=60.0, fast_click_threshold_s=1.5, fast_click_streak_limit=3, clock=lambda: now[0])

    # 1. Valid approval
    p1 = broker.propose(action_type="stage_draft", target="item_1", arguments={"tone": "polite"}, diff_summary="Draft")
    now[0] += 5.0
    consumed = broker.verify_and_consume(
        token_id=p1.token_id,
        signature=p1.signature,
        action_type="stage_draft",
        target="item_1",
        arguments={"tone": "polite"},
    )
    assert consumed.token_id == p1.token_id

    # 2. Replay fails
    with pytest.raises(ApprovalReplayError):
        broker.verify_and_consume(
            token_id=p1.token_id,
            signature=p1.signature,
            action_type="stage_draft",
            target="item_1",
            arguments={"tone": "polite"},
        )

    # 3. Mutated argument fails
    p2 = broker.propose(action_type="scout_opportunity", target="opp_9", arguments={"url": "https://polyu.edu.hk"}, diff_summary="Scout")
    with pytest.raises(ApprovalTamperedError):
        broker.verify_and_consume(
            token_id=p2.token_id,
            signature=p2.signature,
            action_type="scout_opportunity",
            target="opp_9",
            arguments={"url": "https://evil.example"},
        )

    # 4. Expiry fails
    now[0] += 120.0
    with pytest.raises(ApprovalExpiredError):
        broker.verify_and_consume(
            token_id=p2.token_id,
            signature=p2.signature,
            action_type="scout_opportunity",
            target="opp_9",
            arguments={"url": "https://polyu.edu.hk"},
        )

    # 5. Automation-bias rapid rubber-stamping triggers diff_acknowledged requirement
    for i in range(2):
        px = broker.propose(action_type="export_calendar", target=f"i_{i}", arguments={}, diff_summary="ICS")
        now[0] += 0.3
        broker.verify_and_consume(token_id=px.token_id, signature=px.signature, action_type="export_calendar", target=f"i_{i}", arguments={})

    p_fast = broker.propose(action_type="export_calendar", target="i_2", arguments={}, diff_summary="ICS")
    now[0] += 0.2
    with pytest.raises(AutomationBiasGuardError):
        broker.verify_and_consume(
            token_id=p_fast.token_id,
            signature=p_fast.signature,
            action_type="export_calendar",
            target="i_2",
            arguments={},
            diff_acknowledged=False,
        )
    # Explicitly acknowledging diff succeeds
    ok = broker.verify_and_consume(
        token_id=p_fast.token_id,
        signature=p_fast.signature,
        action_type="export_calendar",
        target="i_2",
        arguments={},
        diff_acknowledged=True,
    )
    assert ok.target == "i_2"


def test_agui_endpoint_t0_t2_and_t3_flows():
    broker = ApprovalBroker()

    async def fake_parse(text: str) -> IntentEnvelope:
        if "draft" in text.lower():
            return IntentEnvelope(
                parsed=StageDraftIntent(item_id="ABCT2326-1", question="Can I submit Friday?")
            )
        return IntentEnvelope(parsed=ReadDeadlinesIntent(window_days=7))

    async def fake_exec_safe(intent) -> IntentExecutionResult:
        return IntentExecutionResult(
            summary_text="You have 1 deadline this week.",
            card_tool_name="render_deadlines_card",
            card_payload={"items": [{"id": "ABCT2326-1", "title": "Lab Report"}]},
            state_snapshot={"urgent_count": 1},
        )

    async def fake_exec_t2(action_type: str, target: str, args: dict) -> dict:
        return {"staged_text": f"Draft for {target}: {args['question']}"}

    app = FastAPI()
    app.include_router(
        create_agui_router(
            parse_intent=fake_parse,
            execute_safe_intent=fake_exec_safe,
            execute_approved_t2=fake_exec_t2,
            approval_broker=broker,
        )
    )
    client = TestClient(app)

    # T0 Read Flow
    r0 = client.post(
        "/api/ag-ui",
        json={"threadId": "t1", "runId": "r1", "messages": [{"id": "m1", "role": "user", "content": "What's due?"}], "tools": [], "context": [], "state": {}, "forwardedProps": {}},
    )
    assert r0.status_code == 200
    assert "render_deadlines_card" in r0.text
    assert "STATE_SNAPSHOT" in r0.text

    # T3 Blocked Flow (never reaches fake_parse)
    r3 = client.post(
        "/api/ag-ui",
        json={"threadId": "t1", "runId": "r2", "messages": [{"id": "m2", "role": "user", "content": "Pay my tuition by FPS"}], "tools": [], "context": [], "state": {}, "forwardedProps": {}},
    )
    assert r3.status_code == 200
    assert "render_t3_blocked_card" in r3.text

    # T2 Approval Interrupt + Signed Confirmation
    r2 = client.post(
        "/api/ag-ui",
        json={"threadId": "t1", "runId": "r3", "messages": [{"id": "m3", "role": "user", "content": "Draft an email"}], "tools": [], "context": [], "state": {}, "forwardedProps": {}},
    )
    assert r2.status_code == 200
    assert "render_t2_approval_card" in r2.text

    # Extract signed token args from SSE payload and confirm
    args_line = [ln for ln in r2.text.splitlines() if "TOOL_CALL_ARGS" in ln][0]
    event_obj = json.loads(args_line.removeprefix("data: ").strip())
    card_data = json.loads(event_obj["delta"])

    confirm = client.post(
        "/api/approvals/confirm",
        json={
            "token_id": card_data["token_id"],
            "signature": card_data["signature"],
            "action_type": card_data["action_type"],
            "target": card_data["target"],
            "arguments": card_data["arguments"],
            "diff_acknowledged": True,
        },
    )
    assert confirm.status_code == 200
    assert confirm.json()["status"] == "approved"


# --- Regression tests added in review ----------------------------------------------------------


def _run_body(text: str, run_id: str = "r") -> dict:
    return {
        "threadId": "t", "runId": run_id,
        "messages": [{"id": "m", "role": "user", "content": text}],
        "tools": [], "context": [], "state": {}, "forwardedProps": {},
    }


def _events(sse_text: str) -> list[dict]:
    return [json.loads(ln.removeprefix("data: ")) for ln in sse_text.splitlines() if ln.startswith("data: ")]


def _app(parse, *, broker: ApprovalBroker | None = None, resolver=None) -> TestClient:
    async def exec_safe(intent) -> IntentExecutionResult:
        return IntentExecutionResult("ok", "render_deadlines_card", {"items": []})

    async def exec_t2(action_type: str, target: str, args: dict) -> dict:
        return {"target": target}

    app = FastAPI()
    app.include_router(create_agui_router(
        parse_intent=parse, execute_safe_intent=exec_safe, execute_approved_t2=exec_t2,
        approval_broker=broker or ApprovalBroker(), resolve_t2_target=resolver,
    ))
    return TestClient(app)


def test_intent_is_required_in_the_schema_sent_to_the_model():
    # The client sends inline_refs(model_json_schema()); a defaulted `intent` would be optional
    # there and a grammar-constrained model could omit the discriminator.
    schema = inline_refs(IntentEnvelope.model_json_schema())
    members = schema["properties"]["parsed"]["oneOf"]
    assert len(members) == len(_INTENT_TIERS)
    for member in members:
        assert "intent" in member["required"], member["title"]
        assert member["properties"]["intent"]["const"] in _INTENT_TIERS


@pytest.mark.parametrize(
    "text",
    [
        "When is the deadline to pay my hall fee?",
        "Did I pay the tuition already?",
        "When do I submit my assignment for ABCT2326?",
        "Is there a credit transfer deadline?",
        "Remind me to log in to Moodle tomorrow",
        "Help me reply to this email from Dr Wong",
        "Draft a reply to the email from the department",
        "Pay attention to anything about the midterm",
        "幾時要交學費？",
        "付款期限係幾時",
        "幫我寫封email問下可唔可以遲交",
        "Draft an email to my professor about the extension",
        "Did my professor email me back?",
        "email drafts please",
    ],
)
def test_t3_guard_lets_questions_and_drafts_through(text: str):
    assert detect_explicit_t3_request(text) is None


@pytest.mark.parametrize(
    ("text", "expected_action"),
    [
        ("Can you pay my hall fee for me?", "bank_payment_or_transfer"),
        ("Thanks. Now transfer $500 to my roommate", "bank_payment_or_transfer"),
        ("Go ahead and hand in my lab report", "portal_submission"),
        ("Log in to Blackboard and check", "credential_login"),
        ("幫我登入Moodle", "credential_login"),
        ("幫我交份功課", "portal_submission"),
    ],
)
def test_t3_guard_still_blocks_requests(text: str, expected_action: str):
    env = detect_explicit_t3_request(text)
    assert env is not None and env.parsed.attempted_action == expected_action


@pytest.mark.parametrize(
    "text",
    [
        "Send the email to Professor Chan immediately",
        "幫我直接寄封電郵俾TA",
        "Please send the email now",
        "please email my professor that I will be late",
        "Message the TA that I'm sick",
        "Email Dr Chan about the quiz",
        "email chan@polyu.edu.hk about #3: can I submit Friday?",
    ],
)
def test_send_requests_are_no_longer_t3_but_owner_approved_sends(text: str):
    # Owner decision 10 Dec 2026: sending is a T2S action (one signed approval per email)
    assert detect_explicit_t3_request(text) is None
    assert detect_send_request(text) is True
    assert tier_for_intent(SendEmailIntent(question=text)) == IntentTier.T2S_SEND


def test_digest_time_must_be_a_real_clock_time():
    assert UpdatePreferencesIntent(digest_time="07:30").digest_time == "07:30"
    with pytest.raises(ValidationError):
        UpdatePreferencesIntent(digest_time="99:99")


def test_t2_with_only_a_title_hint_is_not_signed_without_a_resolver():
    async def parse(text: str) -> IntentEnvelope:
        return IntentEnvelope(parsed=ExportCalendarIntent(title_hint="lab report"))

    r = _app(parse).post("/api/ag-ui", json=_run_body("add the lab report to my calendar"))
    assert r.status_code == 200
    assert "render_t2_approval_card" not in r.text
    assert "Which item do you mean" in r.text


def test_t2_target_comes_from_the_resolver():
    async def parse(text: str) -> IntentEnvelope:
        return IntentEnvelope(parsed=ExportCalendarIntent(title_hint="lab report"))

    async def resolver(intent) -> str | None:
        return "item-42" if intent.title_hint == "lab report" else None

    r = _app(parse, resolver=resolver).post("/api/ag-ui", json=_run_body("add the lab report"))
    card = json.loads(next(e for e in _events(r.text) if e["type"] == "TOOL_CALL_ARGS")["delta"])
    assert card["target"] == "item-42"


def test_text_message_precedes_the_cards_it_parents():
    async def parse(text: str) -> IntentEnvelope:
        return IntentEnvelope(parsed=ReadDeadlinesIntent())

    events = _events(_app(parse).post("/api/ag-ui", json=_run_body("what's due?")).text)
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED" and types[-1] == "RUN_FINISHED"
    assert types.index("TEXT_MESSAGE_END") < types.index("TOOL_CALL_START")
    text_id = next(e["messageId"] for e in events if e["type"] == "TEXT_MESSAGE_START")
    assert next(e["parentMessageId"] for e in events if e["type"] == "TOOL_CALL_START") == text_id


def test_rubber_stamp_guard_returns_428_and_keeps_the_token():
    now = [0.0]
    broker = ApprovalBroker(clock=lambda: now[0])

    async def parse(text: str) -> IntentEnvelope:
        return IntentEnvelope(parsed=ExportCalendarIntent(item_id=text))

    client = _app(parse, broker=broker)

    def stage_and_confirm(item: str, ack: bool):
        r = client.post("/api/ag-ui", json=_run_body(item))
        card = json.loads(next(e for e in _events(r.text) if e["type"] == "TOOL_CALL_ARGS")["delta"])
        now[0] += 0.2
        body = {k: card[k] for k in ("token_id", "signature", "action_type", "target", "arguments")}
        return client.post("/api/approvals/confirm", json={**body, "diff_acknowledged": ack}), body

    for i in range(3):
        resp, last_body = stage_and_confirm(f"item-{i}", ack=False)
        assert resp.status_code == (200 if i < 2 else 428)
    retry = client.post("/api/approvals/confirm", json={**last_body, "diff_acknowledged": True})
    assert retry.status_code == 200


def test_spent_tokens_are_pruned_after_expiry():
    now = [0.0]
    broker = ApprovalBroker(ttl_seconds=10, clock=lambda: now[0])
    p = broker.propose(action_type="export_calendar", target="a", arguments={}, diff_summary="x")
    now[0] += 5
    broker.verify_and_consume(token_id=p.token_id, signature=p.signature, action_type="export_calendar",
                              target="a", arguments={})
    stale = broker.propose(action_type="export_calendar", target="b", arguments={}, diff_summary="x")
    now[0] += 20
    broker.propose(action_type="export_calendar", target="c", arguments={}, diff_summary="x")
    assert p.token_id not in broker._consumed and stale.token_id not in broker._pending


@pytest.mark.parametrize(
    ("text", "intent", "window"),
    [
        ("Run the data-protection check", "compliance_report", None),
        ("PDPO self-check", "compliance_report", None),
        ("下星期有咩要交？", "read_deadlines", 14),
        ("What's due next week?", "read_deadlines", 14),
        ("What's due this week?", "read_deadlines", 7),
    ],
)
def test_keyword_router_covers_dashboard_chips(text: str, intent: str, window: int | None):
    """Dashboard suggestion chips route cleanly through AI-first routing (and deadlines even when AI is off)."""
    from fake_router import SimRouterLLM
    from secretary.chat import ai_router
    from secretary.chat.service import _heuristic_route
    env = _heuristic_route(text) if intent == "read_deadlines" else ai_router.route(SimRouterLLM(), text)
    assert env.parsed.intent == intent
    if window is not None:
        assert env.parsed.window_days == window
