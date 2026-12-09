"""Deterministic multi-agent state machine with retries, tier enforcement, and dead-lettering."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

try:  # optional live-dashboard hook: a cheap no-op unless a dashboard process enabled the bus
    from secretary.dashboard.events import publish_node_event as _publish_node_event
except Exception:  # pragma: no cover - dashboard package is optional
    def _publish_node_event(**_fields) -> None:
        return None

from .state import (
    TERMINAL_STAGES,
    ActionTier,
    AgentStage,
    AgentState,
    TransitionRecord,
)


class TransientNodeError(RuntimeError):
    """Raise for retryable failures (e.g., local llama-server connection reset or GPU busy)."""


class SecurityInvariantError(RuntimeError):
    """Raise when a node violates a safety boundary (never retried; immediate dead-letter)."""


class GraphPausedError(RuntimeError):
    """Raised cleanly when the owner activates the /pause kill switch mid-run."""


NodeHandler = Callable[[AgentState], tuple[AgentState, AgentStage]]


class AuditPort(Protocol):
    def write_audit(self, actor: str, event: str, detail: str) -> None: ...


class DeadLetterPort(Protocol):
    def record_dead_letter(
        self, raw_item_id: int, stage: str, error_type: str, run_id: str
    ) -> None: ...


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay_s: float = 0.5
    backoff_factor: float = 2.0
    retryable_exceptions: tuple[type[BaseException], ...] = (
        TransientNodeError,
        ConnectionError,
        TimeoutError,
    )


@dataclass(frozen=True)
class NodeSpec:
    stage: AgentStage
    name: str
    handler: NodeHandler
    allowed_next: frozenset[AgentStage]
    max_tier: ActionTier = ActionTier.T0_READ_PARSE
    retry: RetryPolicy = field(default_factory=RetryPolicy)

    def __post_init__(self) -> None:
        if self.stage in TERMINAL_STAGES:
            raise ValueError(f"Cannot register handler for terminal stage {self.stage}")
        if self.max_tier == ActionTier.T3_FORBIDDEN:
            raise SecurityInvariantError(f"Node '{self.name}' attempted to register forbidden T3 capability")
        if not self.allowed_next:
            raise ValueError(f"Node '{self.name}' must declare at least one allowed_next stage")


class AgentGraph:
    """Deterministic finite-state runner over typed AgentState snapshots."""

    def __init__(
        self,
        nodes: list[NodeSpec],
        *,
        audit: AuditPort | None = None,
        dead_letter: DeadLetterPort | None = None,
        is_paused: Callable[[], bool] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._nodes: dict[AgentStage, NodeSpec] = {}
        for spec in nodes:
            if spec.stage in self._nodes:
                raise ValueError(f"Duplicate node registered for stage {spec.stage}")
            self._nodes[spec.stage] = spec

        for spec in self._nodes.values():
            for target in spec.allowed_next:
                if target not in TERMINAL_STAGES and target not in self._nodes:
                    raise ValueError(
                        f"Node '{spec.name}' points to unregistered stage '{target.value}'"
                    )

        self._audit = audit
        self._dead_letter = dead_letter
        self._is_paused = is_paused
        self._sleep = sleep_fn

    def _emit_audit(self, actor: str, event: str, payload: dict) -> None:
        if self._audit is not None:
            self._audit.write_audit(actor, event, json.dumps(payload, sort_keys=True))

    def _emit_chain(
        self,
        *,
        run_id: str,
        node_name: str,
        tier: str,
        latency_ms: int,
        status: str,
        error_type: str | None = None,
    ) -> None:
        writer = getattr(self._audit, "write_chain_entry", None)
        if callable(writer):
            writer(
                run_id=run_id,
                node_name=node_name,
                tier=tier,
                latency_ms=latency_ms,
                status=status,
                error_type=error_type,
            )

    @staticmethod
    def _emit_event(spec_stage: str, state: AgentState, status: str, *, tier: str | None = None,
                    latency_ms: int | None = None, error_type: str | None = None,
                    after: AgentState | None = None) -> None:
        """Privacy-safe live event: stage, status, tier, timing and integer counts only."""
        src = after or state
        _publish_node_event(
            node=spec_stage, status=status, tier=tier, latency_ms=latency_ms, run_id=state.run_id,
            error_type=error_type,
            counts={"candidates": len(src.candidates), "verified": len(src.verified_items),
                    "proposed": len(src.proposed_actions)},
        )

    def _verify_tier_postconditions(
        self, spec: NodeSpec, before: AgentState, after: AgentState
    ) -> None:
        if spec.max_tier == ActionTier.T0_READ_PARSE:
            if after.committed != before.committed:
                raise SecurityInvariantError("T0 node mutated committed state")
            if len(after.proposed_actions) != len(before.proposed_actions):
                raise SecurityInvariantError("T0 node proposed external T2 actions")
        elif spec.max_tier == ActionTier.T1_LOCAL_WRITE:
            if len(after.proposed_actions) != len(before.proposed_actions):
                raise SecurityInvariantError("T1 node proposed external T2 actions")

    def run(self, initial_state: AgentState) -> AgentState:
        state = initial_state.model_copy(deep=True)
        self._emit_audit("agent_graph", "run_start", state.audit_snapshot())

        while state.stage not in TERMINAL_STAGES:
            if self._is_paused is not None and self._is_paused():
                self._emit_audit("agent_graph", "run_paused", state.audit_snapshot())
                raise GraphPausedError("Agent graph halted by owner /pause kill switch")

            if state.step_count >= state.max_steps:
                state = self._fail_to_dead_letter(
                    state, node_name="graph_guard", error_type="MaxStepsExceeded", attempt=1, duration_ms=0
                )
                break

            spec = self._nodes.get(state.stage)
            if spec is None:
                state = self._fail_to_dead_letter(
                    state, node_name="graph_guard", error_type="UnregisteredStage", attempt=1, duration_ms=0
                )
                break

            state = self._execute_node(spec, state)

        self._emit_audit("agent_graph", "run_end", state.audit_snapshot())
        return state

    def _execute_node(self, spec: NodeSpec, state: AgentState) -> AgentState:
        current_stage = state.stage
        last_error_type = "UnknownError"
        attempts = max(1, spec.retry.max_attempts)

        for attempt in range(1, attempts + 1):
            snapshot = state.model_copy(deep=True)
            t0 = time.perf_counter()
            self._emit_event(current_stage.value, state, "running", tier=spec.max_tier.value)
            try:
                next_state, next_stage = spec.handler(snapshot)
                duration_ms = int((time.perf_counter() - t0) * 1000)

                if next_stage not in spec.allowed_next:
                    raise SecurityInvariantError(
                        f"Disallowed transition {current_stage.value} -> {next_stage.value}"
                    )
                self._verify_tier_postconditions(spec, state, next_state)

                step_num = state.step_count + 1
                self._emit_event(current_stage.value, state, "ok", tier=spec.max_tier.value,
                                 latency_ms=duration_ms, after=next_state)
                quarantined = sum(
                    1 for v in next_state.verified_items if v.status.value == "quarantined_suspicious"
                ) + (1 if next_state.auto_quarantined else 0)
                if quarantined:
                    _publish_node_event(node="quarantine", status="quarantined", run_id=state.run_id,
                                        tier=spec.max_tier.value, counts={"quarantined": quarantined})
                self._emit_chain(
                    run_id=state.run_id,
                    node_name=spec.name,
                    tier=spec.max_tier.value,
                    latency_ms=duration_ms,
                    status="ok",
                )
                rec = TransitionRecord(
                    step=step_num,
                    from_stage=current_stage,
                    to_stage=next_stage,
                    node_name=spec.name,
                    attempt=attempt,
                    duration_ms=duration_ms,
                    ok=True,
                )
                return next_state.model_copy(
                    update={
                        "stage": next_stage,
                        "step_count": step_num,
                        "transitions": [*state.transitions, rec],
                    }
                )

            except spec.retry.retryable_exceptions as exc:
                duration_ms = int((time.perf_counter() - t0) * 1000)
                last_error_type = type(exc).__name__
                self._emit_event(current_stage.value, state, "retry", tier=spec.max_tier.value,
                                 latency_ms=duration_ms, error_type=last_error_type)
                self._emit_chain(
                    run_id=state.run_id,
                    node_name=spec.name,
                    tier=spec.max_tier.value,
                    latency_ms=duration_ms,
                    status="retry",
                    error_type=last_error_type,
                )
                self._emit_audit(
                    spec.name,
                    "node_retry",
                    {
                        "run_id": state.run_id,
                        "raw_item_id": state.doc.raw_item_id,
                        "stage": current_stage.value,
                        "attempt": attempt,
                        "error_type": last_error_type,
                    },
                )
                if attempt < attempts:
                    delay = spec.retry.base_delay_s * (spec.retry.backoff_factor ** (attempt - 1))
                    self._sleep(delay)
                    continue
                return self._fail_to_dead_letter(
                    state,
                    node_name=spec.name,
                    error_type=last_error_type,
                    attempt=attempt,
                    duration_ms=duration_ms,
                )

            except Exception as exc:
                duration_ms = int((time.perf_counter() - t0) * 1000)
                last_error_type = type(exc).__name__
                return self._fail_to_dead_letter(
                    state,
                    node_name=spec.name,
                    error_type=last_error_type,
                    attempt=attempt,
                    duration_ms=duration_ms,
                )

        return self._fail_to_dead_letter(
            state, node_name=spec.name, error_type=last_error_type, attempt=attempts, duration_ms=0
        )

    def _fail_to_dead_letter(
        self,
        state: AgentState,
        *,
        node_name: str,
        error_type: str,
        attempt: int,
        duration_ms: int,
    ) -> AgentState:
        step_num = state.step_count + 1
        rec = TransitionRecord(
            step=step_num,
            from_stage=state.stage,
            to_stage=AgentStage.DEAD_LETTER,
            node_name=node_name,
            attempt=attempt,
            duration_ms=duration_ms,
            ok=False,
            error_type=error_type,
        )
        failed_state = state.model_copy(
            update={
                "stage": AgentStage.DEAD_LETTER,
                "step_count": step_num,
                "dead_letter_error_type": error_type,
                "dead_letter_stage": state.stage,
                "transitions": [*state.transitions, rec],
            }
        )
        if self._dead_letter is not None:
            self._dead_letter.record_dead_letter(
                raw_item_id=state.doc.raw_item_id,
                stage=state.stage.value,
                error_type=error_type,
                run_id=state.run_id,
            )
        self._emit_event(state.stage.value, state, "dead_letter", tier="T0",
                         latency_ms=duration_ms, error_type=error_type)
        self._emit_chain(
            run_id=state.run_id,
            node_name=node_name,
            tier="T0",
            latency_ms=duration_ms,
            status="dead_letter",
            error_type=error_type,
        )
        self._emit_audit(
            node_name,
            "dead_letter",
            {
                "run_id": state.run_id,
                "raw_item_id": state.doc.raw_item_id,
                "stage": state.stage.value,
                "error_type": error_type,
            },
        )
        return failed_state
