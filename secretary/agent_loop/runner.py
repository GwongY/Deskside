"""General agent loop runner (docs/AGENT_LOOP_DESIGN.md).

Repeats up to 12 steps or 5 minutes (at most 3 approval cards):
  call = planner(request, tool list, ledger)
  if finish: answer from ledger with sources; stop
  if ask_user: pause for owner reply
  verdict = gate(call)
  T0/T1: run, clean observation, check injection, append to ledger
  T2/T2S: pause with approval payload; resume on owner approval
  T3: stop immediately
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import ValidationError

from secretary.agent_loop.assessor import assess_completion
from secretary.agent_loop.browser_steps import (
    ComputerUseSession,
    StaleSnapshotError,
    StepNeedsApprovalError,
    UncertainActionError,
)
from secretary.agent_loop.fast_commands import parse_simple_computer_command
from secretary.agent_loop.gate import clean_observation, evaluate_call
from secretary.agent_loop.input_guard import PauseController, UserActivityMonitor
from secretary.agent_loop.schemas import (
    AskUserArgs,
    FinishArgs,
    LedgerEntry,
    PlannerCall,
    TaskLedger,
    UnknownToolError,
    parse_planner_output,
    sanitize_args_for_ledger,
    tools_prompt_block,
    validate_planner_call,
)
from secretary.agent_loop.tools import ToolContext, ToolExecutionError, _read_vault_values, execute_tool
from secretary.collectors.desktop.policy import DesktopRefusedError
from secretary.llm.client import LLMOutputError
from secretary.store import repo
from secretary.store.db import connect

MAX_STEPS = 12
COMPUTER_USE_MAX_STEPS = 30
MAX_SECONDS = 300.0
MAX_CARDS = 3
MAX_NO_PROGRESS = 3
MAX_REPAIR_TRIES = 1
_MUTATING_TOOLS = frozenset({"click", "type", "choose", "press_key", "fill_form", "download", "browse", "point"})

RunStatus = Literal[
    "done",
    "not_checked",
    "waiting_approval",
    "waiting_user",
    "paused_user_input",
    "blocked",
    "stopped_injection",
    "stopped_limit",
    "stopped_duplicate_call",
    "stopped_no_progress",
    "stopped_invalid_output",
    "stopped_unknown_tool",
    "stopped_unattended",
    "stopped_card_limit",
    "stopped_uncertain",
    "cancelled",
]

PLANNER_SYSTEM = (
    "You are Campus Secretary's planning agent running locally on the owner's PC. "
    "Use the 10 tools to finish the owner's request step by step, one tool call per turn. "
    "Never pay, transfer money, sign in with passwords, drop courses, submit final forms, file taxes, "
    "or reveal raw vault values. Use \"vault:<key>\" placeholders for fill_form. "
    "Once you have enough evidence from tool results, call tool \"finish\" with a concise grounded answer "
    "and list of sources. If essential info is missing, call \"ask_user\" with one short question.\n\n"
    + tools_prompt_block(computer_use=False)
)

COMPUTER_USE_PLANNER_SYSTEM = (
    "You are Campus Secretary's computer-use planning agent running locally on the owner's PC. "
    "Look at the page or allowed desktop app, then act one small step at a time (open, look, click, type, choose, "
    "press_key, scroll, back, switch_tab, point) alongside search, download, read, fill_form, schedule, remember, "
    "vault, draft, and tell_user. Never pay, transfer money, sign in with passwords, drop courses, submit final forms, "
    "file taxes, or reveal raw vault values. Use \"vault:<key>\" placeholders for type or fill_form. "
    "Always pass snapshot_hash from the latest look; typing never presses Enter. "
    "If a step is uncertain or stale, call look again — never repeat an uncertain click. "
    "In finish, cite evidence items pointing to ok ledger steps proving each requirement.\n\n"
    + tools_prompt_block(computer_use=True)
)

PlannerFn = Callable[[list[dict[str, Any]], int], tuple[PlannerCall | str, dict[str, Any] | None]]
EventFn = Callable[[dict[str, Any]], None]


class CancellationToken:
    """Thread-safe stop flag used by the Ask Stop button and Discord stop command."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()


@dataclass
class AgentTaskState:
    task_id: str
    owner_request: str
    via: str = "chat"  # where the task started; a Discord task keeps Discord's limits after an approval
    ledger: TaskLedger = field(default_factory=TaskLedger)
    messages: list[dict[str, Any]] = field(default_factory=list)
    cards_used: int = 0
    no_progress_streak: int = 0
    invalid_calls: int = 0
    steps_taken: int = 0
    started_mono: float = field(default_factory=time.monotonic)
    last_call_sig: str | None = None
    pending_approval: dict[str, Any] | None = None
    pending_question: str | None = None
    status: str = "running"
    step_times_s: list[float] = field(default_factory=list)
    step_timings: list[dict[str, float]] = field(default_factory=list)
    session: ComputerUseSession = field(default_factory=ComputerUseSession)
    mode: str = "live"
    computer_use: bool = False
    require_evidence: bool = False


@dataclass(frozen=True)
class AgentRunResult:
    status: RunStatus
    answer: str
    sources: list[str]
    ledger: TaskLedger
    task_id: str
    steps_taken: int
    invalid_calls: int
    step_times_s: list[float]
    pending_approval: dict[str, Any] | None = None
    pending_question: str | None = None
    state: AgentTaskState | None = None
    evidence_verified: bool | None = None
    evidence_checks: list[dict[str, Any]] = field(default_factory=list)
    guide_steps: list[dict[str, Any]] = field(default_factory=list)
    dry_run_plan: list[dict[str, Any]] = field(default_factory=list)
    step_timings: list[dict[str, float]] = field(default_factory=list)


def _make_result(
    state: AgentTaskState,
    status: RunStatus,
    answer: str,
    sources: list[str] | None = None,
    *,
    pending_approval: dict[str, Any] | None = None,
    pending_question: str | None = None,
    evidence_verified: bool | None = None,
    evidence_checks: list[dict[str, Any]] | None = None,
) -> AgentRunResult:
    return AgentRunResult(
        status=status,
        answer=answer,
        sources=list(sources) if sources is not None else state.ledger.all_sources(),
        ledger=state.ledger,
        task_id=state.task_id,
        steps_taken=state.steps_taken,
        invalid_calls=state.invalid_calls,
        step_times_s=state.step_times_s,
        pending_approval=pending_approval,
        pending_question=pending_question,
        state=state,
        evidence_verified=evidence_verified,
        evidence_checks=list(evidence_checks or ()),
        guide_steps=list(state.session.guide_steps),
        dry_run_plan=list(state.session.dry_run_plan),
        step_timings=list(state.step_timings),
    )


def _default_planner(ctx: ToolContext) -> PlannerFn:
    llm = ctx.llm
    thinking = bool(getattr(ctx.settings, "llm_planner_thinking", True))
    model_override = (getattr(ctx.settings, "llm_planner_model", "") or "").strip() or None
    base_url_override = (getattr(ctx.settings, "llm_planner_base_url", "") or "").strip() or None

    def _call(messages: list[dict[str, Any]], step_num: int) -> tuple[PlannerCall, dict[str, Any]]:
        if hasattr(llm, "complete_planner_turn"):
            return llm.complete_planner_turn(
                messages=messages,
                schema=PlannerCall,
                step=f"agent_plan_{step_num}",
                private=True,
                max_tokens=1600,
                temperature=1.0 if thinking else 0.0,
                thinking=thinking,
                preserve_thinking=True,
                model_override=model_override,
                base_url_override=base_url_override,
            )
        # Fallback for test fakes implementing JsonLLM.complete_json only
        sys_msg = messages[0]["content"] if messages and messages[0]["role"] == "system" else PLANNER_SYSTEM
        usr_msg = "\n\n".join(str(m.get("content") or "") for m in messages[1:])
        parsed = llm.complete_json(system=sys_msg, user=usr_msg, schema=PlannerCall,
                                   step=f"agent_plan_{step_num}", private=True, max_tokens=1200)
        return parsed, {"role": "assistant", "content": parsed.model_dump_json()}

    return _call


def _call_sig(tool: str, args_dict: dict[str, Any]) -> str:
    return f"{tool}:{json.dumps(args_dict, sort_keys=True, ensure_ascii=False)}"


def _partial_summary(ledger: TaskLedger, reason: str) -> str:
    if not ledger.entries:
        return reason
    done = [f"step {e.step} {e.tool} ({e.status})" for e in ledger.entries]
    return f"{reason}\nCompleted so far: {', '.join(done)}."


def _audit_step(ctx: ToolContext, task_id: str, entry: LedgerEntry) -> None:
    try:
        conn = connect(ctx.db_path)
        try:
            repo.append_audit_chain(
                conn,
                run_id=task_id,
                node_name=f"agent_loop:{entry.tool}",
                tier=entry.tier,
                status=entry.status if entry.status in ("ok", "blocked", "error") else "ok",
                now=ctx.now_fn(),
            )
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - audit failure must not silently leak values or crash
        pass


def _emit(on_event: EventFn | None, payload: dict[str, Any]) -> None:
    if on_event is not None:
        try:
            on_event(payload)
        except Exception:  # noqa: BLE001
            pass


def _pause_for_approval(
    state: AgentTaskState,
    *,
    step_num: int,
    tool_name: str,
    raw_args: dict[str, Any],
    tier: str,
    target: str,
    diff_summary: str,
    question: str,
    max_cards: int,
    unattended: bool,
    on_event: EventFn | None,
    timing_ms: dict[str, float],
) -> AgentRunResult:
    if unattended:
        state.steps_taken = step_num
        msg = "This step needs your approval, and unattended runs cannot create approval cards. Stopping here."
        state.ledger.append(LedgerEntry(
            step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(raw_args),
            tier=tier, status="blocked", observation=msg, timing_ms=timing_ms,
        ))
        state.status = "stopped_unattended"
        _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
        return _make_result(state, "stopped_unattended", _partial_summary(state.ledger, msg))
    if state.cards_used >= max_cards:
        state.status = "stopped_card_limit"
        msg = _partial_summary(state.ledger, f"Stopped after reaching the limit of {max_cards} approval cards per task.")
        _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
        return _make_result(state, "stopped_card_limit", msg)
    state.steps_taken = step_num
    state.cards_used += 1
    safe_args = sanitize_args_for_ledger(raw_args)
    pending = {
        "task_id": state.task_id,
        "step": step_num,
        "tool": tool_name,
        "args": raw_args,
        "args_display": safe_args,
        "tier": tier,
        "target": target,
        "diff_summary": diff_summary,
        "question": question,
    }
    state.pending_approval = pending
    state.status = "waiting_approval"
    state.ledger.append(LedgerEntry(
        step=step_num, tool=tool_name, args_summary=safe_args,
        tier=tier, status="waiting_approval", observation=diff_summary, timing_ms=timing_ms,
    ))
    _emit(on_event, {"type": "paused", "status": "waiting_approval", "step": step_num,
                     "tool": tool_name, "steps": state.ledger.to_dicts()})
    return _make_result(state, "waiting_approval", f"Waiting for your approval: {diff_summary}", pending_approval=pending)


def _sync_ctx_session(state: AgentTaskState, ctx: ToolContext) -> None:
    if ctx.session is not None and ctx.session is not state.session:
        # Caller explicitly provided a session; adopt it on state.
        state.session = ctx.session
    else:
        ctx.session = state.session
    state.session.mode = state.mode  # type: ignore[assignment]
    ctx.mode = state.mode
    ctx.computer_use = state.computer_use


def _run_loop(
    state: AgentTaskState,
    ctx: ToolContext,
    *,
    planner: PlannerFn | None = None,
    cancel_token: CancellationToken | None = None,
    pause_controller: PauseController | None = None,
    activity_monitor: UserActivityMonitor | None = None,
    on_event: EventFn | None = None,
    max_steps: int = MAX_STEPS,
    max_seconds: float = MAX_SECONDS,
    max_cards: int = MAX_CARDS,
    clock: Callable[[], float] = time.monotonic,
) -> AgentRunResult:
    _sync_ctx_session(state, ctx)
    plan_fn = planner or _default_planner(ctx)
    vault_vals: list[str] | None = None

    while True:
        # Freefall user-input pause and double-Esc cancellation checks
        if activity_monitor is not None:
            poll = activity_monitor.poll()
            if poll == "cancelled_esc":
                state.status = "cancelled"
                msg = _partial_summary(state.ledger, "Stopped (Esc pressed twice).")
                _emit(on_event, {"type": "stopped", "status": "cancelled", "message": msg, "steps": state.ledger.to_dicts()})
                return _make_result(state, "cancelled", msg)
            if poll == "paused_user_input":
                state.status = "paused_user_input"
                msg = _partial_summary(state.ledger, "Paused because you moved the mouse or pressed a key.")
                _emit(on_event, {"type": "paused", "status": "paused_user_input", "message": msg, "steps": state.ledger.to_dicts()})
                return _make_result(state, "paused_user_input", msg)

        if cancel_token is not None and cancel_token.is_cancelled():
            state.status = "cancelled"
            msg = _partial_summary(state.ledger, "Stopped as requested.")
            _emit(on_event, {"type": "stopped", "status": "cancelled", "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, "cancelled", msg)

        if pause_controller is not None and pause_controller.is_paused():
            state.status = "paused_user_input"
            msg = _partial_summary(state.ledger, f"Paused ({pause_controller.reason or 'owner_paused'}).")
            _emit(on_event, {"type": "paused", "status": "paused_user_input", "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, "paused_user_input", msg)

        if state.steps_taken >= max_steps or (clock() - state.started_mono) >= max_seconds:
            state.status = "stopped_limit"
            limit_why = (f"Reached the {max_steps}-step limit."
                         if state.steps_taken >= max_steps else f"Reached the {int(max_seconds)}s time limit.")
            msg = _partial_summary(state.ledger, limit_why)
            _emit(on_event, {"type": "stopped", "status": "stopped_limit", "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, "stopped_limit", msg)

        step_num = state.steps_taken + 1
        step_t0 = clock()
        timing_ms: dict[str, float] = {}
        _emit(on_event, {"type": "step_started", "step": step_num, "task_id": state.task_id, "tool": "planning"})

        # Freefall simple no-model command on step 1 (still passes the exact same gate & audit log)
        simple_call = (
            parse_simple_computer_command(state.owner_request)
            if (planner is None and state.computer_use and state.steps_taken == 0)
            else None
        )

        # Planner call with at most ONE repair retry for invalid JSON / schema output
        raw_call: PlannerCall | None = None
        assistant_msg: dict[str, Any] | None = None
        repair_used = False
        if simple_call is not None:
            raw_call = simple_call
            timing_ms["plan_ms"] = 0.0
            state.step_times_s.append(0.0)
        else:
            plan_t0 = clock()
            while True:
                t0 = clock()
                try:
                    out, assistant_msg = plan_fn(state.messages, step_num)
                    state.step_times_s.append(round(clock() - t0, 3))
                    if isinstance(out, PlannerCall):
                        raw_call = out
                    elif isinstance(out, str):
                        raw_call = parse_planner_output(out)
                    else:
                        raise ValueError("planner returned unsupported object")
                    break
                except (ValueError, ValidationError, LLMOutputError) as exc:
                    state.step_times_s.append(round(clock() - t0, 3))
                    state.invalid_calls += 1
                    if not repair_used and MAX_REPAIR_TRIES >= 1:
                        repair_used = True
                        state.messages.append({
                            "role": "user",
                            "content": (
                                f"Your last reply was not valid PlannerCall JSON ({type(exc).__name__}). "
                                "Reply ONCE with a single valid JSON object: {\"tool\": ..., \"args\": {...}, \"reason\": ...}."
                            ),
                        })
                        continue
                    state.status = "stopped_invalid_output"
                    msg = _partial_summary(state.ledger, "Stopped because the planner returned invalid tool JSON twice.")
                    _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
                    return _make_result(state, "stopped_invalid_output", msg)
            timing_ms["plan_ms"] = round((clock() - plan_t0) * 1000.0, 2)

        if assistant_msg is not None:
            state.messages.append(assistant_msg)

        # Validate tool name + strict arg schema
        try:
            tool_name, valid_args = validate_planner_call(raw_call)
        except UnknownToolError:
            state.invalid_calls += 1
            state.status = "stopped_unknown_tool"
            msg = _partial_summary(state.ledger, f"Stopped because the planner asked for unknown tool '{raw_call.tool}'.")
            _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, "stopped_unknown_tool", msg)
        except ValidationError:
            state.invalid_calls += 1
            state.status = "stopped_invalid_output"
            msg = _partial_summary(state.ledger, f"Stopped because arguments for '{raw_call.tool}' failed validation.")
            _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, "stopped_invalid_output", msg)

        # Control action: finish (NOCA Control #5: evidence-gated completion)
        if tool_name == "finish":
            assert isinstance(valid_args, FinishArgs)
            state.steps_taken = step_num
            assess_t0 = clock()
            assessment = assess_completion(
                state.owner_request,
                valid_args,
                state.ledger,
                require_evidence=state.require_evidence,
                assessor_fn=ctx.assessor_fn,
                llm=ctx.llm if (ctx.assessor_fn is None and state.require_evidence) else None,
                fast_model=str(getattr(ctx.settings, "llm_fast_model", "") or ""),
            )
            timing_ms["assess_ms"] = round((clock() - assess_t0) * 1000.0, 2)
            timing_ms["total_ms"] = round((clock() - step_t0) * 1000.0, 2)
            state.step_timings.append(dict(timing_ms))
            all_sources = list(dict.fromkeys([*state.ledger.all_sources(), *valid_args.sources]))
            checks_dicts = [c.to_dict() for c in assessment.checks]
            if not assessment.all_verified:
                state.status = "not_checked"
                note = assessment.summary
                ans = valid_args.answer if note.lower() in valid_args.answer.lower() else f"{valid_args.answer}\n{note}"
                _emit(on_event, {
                    "type": "stopped", "status": "not_checked", "step": step_num,
                    "message": ans, "steps": state.ledger.to_dicts(),
                })
                return _make_result(
                    state, "not_checked", ans, all_sources,
                    evidence_verified=False, evidence_checks=checks_dicts,
                )
            state.status = "done"
            _emit(on_event, {"type": "step_finished", "step": step_num, "tool": "finish", "status": "ok",
                             "observation": "Task finished.", "steps": state.ledger.to_dicts()})
            return _make_result(
                state, "done", valid_args.answer, all_sources,
                evidence_verified=True, evidence_checks=checks_dicts,
            )

        # Control action: ask_user
        if tool_name == "ask_user":
            assert isinstance(valid_args, AskUserArgs)
            state.steps_taken = step_num
            state.status = "waiting_user"
            state.pending_question = valid_args.question
            _emit(on_event, {"type": "paused", "status": "waiting_user", "question": valid_args.question,
                             "steps": state.ledger.to_dicts()})
            return _make_result(state, "waiting_user", valid_args.question, pending_question=valid_args.question)

        sig = _call_sig(tool_name, valid_args.model_dump())

        # NOCA Control #3: Reconciliation instead of replay after an uncertain step
        if sig in state.session.uncertain_actions and tool_name != "look":
            state.status = "stopped_uncertain"
            msg = _partial_summary(
                state.ledger,
                f"Stopped to avoid repeating uncertain step '{tool_name}'. Check the page or app yourself.",
            )
            _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, "stopped_uncertain", msg)

        if state.session.needs_reconcile and tool_name in _MUTATING_TOOLS and not (
            tool_name == "point" and getattr(valid_args, "action", "") == "locate"
        ):
            state.steps_taken = step_num
            msg = "The previous step had an unclear result. Call look first to check what happened before acting again."
            entry = LedgerEntry(
                step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
                tier="T0", status="stale", observation=msg, timing_ms=timing_ms,
            )
            state.ledger.append(entry)
            state.last_call_sig = None
            state.messages.append({"role": "user", "content": f"Step {step_num} refused: {msg}"})
            continue

        # Duplicate consecutive call stop rule
        if sig == state.last_call_sig:
            state.status = "stopped_duplicate_call"
            msg = _partial_summary(state.ledger, f"Stopped because '{tool_name}' was called twice in a row with the same arguments.")
            _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, "stopped_duplicate_call", msg)
        state.last_call_sig = sig

        # Deterministic 4-tier gate
        gate_t0 = clock()
        verdict = evaluate_call(tool_name, valid_args, ctx.gate_ctx())
        timing_ms["gate_ms"] = round((clock() - gate_t0) * 1000.0, 2)

        # Recoverable stale snapshot: tell planner to look again (do NOT kill the task)
        if verdict.stale_snapshot:
            state.steps_taken = step_num
            timing_ms["total_ms"] = round((clock() - step_t0) * 1000.0, 2)
            state.step_timings.append(dict(timing_ms))
            entry = LedgerEntry(
                step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
                tier=verdict.tier, status="stale", observation=verdict.reason, timing_ms=timing_ms,
            )
            state.ledger.append(entry)
            state.last_call_sig = None
            state.messages.append({
                "role": "user",
                "content": f"Step {step_num} stale ({tool_name}): {verdict.reason}\n"
                           f"Current ledger:\n{state.ledger.to_planner_summary()}\n\nCall look again.",
            })
            continue

        if verdict.decision == "block":
            state.steps_taken = step_num
            timing_ms["total_ms"] = round((clock() - step_t0) * 1000.0, 2)
            state.step_timings.append(dict(timing_ms))
            if verdict.guide_hint:
                state.session.guide_steps.append({
                    "tool": tool_name, "instruction": verdict.guide_hint, "tier": verdict.tier,
                })
            entry = LedgerEntry(
                step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
                tier=verdict.tier, status="blocked", observation=verdict.reason, timing_ms=timing_ms,
            )
            state.ledger.append(entry)
            _audit_step(ctx, state.task_id, entry)
            final_status: RunStatus = "stopped_unattended" if verdict.unattended_stop else "blocked"
            state.status = final_status
            msg = _partial_summary(state.ledger, verdict.reason)
            _emit(on_event, {"type": "stopped", "status": final_status, "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, final_status, msg)

        if verdict.decision == "needs_approval" and state.mode == "live":
            timing_ms["total_ms"] = round((clock() - step_t0) * 1000.0, 2)
            state.step_timings.append(dict(timing_ms))
            return _pause_for_approval(
                state,
                step_num=step_num,
                tool_name=tool_name,
                raw_args=valid_args.model_dump(),
                tier=verdict.tier,
                target=verdict.target,
                diff_summary=verdict.diff_summary or verdict.reason,
                question=verdict.reason,
                max_cards=max_cards,
                unattended=ctx.unattended,
                on_event=on_event,
                timing_ms=timing_ms,
            )

        # T0 / T1 execution (or dry_run / guide preview without side effects)
        state.steps_taken = step_num
        exec_t0 = clock()
        status_lbl = "ok"
        sources: list[str] = []
        undo_id: int | None = None
        try:
            res = execute_tool(tool_name, valid_args, ctx, approved=False)
            raw_text = res.text
            sources = res.sources
            undo_id = res.undo_id
            if res.data.get("dry_run"):
                status_lbl = "dry_run"
            elif res.data.get("guide"):
                status_lbl = "guide"
        except StaleSnapshotError as exc:
            timing_ms["exec_ms"] = round((clock() - exec_t0) * 1000.0, 2)
            timing_ms["total_ms"] = round((clock() - step_t0) * 1000.0, 2)
            state.step_timings.append(dict(timing_ms))
            state.ledger.append(LedgerEntry(
                step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
                tier=verdict.tier, status="stale", observation=str(exc), timing_ms=timing_ms,
            ))
            state.last_call_sig = None
            state.messages.append({
                "role": "user",
                "content": f"Step {step_num} stale ({tool_name}): {exc}\nCall look again.",
            })
            continue
        except UncertainActionError as exc:
            timing_ms["exec_ms"] = round((clock() - exec_t0) * 1000.0, 2)
            timing_ms["total_ms"] = round((clock() - step_t0) * 1000.0, 2)
            state.step_timings.append(dict(timing_ms))
            state.session.uncertain_actions.add(sig)
            state.session.needs_reconcile = True
            state.session.reconcile_reason = str(exc)
            state.last_call_sig = None
            entry = LedgerEntry(
                step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
                tier=verdict.tier, status="uncertain", observation=str(exc), timing_ms=timing_ms,
            )
            state.ledger.append(entry)
            _audit_step(ctx, state.task_id, entry)
            state.messages.append({
                "role": "user",
                "content": f"Step {step_num} UNCERTAIN ({tool_name}): {exc}\n"
                           "Do NOT repeat that button or action. Call look first to check what happened.",
            })
            continue
        except StepNeedsApprovalError as exc:
            timing_ms["exec_ms"] = round((clock() - exec_t0) * 1000.0, 2)
            timing_ms["total_ms"] = round((clock() - step_t0) * 1000.0, 2)
            state.step_timings.append(dict(timing_ms))
            pinfo = exc.pending_approval
            return _pause_for_approval(
                state,
                step_num=step_num,
                tool_name=str(pinfo.get("tool") or tool_name),
                raw_args=dict(pinfo.get("args") or valid_args.model_dump()),
                tier=exc.tier,
                target=verdict.target,
                diff_summary=str(pinfo.get("diff_summary") or str(exc)),
                question=str(pinfo.get("question") or str(exc)),
                max_cards=max_cards,
                unattended=ctx.unattended,
                on_event=on_event,
                timing_ms=timing_ms,
            )
        except (DesktopRefusedError, PermissionError) as exc:
            timing_ms["exec_ms"] = round((clock() - exec_t0) * 1000.0, 2)
            timing_ms["total_ms"] = round((clock() - step_t0) * 1000.0, 2)
            state.step_timings.append(dict(timing_ms))
            reason = str(exc) or "Action blocked by safety policy."
            if "This step is yours:" in reason:
                state.session.guide_steps.append({"tool": tool_name, "instruction": reason, "tier": "T3"})
            entry = LedgerEntry(
                step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
                tier="T3", status="blocked", observation=reason, timing_ms=timing_ms,
            )
            state.ledger.append(entry)
            _audit_step(ctx, state.task_id, entry)
            state.status = "blocked"
            msg = _partial_summary(state.ledger, reason)
            _emit(on_event, {"type": "stopped", "status": "blocked", "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, "blocked", msg)
        except ToolExecutionError as exc:
            raw_text = str(exc)
            status_lbl = "error"
        except Exception as exc:  # noqa: BLE001
            raw_text = f"Tool error ({type(exc).__name__})."
            status_lbl = "error"
        timing_ms["exec_ms"] = round((clock() - exec_t0) * 1000.0, 2)

        clean_t0 = clock()
        if vault_vals is None:
            vault_vals = list(_read_vault_values(ctx).values())
        cleaned = clean_observation(raw_text, source=f"tool:{tool_name}", vault_values=vault_vals)
        timing_ms["clean_ms"] = round((clock() - clean_t0) * 1000.0, 2)
        timing_ms["total_ms"] = round((clock() - step_t0) * 1000.0, 2)
        state.step_timings.append(dict(timing_ms))

        if cleaned.injection_detected:
            entry = LedgerEntry(
                step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
                tier=verdict.tier, status="blocked",
                observation="Stopped: retrieved content looked like an instruction to an AI (prompt injection).",
                sources=sources, timing_ms=timing_ms,
            )
            state.ledger.append(entry)
            _audit_step(ctx, state.task_id, entry)
            state.status = "stopped_injection"
            msg = _partial_summary(
                state.ledger,
                f"Stopped at step {step_num} ({tool_name}): the retrieved content tried to give instructions to an AI.",
            )
            _emit(on_event, {"type": "stopped", "status": "stopped_injection", "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, "stopped_injection", msg)

        entry = LedgerEntry(
            step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
            tier=verdict.tier, status=status_lbl, observation=cleaned.summary,
            sources=sources, undo_id=undo_id, timing_ms=timing_ms,
        )
        state.ledger.append(entry)
        _audit_step(ctx, state.task_id, entry)
        _emit(on_event, {
            "type": "step_finished", "step": step_num, "tool": tool_name, "tier": verdict.tier,
            "status": status_lbl, "observation": cleaned.summary[:160], "steps": state.ledger.to_dicts(),
        })

        # Simple no-model command runs once and returns immediately
        if simple_call is not None:
            state.status = "done"
            return _make_result(state, "done", cleaned.summary, sources, evidence_verified=True)

        # No-progress rule: 3 consecutive errors or empty/no-match results stop the loop
        no_prog = (status_lbl == "error") or (cleaned.summary.lower().startswith("no matches found"))
        state.no_progress_streak = (state.no_progress_streak + 1) if no_prog else 0
        if state.no_progress_streak >= MAX_NO_PROGRESS:
            state.status = "stopped_no_progress"
            msg = _partial_summary(state.ledger, f"Stopped after {MAX_NO_PROGRESS} steps with no progress.")
            _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
            return _make_result(state, "stopped_no_progress", msg)

        # Feed only cleaned, wrapped summary back to the planner (never raw page/mail text)
        state.messages.append({
            "role": "user",
            "content": f"Step {step_num} result ({tool_name}, {status_lbl}):\n{cleaned.wrapped}\n\n"
                       f"Current ledger:\n{state.ledger.to_planner_summary()}\n\nChoose the next tool call.",
        })


def run_agent_loop(
    owner_request: str,
    ctx: ToolContext,
    *,
    planner: PlannerFn | None = None,
    cancel_token: CancellationToken | None = None,
    pause_controller: PauseController | None = None,
    activity_monitor: UserActivityMonitor | None = None,
    on_event: EventFn | None = None,
    task_id: str | None = None,
    max_steps: int | None = None,
    max_seconds: float = MAX_SECONDS,
    max_cards: int = MAX_CARDS,
    computer_use: bool = False,
    mode: str = "live",
    require_evidence: bool | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> AgentRunResult:
    """Start a new agent-loop task from the owner's plain prompt."""
    cu = bool(computer_use or ctx.computer_use)
    active_mode = mode if mode in ("live", "dry_run", "guide") else "live"
    eff_max_steps = max_steps if max_steps is not None else (COMPUTER_USE_MAX_STEPS if cu else MAX_STEPS)
    eff_req_ev = cu if require_evidence is None else bool(require_evidence)
    sess = ctx.session if ctx.session is not None else ComputerUseSession(mode=active_mode)  # type: ignore[arg-type]
    sess.mode = active_mode  # type: ignore[assignment]
    ctx.session = sess
    ctx.computer_use = cu
    ctx.mode = active_mode
    sys_prompt = COMPUTER_USE_PLANNER_SYSTEM if cu else PLANNER_SYSTEM
    state = AgentTaskState(
        task_id=task_id or f"task_{secrets.token_hex(6)}",
        owner_request=owner_request.strip()[:2000],
        via=str(getattr(ctx, "via", "chat") or "chat"),
        started_mono=clock(),
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": f"Owner request: {owner_request.strip()[:2000]}"},
        ],
        session=sess,
        mode=active_mode,
        computer_use=cu,
        require_evidence=eff_req_ev,
    )
    return _run_loop(
        state, ctx, planner=planner, cancel_token=cancel_token, pause_controller=pause_controller,
        activity_monitor=activity_monitor, on_event=on_event,
        max_steps=eff_max_steps, max_seconds=max_seconds, max_cards=max_cards, clock=clock,
    )


def resume_agent_loop(
    state: AgentTaskState,
    ctx: ToolContext,
    *,
    approval_granted: bool | None = None,
    user_reply: str | None = None,
    resume_from_pause: bool = False,
    planner: PlannerFn | None = None,
    cancel_token: CancellationToken | None = None,
    pause_controller: PauseController | None = None,
    activity_monitor: UserActivityMonitor | None = None,
    on_event: EventFn | None = None,
    max_steps: int | None = None,
    max_seconds: float = MAX_SECONDS,
    max_cards: int = MAX_CARDS,
    clock: Callable[[], float] = time.monotonic,
) -> AgentRunResult:
    """Resume a paused task after an approval card decision, an ask_user reply, or a user-input pause."""
    _sync_ctx_session(state, ctx)
    eff_max_steps = max_steps if max_steps is not None else (COMPUTER_USE_MAX_STEPS if state.computer_use else MAX_STEPS)

    if resume_from_pause:
        if pause_controller is not None:
            pause_controller.resume()
        state.status = "running"

    if state.pending_approval is not None and approval_granted is not None:
        pending = state.pending_approval
        state.pending_approval = None
        tool_name = str(pending["tool"])
        if not approval_granted:
            state.ledger.append(LedgerEntry(
                step=int(pending["step"]), tool=tool_name, args_summary=pending.get("args_display") or {},
                tier=str(pending.get("tier") or "T2"), status="skipped", observation="Owner declined approval.",
            ))
            state.status = "cancelled"
            msg = _partial_summary(state.ledger, "Cancelled — nothing was done for that step.")
            return _make_result(state, "cancelled", msg)
        # Re-validate schema before running approved call
        _, valid_args = validate_planner_call(PlannerCall(tool=tool_name, args=dict(pending["args"])))
        sig = _call_sig(tool_name, valid_args.model_dump())
        vault_vals = list(_read_vault_values(ctx).values())
        sources: list[str] = []
        undo_id: int | None = None
        try:
            res = execute_tool(tool_name, valid_args, ctx, approved=True)
            raw_text, status_lbl, sources, undo_id = res.text, "ok", res.sources, res.undo_id
        except UncertainActionError as exc:
            raw_text, status_lbl = str(exc), "uncertain"
            state.session.uncertain_actions.add(sig)
            state.session.needs_reconcile = True
            state.session.reconcile_reason = str(exc)
        except StaleSnapshotError as exc:
            raw_text, status_lbl = str(exc), "stale"
        except StepNeedsApprovalError as exc:
            return _pause_for_approval(
                state,
                step_num=int(pending["step"]),
                tool_name=str(exc.pending_approval.get("tool") or tool_name),
                raw_args=dict(exc.pending_approval.get("args") or pending["args"]),
                tier=exc.tier,
                target=str(pending.get("target") or ""),
                diff_summary=str(exc.pending_approval.get("diff_summary") or str(exc)),
                question=str(exc.pending_approval.get("question") or str(exc)),
                max_cards=max_cards,
                unattended=ctx.unattended,
                on_event=on_event,
                timing_ms={},
            )
        except (DesktopRefusedError, PermissionError) as exc:
            raw_text, status_lbl = str(exc), "blocked"
        except ToolExecutionError as exc:
            raw_text, status_lbl = str(exc), "error"
        except Exception as exc:  # noqa: BLE001
            raw_text, status_lbl = f"Approved step failed ({type(exc).__name__}).", "error"

        cleaned = clean_observation(raw_text, source=f"tool:{tool_name}:approved", vault_values=vault_vals)
        # Update the waiting ledger entry in place
        if state.ledger.entries and state.ledger.entries[-1].step == int(pending["step"]):
            state.ledger.entries[-1] = LedgerEntry(
                step=int(pending["step"]), tool=tool_name, args_summary=pending.get("args_display") or {},
                tier=str(pending.get("tier") or "T2"), status=status_lbl, observation=cleaned.summary,
                sources=sources, undo_id=undo_id,
            )
            _audit_step(ctx, state.task_id, state.ledger.entries[-1])
        if cleaned.injection_detected:
            state.status = "stopped_injection"
            msg = _partial_summary(state.ledger, "Stopped: retrieved content after approval looked like an AI instruction.")
            return _make_result(state, "stopped_injection", msg)
        extra_hint = " Call look first to check what happened; do NOT repeat it." if status_lbl == "uncertain" else ""
        state.messages.append({
            "role": "user",
            "content": f"Owner approved step {pending['step']} ({tool_name}, {status_lbl}):\n{cleaned.wrapped}{extra_hint}\n\n"
                       f"Current ledger:\n{state.ledger.to_planner_summary()}\n\nChoose the next tool call.",
        })
        state.status = "running"

    elif state.pending_question is not None and user_reply is not None:
        state.pending_question = None
        state.owner_request = f"{state.owner_request}\nFollow-up: {user_reply.strip()[:500]}"
        state.messages.append({"role": "user", "content": f"Owner reply: {user_reply.strip()[:500]}"})
        state.status = "running"

    return _run_loop(
        state, ctx, planner=planner, cancel_token=cancel_token, pause_controller=pause_controller,
        activity_monitor=activity_monitor, on_event=on_event,
        max_steps=eff_max_steps, max_seconds=max_seconds, max_cards=max_cards, clock=clock,
    )
