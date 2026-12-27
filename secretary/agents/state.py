"""Pydantic v2 state schemas and safety invariants for Campus Secretary agents."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ActionTier(str, Enum):
    T0_READ_PARSE = "T0"
    T1_LOCAL_WRITE = "T1"
    T2_APPROVAL_REQUIRED = "T2"
    T3_FORBIDDEN = "T3"


class AgentStage(str, Enum):
    INGEST = "ingest"
    TRIAGE = "triage"
    EXTRACT = "extract"
    VERIFY = "verify"
    SCOUT_PROPOSE = "scout_propose"
    COMMIT = "commit"
    SKIPPED = "skipped"
    DEAD_LETTER = "dead_letter"
    DONE = "done"


TERMINAL_STAGES: frozenset[AgentStage] = frozenset(
    {AgentStage.SKIPPED, AgentStage.DEAD_LETTER, AgentStage.DONE}
)


class SourceKind(str, Enum):
    OUTLOOK = "outlook"
    CANVAS = "canvas"
    BLACKBOARD = "blackboard"
    ICS = "ics"
    WEB = "web"
    PDF = "pdf"


class SenderTrust(str, Enum):
    INSTITUTIONAL_VERIFIED = "institutional_verified"
    INTERNAL_UNVERIFIED = "internal_unverified"
    EXTERNAL_TRUSTED = "external_trusted"
    EXTERNAL_UNTRUSTED = "external_untrusted"
    UNKNOWN = "unknown"


class VerificationStatus(str, Enum):
    VERIFIED = "verified"
    UNVERIFIED_EXTERNAL_CLAIM = "unverified_external_claim"
    CONFLICT_WITH_LMS = "conflict_with_lms"
    QUARANTINED_SUSPICIOUS = "quarantined_suspicious"


class RawDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_item_id: int = Field(ge=1)
    source_kind: SourceKind
    external_id: str = Field(min_length=1, max_length=256)
    content_hash: str = Field(min_length=8, max_length=128)
    sent_at: str = Field(min_length=10, max_length=64)
    sender: str = Field(default="", max_length=256)
    sender_trust: SenderTrust = SenderTrust.UNKNOWN
    spf_dkim_pass: bool = False
    title: str = Field(default="", max_length=512)
    body_text: str = ""
    sanitized_text: str = ""
    stripped_stealth_count: int = Field(default=0, ge=0)
    detected_course_codes: list[str] = Field(default_factory=list)
    extracted_urls: list[str] = Field(default_factory=list)
    linked_lms_item_id: int | None = None


class TriageResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["academic_critical", "opportunity", "keep", "noise"]
    score: float = Field(ge=0.0, le=1.0)
    semantic_sim: float = Field(default=0.0, ge=0.0, le=1.0)
    bandit_prob: float = Field(default=0.5, ge=0.0, le=1.0)
    rule_prior: float = Field(default=0.0, ge=0.0, le=1.0)
    hard_guard_triggered: bool = False
    suspicious: bool = False
    reason: str = Field(min_length=2, max_length=240)

    @model_validator(mode="after")
    def _enforce_hard_guards(self) -> TriageResult:
        if (self.hard_guard_triggered or self.suspicious) and self.decision == "noise":
            raise ValueError("Hard guard violated: course/attack items may never be triaged as noise")
        return self


class ExtractedCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal[
        "deadline", "event", "mark", "announcement", "opportunity", "noise", "suspicious"
    ]
    title: str = Field(min_length=2, max_length=180)
    course: str | None = None
    due_at: str | None = None
    time_known: bool = False
    weight: str | None = None
    evidence_quote: str = Field(min_length=4, max_length=500)
    span_start: int = Field(default=-1, ge=-1)
    span_end: int = Field(default=-1, ge=-1)
    suspicious: bool = False
    candidate_urls: list[str] = Field(default_factory=list)
    item_type: str | None = None
    is_mandatory: bool = True
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    life_kind: Literal["none", "bill", "renewal", "appointment", "pickup"] = "none"

    @model_validator(mode="after")
    def _check_time_known(self) -> ExtractedCandidate:
        if self.time_known and self.due_at is None:
            raise ValueError("time_known cannot be True when due_at is None")
        return self


class VerifiedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate: ExtractedCandidate
    status: VerificationStatus
    corroborating_item_id: int | None = None
    existing_lms_due_at: str | None = None
    verifier_notes: list[str] = Field(default_factory=list)


class ProposedAction(BaseModel):
    """Only T2 approval-gated actions may be proposed; T3 is structurally impossible."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["scout_url", "export_ics", "create_draft"]
    tier: Literal[ActionTier.T2_APPROVAL_REQUIRED] = ActionTier.T2_APPROVAL_REQUIRED
    payload: dict[str, Any] = Field(default_factory=dict)
    rationale: str = Field(min_length=4, max_length=240)
    decision: Literal["pending"] = "pending"

    @field_validator("payload")
    @classmethod
    def _block_secrets_in_payload(cls, value: dict[str, Any]) -> dict[str, Any]:
        forbidden = {"password", "mfa", "cookie", "token", "secret", "body_text"}
        bad = forbidden.intersection({k.lower() for k in value})
        if bad:
            raise ValueError(f"Forbidden sensitive keys in action payload: {sorted(bad)}")
        return value


class TransitionRecord(BaseModel):
    """Privacy-safe trace record: logs exception class names only, never raw error messages."""

    model_config = ConfigDict(extra="forbid")

    step: int = Field(ge=1)
    ts_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    from_stage: AgentStage
    to_stage: AgentStage
    node_name: str
    attempt: int = Field(default=1, ge=1)
    duration_ms: int = Field(ge=0)
    ok: bool = True
    error_type: str | None = None


class AgentState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=4, max_length=64)
    stage: AgentStage = AgentStage.INGEST
    step_count: int = Field(default=0, ge=0)
    max_steps: int = Field(default=12, ge=3, le=50)

    enrolled_courses: list[str] = Field(default_factory=list)
    owner_keep_words: list[str] = Field(default_factory=list)
    owner_skip_words: list[str] = Field(default_factory=list)

    doc: RawDocument
    triage: TriageResult | None = None
    candidates: list[ExtractedCandidate] = Field(default_factory=list)
    verified_items: list[VerifiedItem] = Field(default_factory=list)
    proposed_actions: list[ProposedAction] = Field(default_factory=list)

    filtered_reason: str | None = None
    dead_letter_error_type: str | None = None
    dead_letter_stage: AgentStage | None = None
    committed: bool = False
    transitions: list[TransitionRecord] = Field(default_factory=list)
    repair_attempts: int = Field(default=0, ge=0)
    repair_feedback: list[dict[str, str]] = Field(default_factory=list)
    verification_dropped: int = Field(default=0, ge=0)
    auto_quarantined: bool = False

    def audit_snapshot(self) -> dict[str, Any]:
        """Privacy-safe summary suitable for SQLite `audit` table or telemetry."""
        return {
            "run_id": self.run_id,
            "raw_item_id": self.doc.raw_item_id,
            "source_kind": self.doc.source_kind.value,
            "stage": self.stage.value,
            "steps": self.step_count,
            "triage": self.triage.decision if self.triage else None,
            "candidates_n": len(self.candidates),
            "verified_n": len(self.verified_items),
            "suspicious_n": sum(1 for v in self.verified_items if v.candidate.suspicious),
            "proposed_actions_n": len(self.proposed_actions),
            "repair_attempts": self.repair_attempts,
            "verification_dropped": self.verification_dropped,
            "filtered_reason": self.filtered_reason,
            "dead_letter_error_type": self.dead_letter_error_type,
            "committed": self.committed,
        }
