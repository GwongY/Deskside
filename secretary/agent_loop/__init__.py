"""General agent loop (docs/AGENT_LOOP_DESIGN.md).

A request that fast paths can't answer goes to one loop with 10 general tools wrapped by the
existing T0 / T1 / T2 / T2S / T3 safety gates. Every observation is cleaned, untrusted-wrapped,
and capped; vault values are filled by code only and never seen by the planner model.
"""
from __future__ import annotations

from secretary.agent_loop.runner import (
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
    TOOL_DESCRIPTIONS,
    TOOL_SCHEMAS,
    LedgerEntry,
    PlannerCall,
    TaskLedger,
    UnknownToolError,
    parse_planner_output,
    validate_planner_call,
)

__all__ = [
    "MAX_CARDS",
    "MAX_NO_PROGRESS",
    "MAX_REPAIR_TRIES",
    "MAX_SECONDS",
    "MAX_STEPS",
    "AgentRunResult",
    "AgentTaskState",
    "CancellationToken",
    "LedgerEntry",
    "PlannerCall",
    "TaskLedger",
    "TOOL_DESCRIPTIONS",
    "TOOL_SCHEMAS",
    "UnknownToolError",
    "parse_planner_output",
    "resume_agent_loop",
    "run_agent_loop",
    "validate_planner_call",
]
