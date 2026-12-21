"""General agent loop (docs/AGENT_LOOP_DESIGN.md).

A request that fast paths can't answer goes to one loop with 10 general tools wrapped by the
existing T0 / T1 / T2 / T2S / T3 safety gates. Every observation is cleaned, untrusted-wrapped,
and capped; vault values are filled by code only and never seen by the planner model.
"""
from __future__ import annotations

from secretary.agent_loop.assessor import CompletionAssessment, EvidenceCheck, assess_completion, check_plan_stale
from secretary.agent_loop.browser_steps import (
    BrowserStepController,
    ComputerUseSession,
    StaleSnapshotError,
    StepNeedsApprovalError,
    UncertainActionError,
)
from secretary.agent_loop.fast_commands import parse_simple_computer_command
from secretary.agent_loop.input_guard import PauseController, UserActivityMonitor
from secretary.agent_loop.runner import (
    COMPUTER_USE_MAX_STEPS,
    MAX_CARDS,
    MAX_NO_PROGRESS,
    MAX_REPAIR_TRIES,
    MAX_SECONDS,
    MAX_STEPS,
    AgentRunResult,
    AgentTaskState,
    CancellationToken,
    resume_agent_loop,
    run_agent_loop,
)
from secretary.agent_loop.schemas import (
    BASE_TOOL_SCHEMAS,
    COMPUTER_USE_TOOL_SCHEMAS,
    TOOL_DESCRIPTIONS,
    TOOL_SCHEMAS,
    EvidenceItem,
    LedgerEntry,
    PlannerCall,
    TaskLedger,
    UnknownToolError,
    parse_planner_output,
    validate_planner_call,
)

__all__ = [
    "BASE_TOOL_SCHEMAS",
    "BrowserStepController",
    "COMPUTER_USE_MAX_STEPS",
    "COMPUTER_USE_TOOL_SCHEMAS",
    "MAX_CARDS",
    "MAX_NO_PROGRESS",
    "MAX_REPAIR_TRIES",
    "MAX_SECONDS",
    "MAX_STEPS",
    "AgentRunResult",
    "AgentTaskState",
    "CancellationToken",
    "CompletionAssessment",
    "ComputerUseSession",
    "EvidenceCheck",
    "EvidenceItem",
    "LedgerEntry",
    "PauseController",
    "PlannerCall",
    "StaleSnapshotError",
    "StepNeedsApprovalError",
    "TaskLedger",
    "TOOL_DESCRIPTIONS",
    "TOOL_SCHEMAS",
    "UncertainActionError",
    "UnknownToolError",
    "UserActivityMonitor",
    "assess_completion",
    "check_plan_stale",
    "parse_planner_output",
    "parse_simple_computer_command",
    "resume_agent_loop",
    "run_agent_loop",
    "validate_planner_call",
]
