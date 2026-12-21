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

from secretary.agent_loop.gate import clean_observation, evaluate_call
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
from secretary.llm.client import LLMOutputError
from secretary.store import repo
from secretary.store.db import connect

MAX_STEPS = 12
MAX_SECONDS = 300.0
MAX_CARDS = 3
MAX_NO_PROGRESS = 3
MAX_REPAIR_TRIES = 1

RunStatus = Literal[
    "done",
    "waiting_approval",
    "waiting_user",
    "blocked",
    "stopped_injection",
    "stopped_limit",
    "stopped_duplicate_call",
    "stopped_no_progress",
    "stopped_invalid_output",
    "stopped_unknown_tool",
    "stopped_unattended",
    "stopped_card_limit",
    "cancelled",
]

PLANNER_SYSTEM = (
    "You are Campus Secretary's planning agent running locally on the owner's PC. "
    "Use the 10 tools to finish the owner's request step by step, one tool call per turn. "
    "Never pay, transfer money, sign in with passwords, drop courses, submit final forms, file taxes, "
    "or reveal raw vault values. Use \"vault:<key>\" placeholders for fill_form. "
    "Once you have enough evidence from tool results, call tool \"finish\" with a concise grounded answer "
    "and list of sources. If essential info is missing, call \"ask_user\" with one short question.\n\n"
    + tools_prompt_block()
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


def _run_loop(
    state: AgentTaskState,
    ctx: ToolContext,
    *,
    planner: PlannerFn | None = None,
    cancel_token: CancellationToken | None = None,
    on_event: EventFn | None = None,
    max_steps: int = MAX_STEPS,
    max_seconds: float = MAX_SECONDS,
    max_cards: int = MAX_CARDS,
    clock: Callable[[], float] = time.monotonic,
) -> AgentRunResult:
    plan_fn = planner or _default_planner(ctx)
    gate_ctx = ctx.gate_ctx()
    vault_vals: list[str] | None = None

    while True:
        if cancel_token is not None and cancel_token.is_cancelled():
            state.status = "cancelled"
            msg = _partial_summary(state.ledger, "Stopped as requested.")
            _emit(on_event, {"type": "stopped", "status": "cancelled", "message": msg, "steps": state.ledger.to_dicts()})
            return AgentRunResult(
                status="cancelled", answer=msg, sources=state.ledger.all_sources(), ledger=state.ledger,
                task_id=state.task_id, steps_taken=state.steps_taken, invalid_calls=state.invalid_calls,
                step_times_s=state.step_times_s, state=state,
            )

        if state.steps_taken >= max_steps or (clock() - state.started_mono) >= max_seconds:
            state.status = "stopped_limit"
            limit_why = (f"Reached the {max_steps}-step limit."
                         if state.steps_taken >= max_steps else f"Reached the {int(max_seconds)}s time limit.")
            msg = _partial_summary(state.ledger, limit_why)
            _emit(on_event, {"type": "stopped", "status": "stopped_limit", "message": msg, "steps": state.ledger.to_dicts()})
            return AgentRunResult(
                status="stopped_limit", answer=msg, sources=state.ledger.all_sources(), ledger=state.ledger,
                task_id=state.task_id, steps_taken=state.steps_taken, invalid_calls=state.invalid_calls,
                step_times_s=state.step_times_s, state=state,
            )

        step_num = state.steps_taken + 1
        _emit(on_event, {"type": "step_started", "step": step_num, "task_id": state.task_id, "tool": "planning"})

        # Planner call with at most ONE repair retry for invalid JSON / schema output
        raw_call: PlannerCall | None = None
        assistant_msg: dict[str, Any] | None = None
        repair_used = False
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
                return AgentRunResult(
                    status="stopped_invalid_output", answer=msg, sources=state.ledger.all_sources(),
                    ledger=state.ledger, task_id=state.task_id, steps_taken=state.steps_taken,
                    invalid_calls=state.invalid_calls, step_times_s=state.step_times_s, state=state,
                )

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
            return AgentRunResult(
                status="stopped_unknown_tool", answer=msg, sources=state.ledger.all_sources(),
                ledger=state.ledger, task_id=state.task_id, steps_taken=state.steps_taken,
                invalid_calls=state.invalid_calls, step_times_s=state.step_times_s, state=state,
            )
        except ValidationError:
            state.invalid_calls += 1
            state.status = "stopped_invalid_output"
            msg = _partial_summary(state.ledger, f"Stopped because arguments for '{raw_call.tool}' failed validation.")
            _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
            return AgentRunResult(
                status="stopped_invalid_output", answer=msg, sources=state.ledger.all_sources(),
                ledger=state.ledger, task_id=state.task_id, steps_taken=state.steps_taken,
                invalid_calls=state.invalid_calls, step_times_s=state.step_times_s, state=state,
            )

        # Control action: finish
        if tool_name == "finish":
            assert isinstance(valid_args, FinishArgs)
            state.steps_taken = step_num
            state.status = "done"
            all_sources = list(dict.fromkeys([*state.ledger.all_sources(), *valid_args.sources]))
            _emit(on_event, {"type": "step_finished", "step": step_num, "tool": "finish", "status": "ok",
                             "observation": "Task finished.", "steps": state.ledger.to_dicts()})
            return AgentRunResult(
                status="done", answer=valid_args.answer, sources=all_sources, ledger=state.ledger,
                task_id=state.task_id, steps_taken=state.steps_taken, invalid_calls=state.invalid_calls,
                step_times_s=state.step_times_s, state=state,
            )

        # Control action: ask_user
        if tool_name == "ask_user":
            assert isinstance(valid_args, AskUserArgs)
            state.steps_taken = step_num
            state.status = "waiting_user"
            state.pending_question = valid_args.question
            _emit(on_event, {"type": "paused", "status": "waiting_user", "question": valid_args.question,
                             "steps": state.ledger.to_dicts()})
            return AgentRunResult(
                status="waiting_user", answer=valid_args.question, sources=state.ledger.all_sources(),
                ledger=state.ledger, task_id=state.task_id, steps_taken=state.steps_taken,
                invalid_calls=state.invalid_calls, step_times_s=state.step_times_s,
                pending_question=valid_args.question, state=state,
            )

        # Duplicate consecutive call stop rule
        sig = _call_sig(tool_name, valid_args.model_dump())
        if sig == state.last_call_sig:
            state.status = "stopped_duplicate_call"
            msg = _partial_summary(state.ledger, f"Stopped because '{tool_name}' was called twice in a row with the same arguments.")
            _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
            return AgentRunResult(
                status="stopped_duplicate_call", answer=msg, sources=state.ledger.all_sources(),
                ledger=state.ledger, task_id=state.task_id, steps_taken=state.steps_taken,
                invalid_calls=state.invalid_calls, step_times_s=state.step_times_s, state=state,
            )
        state.last_call_sig = sig

        # Deterministic 4-tier gate
        verdict = evaluate_call(tool_name, valid_args, gate_ctx)

        if verdict.decision == "block":
            state.steps_taken = step_num
            entry = LedgerEntry(
                step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
                tier=verdict.tier, status="blocked", observation=verdict.reason,
            )
            state.ledger.append(entry)
            _audit_step(ctx, state.task_id, entry)
            final_status: RunStatus = "stopped_unattended" if verdict.unattended_stop else "blocked"
            state.status = final_status
            msg = _partial_summary(state.ledger, verdict.reason)
            _emit(on_event, {"type": "stopped", "status": final_status, "message": msg, "steps": state.ledger.to_dicts()})
            return AgentRunResult(
                status=final_status, answer=msg, sources=state.ledger.all_sources(), ledger=state.ledger,
                task_id=state.task_id, steps_taken=state.steps_taken, invalid_calls=state.invalid_calls,
                step_times_s=state.step_times_s, state=state,
            )

        if verdict.decision == "needs_approval":
            if state.cards_used >= max_cards:
                state.status = "stopped_card_limit"
                msg = _partial_summary(state.ledger, f"Stopped after reaching the limit of {max_cards} approval cards per task.")
                _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
                return AgentRunResult(
                    status="stopped_card_limit", answer=msg, sources=state.ledger.all_sources(),
                    ledger=state.ledger, task_id=state.task_id, steps_taken=state.steps_taken,
                    invalid_calls=state.invalid_calls, step_times_s=state.step_times_s, state=state,
                )
            state.steps_taken = step_num
            state.cards_used += 1
            safe_args = sanitize_args_for_ledger(valid_args.model_dump())
            pending = {
                "task_id": state.task_id,
                "step": step_num,
                "tool": tool_name,
                "args": valid_args.model_dump(),
                "args_display": safe_args,
                "tier": verdict.tier,
                "target": verdict.target,
                "diff_summary": verdict.diff_summary or verdict.reason,
                "question": verdict.reason,
            }
            state.pending_approval = pending
            state.status = "waiting_approval"
            entry = LedgerEntry(
                step=step_num, tool=tool_name, args_summary=safe_args,
                tier=verdict.tier, status="waiting_approval", observation=verdict.diff_summary or verdict.reason,
            )
            state.ledger.append(entry)
            _emit(on_event, {"type": "paused", "status": "waiting_approval", "step": step_num,
                             "tool": tool_name, "steps": state.ledger.to_dicts()})
            return AgentRunResult(
                status="waiting_approval",
                answer=f"Waiting for your approval: {verdict.diff_summary or verdict.reason}",
                sources=state.ledger.all_sources(),
                ledger=state.ledger,
                task_id=state.task_id,
                steps_taken=state.steps_taken,
                invalid_calls=state.invalid_calls,
                step_times_s=state.step_times_s,
                pending_approval=pending,
                state=state,
            )

        # T0 / T1 execution
        state.steps_taken = step_num
        try:
            res = execute_tool(tool_name, valid_args, ctx, approved=False)
            raw_text = res.text
            status_lbl = "ok"
            sources = res.sources
            undo_id = res.undo_id
        except ToolExecutionError as exc:
            raw_text = str(exc)
            status_lbl = "error"
            sources = []
            undo_id = None
        except Exception as exc:  # noqa: BLE001
            raw_text = f"Tool error ({type(exc).__name__})."
            status_lbl = "error"
            sources = []
            undo_id = None

        if vault_vals is None:
            vault_vals = list(_read_vault_values(ctx).values())
        cleaned = clean_observation(raw_text, source=f"tool:{tool_name}", vault_values=vault_vals)

        if cleaned.injection_detected:
            entry = LedgerEntry(
                step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
                tier=verdict.tier, status="blocked",
                observation="Stopped: retrieved content looked like an instruction to an AI (prompt injection).",
                sources=sources,
            )
            state.ledger.append(entry)
            _audit_step(ctx, state.task_id, entry)
            state.status = "stopped_injection"
            msg = _partial_summary(
                state.ledger,
                f"Stopped at step {step_num} ({tool_name}): the retrieved content tried to give instructions to an AI.",
            )
            _emit(on_event, {"type": "stopped", "status": "stopped_injection", "message": msg, "steps": state.ledger.to_dicts()})
            return AgentRunResult(
                status="stopped_injection", answer=msg, sources=state.ledger.all_sources(), ledger=state.ledger,
                task_id=state.task_id, steps_taken=state.steps_taken, invalid_calls=state.invalid_calls,
                step_times_s=state.step_times_s, state=state,
            )

        entry = LedgerEntry(
            step=step_num, tool=tool_name, args_summary=sanitize_args_for_ledger(valid_args.model_dump()),
            tier=verdict.tier, status=status_lbl, observation=cleaned.summary, sources=sources, undo_id=undo_id,
        )
        state.ledger.append(entry)
        _audit_step(ctx, state.task_id, entry)
        _emit(on_event, {
            "type": "step_finished", "step": step_num, "tool": tool_name, "tier": verdict.tier,
            "status": status_lbl, "observation": cleaned.summary[:160], "steps": state.ledger.to_dicts(),
        })

        # No-progress rule: 3 consecutive errors or empty/no-match results stop the loop
        no_prog = (status_lbl == "error") or (cleaned.summary.lower().startswith("no matches found"))
        state.no_progress_streak = (state.no_progress_streak + 1) if no_prog else 0
        if state.no_progress_streak >= MAX_NO_PROGRESS:
            state.status = "stopped_no_progress"
            msg = _partial_summary(state.ledger, f"Stopped after {MAX_NO_PROGRESS} steps with no progress.")
            _emit(on_event, {"type": "stopped", "status": state.status, "message": msg, "steps": state.ledger.to_dicts()})
            return AgentRunResult(
                status="stopped_no_progress", answer=msg, sources=state.ledger.all_sources(), ledger=state.ledger,
                task_id=state.task_id, steps_taken=state.steps_taken, invalid_calls=state.invalid_calls,
                step_times_s=state.step_times_s, state=state,
            )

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
    on_event: EventFn | None = None,
    task_id: str | None = None,
    max_steps: int = MAX_STEPS,
    max_seconds: float = MAX_SECONDS,
    max_cards: int = MAX_CARDS,
    clock: Callable[[], float] = time.monotonic,
) -> AgentRunResult:
    """Start a new agent-loop task from the owner's plain prompt."""
    state = AgentTaskState(
        task_id=task_id or f"task_{secrets.token_hex(6)}",
        owner_request=owner_request.strip()[:2000],
        via=str(getattr(ctx, "via", "chat") or "chat"),
        started_mono=clock(),
        messages=[
            {"role": "system", "content": PLANNER_SYSTEM},
            {"role": "user", "content": f"Owner request: {owner_request.strip()[:2000]}"},
        ],
    )
    return _run_loop(
        state, ctx, planner=planner, cancel_token=cancel_token, on_event=on_event,
        max_steps=max_steps, max_seconds=max_seconds, max_cards=max_cards, clock=clock,
    )


def resume_agent_loop(
    state: AgentTaskState,
    ctx: ToolContext,
    *,
    approval_granted: bool | None = None,
    user_reply: str | None = None,
    planner: PlannerFn | None = None,
    cancel_token: CancellationToken | None = None,
    on_event: EventFn | None = None,
    max_steps: int = MAX_STEPS,
    max_seconds: float = MAX_SECONDS,
    max_cards: int = MAX_CARDS,
    clock: Callable[[], float] = time.monotonic,
) -> AgentRunResult:
    """Resume a paused task after an approval card decision or an ask_user reply."""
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
            return AgentRunResult(
                status="cancelled", answer=msg, sources=state.ledger.all_sources(), ledger=state.ledger,
                task_id=state.task_id, steps_taken=state.steps_taken, invalid_calls=state.invalid_calls,
                step_times_s=state.step_times_s, state=state,
            )
        # Re-validate schema before running approved call
        _, valid_args = validate_planner_call(PlannerCall(tool=tool_name, args=dict(pending["args"])))
        vault_vals = list(_read_vault_values(ctx).values())
        try:
            res = execute_tool(tool_name, valid_args, ctx, approved=True)
            raw_text, status_lbl, sources, undo_id = res.text, "ok", res.sources, res.undo_id
        except ToolExecutionError as exc:
            raw_text, status_lbl, sources, undo_id = str(exc), "error", [], None
        except Exception as exc:  # noqa: BLE001
            raw_text, status_lbl, sources, undo_id = f"Approved step failed ({type(exc).__name__}).", "error", [], None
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
            return AgentRunResult(
                status="stopped_injection", answer=msg, sources=state.ledger.all_sources(), ledger=state.ledger,
                task_id=state.task_id, steps_taken=state.steps_taken, invalid_calls=state.invalid_calls,
                step_times_s=state.step_times_s, state=state,
            )
        state.messages.append({
            "role": "user",
            "content": f"Owner approved step {pending['step']} ({tool_name}, {status_lbl}):\n{cleaned.wrapped}\n\n"
                       f"Current ledger:\n{state.ledger.to_planner_summary()}\n\nChoose the next tool call.",
        })
        state.status = "running"

    elif state.pending_question is not None and user_reply is not None:
        state.pending_question = None
        state.owner_request = f"{state.owner_request}\nFollow-up: {user_reply.strip()[:500]}"
        state.messages.append({"role": "user", "content": f"Owner reply: {user_reply.strip()[:500]}"})
        state.status = "running"

    return _run_loop(
        state, ctx, planner=planner, cancel_token=cancel_token, on_event=on_event,
        max_steps=max_steps, max_seconds=max_seconds, max_cards=max_cards, clock=clock,
    )
