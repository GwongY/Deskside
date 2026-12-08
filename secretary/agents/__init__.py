"""Deterministic multi-agent state machine for Campus Secretary."""

from .graph import (
    AgentGraph,
    AuditPort,
    DeadLetterPort,
    GraphPausedError,
    NodeSpec,
    RetryPolicy,
    SecurityInvariantError,
    TransientNodeError,
)
from .nodes import (
    AgentDependencies,
    AllowlistPort,
    CommitPort,
    ExtractorPort,
    LmsLookupPort,
    PersonalizationPort,
    build_campus_agent_graph,
)
from .state import (
    TERMINAL_STAGES,
    ActionTier,
    AgentStage,
    AgentState,
    ExtractedCandidate,
    ProposedAction,
    RawDocument,
    SenderTrust,
    SourceKind,
    TransitionRecord,
    TriageResult,
    VerificationStatus,
    VerifiedItem,
)

__all__ = [
    "ActionTier",
    "AgentDependencies",
    "AgentGraph",
    "AgentStage",
    "AgentState",
    "AllowlistAdapter",
    "AllowlistPort",
    "AuditPort",
    "CommitPort",
    "DeadLetterPort",
    "ExtractedCandidate",
    "ExtractorPort",
    "GraphPausedError",
    "LmsLookupPort",
    "NodeSpec",
    "PersonalizationPort",
    "PipelineCommitPort",
    "PipelineExtractorPort",
    "PipelinePersonalizationPort",
    "ProposedAction",
    "RawDocument",
    "RetryPolicy",
    "SecurityInvariantError",
    "SenderTrust",
    "SourceKind",
    "SqliteAuditPort",
    "SqliteDeadLetterPort",
    "SqliteLmsLookupPort",
    "TERMINAL_STAGES",
    "TransientNodeError",
    "TransitionRecord",
    "TriageResult",
    "VerificationStatus",
    "VerifiedItem",
    "build_campus_agent_graph",
]

_PORT_EXPORTS = {
    "AllowlistAdapter",
    "PipelineCommitPort",
    "PipelineExtractorPort",
    "PipelinePersonalizationPort",
    "SqliteAuditPort",
    "SqliteDeadLetterPort",
    "SqliteLmsLookupPort",
}


def __getattr__(name: str):
    if name in _PORT_EXPORTS:
        from . import ports

        return getattr(ports, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
