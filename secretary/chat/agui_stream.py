from __future__ import annotations

import asyncio
import inspect
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ag_ui.core import (
    EventType,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict

from secretary.chat.ai_router import asks_about_pasted
from secretary.chat.intents import (
    IntentEnvelope,
    IntentTier,
    IntentUnion,
    ProhibitedT3Intent,
    detect_explicit_t3_request,
    tier_for_intent,
)
from secretary.safety.approval_token import ApprovalBroker, ApprovalError, AutomationBiasGuardError


@dataclass(frozen=True)
class IntentExecutionResult:
    summary_text: str
    card_tool_name: str
    card_payload: dict[str, Any]
    state_snapshot: dict[str, Any] | None = None
    # A lesson the owner may approve after a correction (docs/EXPLAIN_CORRECT_SPEC.md B3): {correction_id, arguments,
    # question, diff_summary}. The router signs it as a `save_lesson` T2 card; nothing is saved without that approval.
    offer: dict[str, Any] | None = None


ParseIntentFn = Callable[[str], Awaitable[IntentEnvelope]]
ExecuteSafeIntentFn = Callable[[IntentUnion], Awaitable[IntentExecutionResult]]
ExecuteApprovedT2Fn = Callable[[str, str, dict[str, Any]], Awaitable[dict[str, Any]]]
# Maps a T2 intent to the exact stored id it acts on (e.g. title_hint -> item id), or None if it
# cannot be pinned down. The approval token is signed over this id, never over a fuzzy hint.
ResolveT2TargetFn = Callable[[IntentUnion], Awaitable[str | None]]
# Human-readable line for the approval card (e.g. "Make a calendar file for #12 [ABCT2326] Lab report").
DescribeT2TargetFn = Callable[[IntentUnion, str], Awaitable[str]]
# Extra arguments signed into the approval token (e.g. {"bound_url": ...} for scout), so the action
# runs only if they still hold when the owner clicks Approve.
BindT2ArgumentsFn = Callable[[IntentUnion, str], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class SendPreparation:
    """A T2S email ready for the owner's approval card.

    `arguments` is what the approval token signs (it contains `email`, the exact From, To, Cc,
    subject and body); `email` is the same dict, shown on the card unchanged."""

    arguments: dict[str, Any]
    email: dict[str, Any]
    diff_summary: str
    warnings: tuple[str, ...] = ()  # outbound-guard notes shown on the card (e.g. it holds one of your own details)


# (intent, resolved item id or None, the owner's raw message) -> a card, or a reply explaining
# why no email can be staged (sending off, no owner-given recipient, daily limit, ...).
PreviewT2Fn = Callable[[str, str, dict[str, Any]], Awaitable[dict[str, Any]]]
PrepareSendEmailFn = Callable[[IntentUnion, str | None, str], Awaitable["SendPreparation | str"]]
ClarifyT2TargetFn = Callable[[IntentUnion, str, str], Awaitable[str | None]]
ShouldUseLoopFn = Callable[[str, IntentEnvelope], bool]
RunAgentLoopFn = Callable[[str, str, Callable[[dict[str, Any]], None]], Awaitable[IntentExecutionResult]]

MAX_USER_TEXT_CHARS = 2000
_CLARIFY_TARGET = (
    "Which item do you mean? Give me the course code or the exact title, and I'll stage it for your approval."
)


class ApproveT2Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token_id: str
    signature: str
    action_type: str
    target: str
    arguments: dict[str, Any]
    diff_acknowledged: bool = False


def _extract_last_user_text(input_data: RunAgentInput) -> str:
    for msg in reversed(input_data.messages):
        if getattr(msg, "role", None) == "user":
            content = getattr(msg, "content", "")
            if isinstance(content, str) and content.strip():
                return content.strip()[:MAX_USER_TEXT_CHARS]
    return ""


def _extract_recent_context(input_data: RunAgentInput, *, max_messages: int = 4, max_chars: int = 1200,
                            per_message: int = 350) -> str:
    """Format up to the last `max_messages` messages before the final user message."""
    msgs = list(input_data.messages or [])
    last_user = -1
    for i in range(len(msgs) - 1, -1, -1):
        if getattr(msgs[i], "role", None) == "user":
            last_user = i
            break
    if last_user <= 0:
        return ""
    prior = msgs[max(0, last_user - max_messages):last_user]
    lines: list[str] = []
    for m in prior:
        role = str(getattr(m, "role", "") or "").lower()
        content = getattr(m, "content", "")
        if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
            continue
        label = "User" if role == "user" else "Assistant"
        clean = " ".join(content.split())[:per_message]
        lines.append(f"{label}: {clean}")
    text = "\n".join(lines)
    return text[-max_chars:]


async def _default_t2_target(intent: IntentUnion) -> str | None:
    """Without a resolver only an explicit id is accepted; a title_hint alone is not signed."""
    return getattr(intent, "item_id", None) or getattr(intent, "opp_id", None)


def _emit_tool_card(
    encoder: EventEncoder,
    *,
    tool_name: str,
    payload: dict[str, Any],
    parent_message_id: str,
) -> list[str]:
    tool_call_id = f"tc_{uuid.uuid4().hex[:12]}"
    args_json = json.dumps(payload, ensure_ascii=False)
    return [
        encoder.encode(
            ToolCallStartEvent(
                type=EventType.TOOL_CALL_START,
                tool_call_id=tool_call_id,
                tool_call_name=tool_name,
                parent_message_id=parent_message_id,
            )
        ),
        encoder.encode(
            ToolCallArgsEvent(
                type=EventType.TOOL_CALL_ARGS,
                tool_call_id=tool_call_id,
                delta=args_json,
            )
        ),
        encoder.encode(
            ToolCallEndEvent(
                type=EventType.TOOL_CALL_END,
                tool_call_id=tool_call_id,
            )
        ),
    ]


def create_agui_router(
    *,
    parse_intent: ParseIntentFn,
    execute_safe_intent: ExecuteSafeIntentFn,
    execute_approved_t2: ExecuteApprovedT2Fn,
    approval_broker: ApprovalBroker,
    resolve_t2_target: ResolveT2TargetFn | None = None,
    describe_t2_target: DescribeT2TargetFn | None = None,
    bind_t2_arguments: BindT2ArgumentsFn | None = None,
    prepare_send_email: PrepareSendEmailFn | None = None,
    preview_t2: PreviewT2Fn | None = None,
    clarify_t2_target: ClarifyT2TargetFn | None = None,
    should_use_agent_loop: ShouldUseLoopFn | None = None,
    run_agent_loop: RunAgentLoopFn | None = None,
    write_here: Callable[..., Awaitable[IntentEnvelope | None]] | None = None,
    runs_at_once: Callable[[str, dict[str, Any]], bool] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["ag-ui"])
    resolve_target = resolve_t2_target or _default_t2_target
    clarify_target = clarify_t2_target or getattr(getattr(resolve_t2_target, "__self__", None), "clarify_t2_target", None)

    async def _without_card(action_type: str, target: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        """"Talk to the AI" is on and this is a basic change (agent_loop/auto_yes.py): done now, no card."""
        if runs_at_once is None or not runs_at_once(action_type, arguments):
            return None
        return await execute_approved_t2(action_type, target, dict(arguments))

    @router.post("/ag-ui")
    async def run_agui_agent(input_data: RunAgentInput, request: Request) -> StreamingResponse:
        encoder = EventEncoder(accept=request.headers.get("accept"))

        async def event_stream():
            msg_id = f"msg_{uuid.uuid4().hex[:12]}"
            yield encoder.encode(
                RunStartedEvent(
                    type=EventType.RUN_STARTED,
                    thread_id=input_data.thread_id,
                    run_id=input_data.run_id,
                )
            )

            try:
                user_text = _extract_last_user_text(input_data)
                if not user_text:
                    raise ValueError("Empty user message.")

                # Step 1: Deterministic pre-LLM T3 guard + Local Intent Router
                yield encoder.encode(StepStartedEvent(type=EventType.STEP_STARTED, step_name="intent_route"))
                # First: is this a text for the box he clicked? It only ever becomes text there, so a letter about paying
                # or submitting something is no such request.
                envelope = (await write_here(user_text, thread_id=input_data.thread_id, run_id=input_data.run_id)
                            if write_here is not None else None)
                if envelope is None and not asks_about_pasted(user_text):
                    envelope = detect_explicit_t3_request(user_text)
                if envelope is None:
                    recent_ctx = _extract_recent_context(input_data)
                    if "recent_context" in inspect.signature(parse_intent).parameters:
                        envelope = await parse_intent(user_text, recent_context=recent_ctx)
                    else:
                        envelope = await parse_intent(user_text)
                tier = tier_for_intent(envelope.parsed)
                yield encoder.encode(StepFinishedEvent(type=EventType.STEP_FINISHED, step_name="intent_route"))

                # Cards are emitted AFTER the text message that owns them: @ag-ui/client attaches a
                # TOOL_CALL_START to the last message only when its id equals parent_message_id,
                # otherwise it creates a new message with that id, and the later TEXT_MESSAGE_START
                # would then duplicate the id.
                cards: list[tuple[str, dict[str, Any]]] = []
                state_snapshot: dict[str, Any] | None = None

                # Branch A: T3 Blocked (schema-impossible external action)
                # The owner is led to such a step instead of only being refused (agent_loop/lead_there.py): it stays his.
                lead_him = (tier == IntentTier.T3_BLOCKED and should_use_agent_loop is not None and run_agent_loop is not None
                            and should_use_agent_loop(user_text, envelope))
                if tier == IntentTier.T3_BLOCKED and not lead_him:
                    parsed = envelope.parsed
                    if not isinstance(parsed, ProhibitedT3Intent):  # explicit, survives python -O
                        raise TypeError("T3 tier without a ProhibitedT3Intent")
                    cards.append((
                        "render_t3_blocked_card",
                        {
                            "tier": "T3_BLOCKED",
                            "attempted_action": parsed.attempted_action,
                            "safe_t2_alternative": parsed.safe_t2_alternative,
                        },
                    ))
                    reply_text = f"Blocked ({parsed.attempted_action}): {parsed.safe_t2_alternative}"

                # Branch B: T2 Human-in-the-Loop Interrupt (signed approval card)
                elif tier == IntentTier.T2_APPROVAL:
                    target = await resolve_target(envelope.parsed)
                    if not target:
                        # Fail closed: never sign an approval for an item we could not pin down.
                        recent_ctx_t2 = _extract_recent_context(input_data)
                        custom_clarify = (
                            await clarify_target(envelope.parsed, user_text, recent_ctx_t2)
                            if clarify_target is not None
                            else None
                        )
                        reply_text = custom_clarify or _CLARIFY_TARGET
                    else:
                        intent_dict = envelope.parsed.model_dump()
                        if bind_t2_arguments is not None:
                            # facts the owner approves (e.g. the exact link) go inside the signature
                            intent_dict.update(await bind_t2_arguments(envelope.parsed, target))
                        done = await _without_card(envelope.parsed.intent, target, intent_dict)
                        if done is not None:
                            cards.append(("render_done_card", done))
                            reply_text = str(done.get("message") or "Done.")
                        else:
                            diff_summary = (
                                await describe_t2_target(envelope.parsed, target)
                                if describe_t2_target is not None
                                else f"Stage T2 action '{envelope.parsed.intent}' for '{target}'"
                            )
                            proposal = approval_broker.propose(
                                action_type=envelope.parsed.intent,
                                target=target,
                                arguments=intent_dict,
                                diff_summary=diff_summary,
                            )
                            preview = (await preview_t2(proposal.action_type, proposal.target, proposal.arguments)
                                       if preview_t2 is not None else None)
                            cards.append((
                                "render_t2_approval_card",
                                {
                                    "tier": "T2",
                                    "preview": preview,
                                    "token_id": proposal.token_id,
                                    "signature": proposal.signature,
                                    "action_type": proposal.action_type,
                                    "target": proposal.target,
                                    "arguments": proposal.arguments,
                                    "diff_summary": proposal.diff_summary,
                                    "expires_at": proposal.expires_at,
                                    "require_diff_ack": proposal.require_diff_ack,
                                },
                            ))
                            reply_text = (
                                "I staged this action for your approval. Review the card and click Approve to continue."
                            )

                # Branch B2: T2S, one email through the owner's Outlook (signed approval card)
                elif tier == IntentTier.T2S_SEND:
                    if prepare_send_email is None:
                        reply_text = "Sending email is not set up in this app. Ask me to draft it instead."
                    else:
                        target = await resolve_target(envelope.parsed)
                        prep = await prepare_send_email(envelope.parsed, target, user_text)
                        if isinstance(prep, str):
                            reply_text = prep  # fail closed: explain, sign nothing
                        else:
                            if not target:
                                target = str(prep.arguments.get("item_id") or "")
                            if not target:
                                raise ValueError("send preparation without a resolved item")
                            proposal = approval_broker.propose(
                                action_type="send_email",
                                target=target,
                                arguments=prep.arguments,
                                diff_summary=prep.diff_summary,
                            )
                            preview = (await preview_t2("send_email", proposal.target, proposal.arguments)
                                       if preview_t2 is not None else None)
                            cards.append((
                                "render_t2_approval_card",
                                {
                                    "tier": "T2S",
                                    "preview": preview,
                                    "token_id": proposal.token_id,
                                    "signature": proposal.signature,
                                    "action_type": proposal.action_type,
                                    "target": proposal.target,
                                    "arguments": proposal.arguments,
                                    "email": prep.email,
                                    "warnings": list(prep.warnings),
                                    "diff_summary": proposal.diff_summary,
                                    "expires_at": proposal.expires_at,
                                    "require_diff_ack": proposal.require_diff_ack,
                                },
                            ))
                            btn = "Save to Drafts" if prep.arguments.get("mode") == "drafts" else "Send email"
                            reply_text = (f"Here is the email. Nothing is sent until you check it and click {btn}.")

                # Branch C: General agent loop (for open multi-step prompts that fast paths can't answer)
                elif lead_him or (should_use_agent_loop is not None and run_agent_loop is not None
                                  and should_use_agent_loop(user_text, envelope)):
                    # A task gets more than the router: what an earlier reply found (two dates that disagree) comes late in it.
                    recent_ctx = _extract_recent_context(input_data, max_messages=10, max_chars=6000, per_message=1200)
                    accepts_ctx = "recent_context" in inspect.signature(run_agent_loop).parameters
                    loop = asyncio.get_running_loop()
                    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

                    def _on_event(ev_payload: dict[str, Any]) -> None:
                        loop.call_soon_threadsafe(queue.put_nowait, ev_payload)

                    async def _exec_loop() -> IntentExecutionResult:
                        try:
                            if accepts_ctx:
                                return await run_agent_loop(user_text, input_data.run_id, _on_event,
                                                            recent_context=recent_ctx)
                            return await run_agent_loop(user_text, input_data.run_id, _on_event)
                        finally:
                            loop.call_soon_threadsafe(queue.put_nowait, None)

                    task = asyncio.create_task(_exec_loop())
                    active_step: str | None = None
                    while True:
                        ev = await queue.get()
                        if ev is None:
                            break
                        etype = ev.get("type")
                        if etype == "step_started":
                            active_step = f"step_{ev.get('step', 0)}_{ev.get('tool', 'plan')}"
                            yield encoder.encode(StepStartedEvent(type=EventType.STEP_STARTED, step_name=active_step))
                        elif etype == "step_finished":
                            sname = active_step or f"step_{ev.get('step', 0)}_{ev.get('tool', 'plan')}"
                            yield encoder.encode(StepFinishedEvent(type=EventType.STEP_FINISHED, step_name=sname))
                            active_step = None
                    result = await task
                    cards.append((result.card_tool_name, result.card_payload))
                    state_snapshot = result.state_snapshot
                    reply_text = result.summary_text or "Done."
                    if result.offer:
                        offer_proposal = approval_broker.propose(
                            action_type=str(result.offer.get("action_type") or "agent_loop_step"),
                            target=str(result.offer.get("target") or ""),
                            arguments=dict(result.offer["arguments"]),
                            diff_summary=str(result.offer["diff_summary"]),
                        )
                        offer_preview = (await preview_t2(offer_proposal.action_type, offer_proposal.target, offer_proposal.arguments)
                                         if preview_t2 is not None else None)
                        cards.append((
                            "render_t2_approval_card",
                            {
                                "tier": ("T2S" if offer_proposal.action_type == "send_email"
                                         or offer_proposal.arguments.get("tier") == "T2S" else "T2"),
                                "preview": offer_preview,
                                "token_id": offer_proposal.token_id,
                                "signature": offer_proposal.signature,
                                "action_type": offer_proposal.action_type,
                                "target": offer_proposal.target,
                                "arguments": offer_proposal.arguments,
                                "diff_summary": offer_proposal.diff_summary,
                                "expires_at": offer_proposal.expires_at,
                                "require_diff_ack": offer_proposal.require_diff_ack,
                                **({"email": result.offer["email"], "warnings": list(result.offer.get("warnings") or [])}
                                   if result.offer.get("email") else {}),
                                "title": str(result.offer.get("question") or "Approve this step?"),
                                "approve_label": str(result.offer.get("approve_label") or "Approve"),
                                "cancel_label": str(result.offer.get("cancel_label") or "Cancel"),
                            },
                        ))

                # Branch D: T0 / T1 Safe Execution
                else:
                    yield encoder.encode(StepStartedEvent(type=EventType.STEP_STARTED, step_name="execute_service"))
                    result = await execute_safe_intent(envelope.parsed)
                    yield encoder.encode(StepFinishedEvent(type=EventType.STEP_FINISHED, step_name="execute_service"))
                    cards.append((result.card_tool_name, result.card_payload))
                    state_snapshot = result.state_snapshot
                    reply_text = result.summary_text or "Done."
                    done = await _without_card(str(result.offer.get("action_type") or "save_lesson"), str(result.offer.get("target") or ""),
                                               dict(result.offer["arguments"])) if result.offer else None
                    if done is not None:
                        cards[-1] = ("render_done_card", done)
                        reply_text = str(done.get("message") or "Done.")
                    elif result.offer:
                        # a lesson after a correction, or a browser step that waits for the owner
                        lesson = approval_broker.propose(
                            action_type=str(result.offer.get("action_type") or "save_lesson"),
                            target=str(result.offer.get("target") or result.offer["correction_id"]),
                            arguments=dict(result.offer["arguments"]),
                            diff_summary=str(result.offer["diff_summary"]),
                        )
                        lesson_preview = (await preview_t2(lesson.action_type, lesson.target, lesson.arguments)
                                          if preview_t2 is not None else None)
                        cards.append((
                            "render_t2_approval_card",
                            {
                                "tier": "T2",
                                "preview": lesson_preview,
                                "token_id": lesson.token_id,
                                "signature": lesson.signature,
                                "action_type": lesson.action_type,
                                "target": lesson.target,
                                "arguments": lesson.arguments,
                                "diff_summary": lesson.diff_summary,
                                "expires_at": lesson.expires_at,
                                "require_diff_ack": lesson.require_diff_ack,
                                "title": str(result.offer["question"]),
                                "approve_label": str(result.offer.get("approve_label") or "Yes, remember"),
                                "cancel_label": str(result.offer.get("cancel_label") or "Just this once"),
                            },
                        ))

                # Assistant text message first (non-empty delta per AG-UI spec), then its cards
                yield encoder.encode(
                    TextMessageStartEvent(
                        type=EventType.TEXT_MESSAGE_START,
                        message_id=msg_id,
                        role="assistant",
                    )
                )
                yield encoder.encode(
                    TextMessageContentEvent(
                        type=EventType.TEXT_MESSAGE_CONTENT,
                        message_id=msg_id,
                        delta=reply_text,
                    )
                )
                yield encoder.encode(
                    TextMessageEndEvent(
                        type=EventType.TEXT_MESSAGE_END,
                        message_id=msg_id,
                    )
                )
                note = getattr(getattr(parse_intent, "__self__", None), "note_chat_turn", None)
                if callable(note):
                    note(user_text, reply_text)
                ask_next = getattr(getattr(parse_intent, "__self__", None), "next_choices", None)
                if callable(ask_next) and not any(c[0] in ("render_t2_approval_card", "render_t3_blocked_card", "render_signin_card") for c in cards):
                    if names := await ask_next(reply_text):
                        cards.append(("render_choice_card", {"choices": names}))
                for tool_name, payload in cards:
                    for chunk in _emit_tool_card(
                        encoder, tool_name=tool_name, payload=payload, parent_message_id=msg_id
                    ):
                        yield chunk
                if state_snapshot is not None:
                    yield encoder.encode(
                        StateSnapshotEvent(type=EventType.STATE_SNAPSHOT, snapshot=state_snapshot)
                    )
                yield encoder.encode(
                    RunFinishedEvent(
                        type=EventType.RUN_FINISHED,
                        thread_id=input_data.thread_id,
                        run_id=input_data.run_id,
                    )
                )
            except Exception as exc:
                yield encoder.encode(
                    RunErrorEvent(
                        type=EventType.RUN_ERROR,
                        message=str(exc),
                    )
                )

        return StreamingResponse(
            event_stream(),
            media_type=encoder.get_content_type(),
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    @router.post("/approvals/decline")
    async def decline_t2_approval(body: dict[str, Any]) -> dict[str, Any]:
        """Cancel on a card: it is closed here too, so the same card cannot be approved afterwards."""
        return {"ok": True, "declined": approval_broker.decline(str((body or {}).get("token_id") or ""))}

    @router.post("/approvals/confirm")
    async def confirm_t2_approval(body: ApproveT2Request) -> dict[str, Any]:
        try:
            proposal = approval_broker.verify_and_consume(
                token_id=body.token_id,
                signature=body.signature,
                action_type=body.action_type,
                target=body.target,
                arguments=body.arguments,
                diff_acknowledged=body.diff_acknowledged,
            )
        except AutomationBiasGuardError as exc:
            # 428: token still valid; the UI should show the argument diff and resend with
            # diff_acknowledged=true (403 would read as "rejected" and drop the card).
            raise HTTPException(status_code=428, detail=str(exc)) from exc
        except ApprovalError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        arguments = dict(proposal.arguments)  # the server's signed copy, never the client's
        if proposal.action_type in ("send_email", "export_study_plan", "fill_form", "forget_data", "save_lesson", "save_skill", "agent_loop_step"):
            arguments["approval_token_id"] = proposal.token_id  # recorded with the action
        outcome = await execute_approved_t2(proposal.action_type, proposal.target, arguments)
        offer = outcome.pop("next_card", None)
        if offer:  # the task went on and stopped at another step that changes something
            nxt = approval_broker.propose(action_type=str(offer["action_type"]), target=str(offer["target"]),
                                          arguments=dict(offer["arguments"]), diff_summary=str(offer["diff_summary"]))
            outcome["next_card"] = {
                "tier": "T2", "token_id": nxt.token_id, "signature": nxt.signature, "action_type": nxt.action_type,
                "target": nxt.target, "arguments": nxt.arguments, "diff_summary": nxt.diff_summary, "expires_at": nxt.expires_at,
                "require_diff_ack": nxt.require_diff_ack, "title": str(offer["question"]),
                "preview": await preview_t2(nxt.action_type, nxt.target, nxt.arguments) if preview_t2 is not None else None,
            }
        return {"status": "approved", "action_type": proposal.action_type, "result": outcome}

    return router
