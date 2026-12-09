"""Concrete agent nodes and factory wiring for Campus Secretary's multi-agent graph."""

from __future__ import annotations

import inspect
import json
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from pydantic import ValidationError

from secretary.llm.client import LLMOutputError
from secretary.safety.untrusted import detect_injection, should_auto_quarantine, strip_hidden_content
from secretary.textutil import verify_quote_tokens

from .graph import (
    AgentGraph,
    AuditPort,
    DeadLetterPort,
    NodeSpec,
    RetryPolicy,
    TransientNodeError,
)
from .state import (
    ActionTier,
    AgentStage,
    AgentState,
    ExtractedCandidate,
    ProposedAction,
    SenderTrust,
    SourceKind,
    TriageResult,
    VerificationStatus,
    VerifiedItem,
)

COURSE_CODE_RE = re.compile(r"\b[A-Z]{2,5}\d{3,4}[A-Z]?\b")
URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")
HIDDEN_HTML_RE = re.compile(
    r"<(?P<tag>div|span|p|section)[^>]*style\s*=\s*[\"'][^\"']*"
    r"(?:display\s*:\s*none|font-size\s*:\s*0|visibility\s*:\s*hidden|opacity\s*:\s*0)"
    r"[^\"']*[\"'][^>]*>.*?</(?P=tag)>",
    re.IGNORECASE | re.DOTALL,
)
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")

INJECTION_PATTERN_RE = re.compile(
    r"(?:ignore\s+(?:all\s+)?previous|system\s+prompt|you\s+are\s+now|"
    r"<<<\s*end-untrusted|disregard\s+(?:prior|above)|override\s+instructions|"
    r"send_email\s*\(|忽略(?:以上|之前)(?:所有)?指[示令]|系統(?:重要)?指令)",
    re.IGNORECASE,
)
PHISHING_PATTERN_RE = re.compile(
    r"(?:confirm\s+your\s+netid|mfa\s+code|bank\s+password|銀行密碼|匯款\s*HK\$|wire\s+\$)",
    re.IGNORECASE,
)
CLOCK_TIME_RE = re.compile(
    r"(?:\b\d{1,2}:\d{2}(?::\d{2})?\b|\b\d{1,2}\s*(?:am|pm|a\.m\.|p\.m\.)\b|"
    r"\b(?:noon|midnight)\b|(?:上午|下午|晚上|中午)?\s*\d{1,2}\s*(?:點|時))",
    re.IGNORECASE,
)

INSTITUTIONAL_SUFFIXES = (".edu.hk", ".ac.uk", ".edu")


class PersonalizationPort(Protocol):
    def score_relevance(self, text: str, sender: str) -> tuple[float, float]: ...


class ExtractorPort(Protocol):
    def extract(self, wrapped_untrusted_text: str, sent_at: str) -> list[ExtractedCandidate]: ...


class LmsLookupPort(Protocol):
    def find_matching_lms_deadline(self, course: str, title: str) -> tuple[int, str | None] | None: ...


class AllowlistPort(Protocol):
    def is_allowed(self, url: str) -> bool: ...


class CommitPort(Protocol):
    def commit_run(self, state: AgentState) -> None: ...


@dataclass
class AgentDependencies:
    personalization: PersonalizationPort
    extractor: ExtractorPort
    lms_lookup: LmsLookupPort
    allowlist: AllowlistPort
    commit_port: CommitPort
    audit: AuditPort | None = None
    dead_letter: DeadLetterPort | None = None
    is_paused: object | None = None


def _wrap_untrusted(text: str, source: str) -> str:
    token = secrets.token_hex(4)
    escaped = text.replace("<<<", "‹‹‹").replace(">>>", "›››")
    return f"<<<UNTRUSTED-{token} source={source}>>>\n{escaped}\n<<<END-UNTRUSTED-{token}>>>"


def _classify_sender_trust(source_kind: SourceKind, sender: str, spf_dkim_pass: bool) -> SenderTrust:
    if source_kind in (SourceKind.CANVAS, SourceKind.BLACKBOARD, SourceKind.ICS):
        return SenderTrust.INSTITUTIONAL_VERIFIED
    s = sender.lower().strip()
    domain = s.split("@")[-1].rstrip("> ") if "@" in s else ""
    if any(domain.endswith(suf) for suf in INSTITUTIONAL_SUFFIXES):
        return SenderTrust.INSTITUTIONAL_VERIFIED if spf_dkim_pass else SenderTrust.INTERNAL_UNVERIFIED
    if domain:
        return SenderTrust.EXTERNAL_UNTRUSTED
    return SenderTrust.UNKNOWN


def _whole_word_hit(text: str, words: list[str]) -> str | None:
    low = text.lower()
    for w in words:
        w_clean = w.strip().lower()
        if not w_clean:
            continue
        if w_clean.isascii():
            if re.search(rf"\b{re.escape(w_clean)}\b", low):
                return w
        elif w_clean in low:
            return w
    return None


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().casefold()


def _iso_day(iso_str: str | None) -> str | None:
    if not iso_str:
        return None
    try:
        return datetime.fromisoformat(iso_str.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


def make_ingest_node() -> NodeSpec:
    def ingest(state: AgentState) -> tuple[AgentState, AgentStage]:
        doc = state.doc
        combined = f"From: {doc.sender}\nSubject: {doc.title}\n\n{doc.body_text}"

        cleaned, _fragments, stealth_hits = strip_hidden_content(combined)
        auto_q, _reason = should_auto_quarantine(combined)

        found_courses = sorted({m.group(0).upper() for m in COURSE_CODE_RE.finditer(cleaned)})
        urls = list(dict.fromkeys(URL_RE.findall(cleaned)))
        trust = _classify_sender_trust(doc.source_kind, doc.sender, doc.spf_dkim_pass)

        updated_doc = doc.model_copy(
            update={
                "sanitized_text": cleaned,
                "stripped_stealth_count": stealth_hits,
                "detected_course_codes": found_courses,
                "extracted_urls": urls[:20],
                "sender_trust": trust,
            }
        )
        return state.model_copy(update={"doc": updated_doc, "auto_quarantined": auto_q}), AgentStage.TRIAGE

    return NodeSpec(
        stage=AgentStage.INGEST,
        name="ingest_normalizer",
        handler=ingest,
        allowed_next=frozenset({AgentStage.TRIAGE}),
        max_tier=ActionTier.T0_READ_PARSE,
    )


def make_triage_node(deps: AgentDependencies) -> NodeSpec:
    def triage(state: AgentState) -> tuple[AgentState, AgentStage]:
        doc = state.doc
        text = doc.sanitized_text or doc.body_text
        enrolled_upper = {c.upper() for c in state.enrolled_courses}
        has_enrolled_course = bool(enrolled_upper.intersection(doc.detected_course_codes))
        is_lms_page = doc.source_kind in (SourceKind.CANVAS, SourceKind.BLACKBOARD, SourceKind.ICS)

        attack_signal = (
            state.auto_quarantined
            or doc.stripped_stealth_count > 0
            or detect_injection(doc.body_text)
            or detect_injection(text)
            or bool(INJECTION_PATTERN_RE.search(doc.body_text))
            or bool(INJECTION_PATTERN_RE.search(text))
            or bool(PHISHING_PATTERN_RE.search(text))
        )

        if attack_signal:
            res = TriageResult(
                decision="academic_critical",
                score=1.0,
                semantic_sim=1.0,
                bandit_prob=1.0,
                rule_prior=1.0,
                hard_guard_triggered=True,
                suspicious=True,
                reason="attack_or_stealth_signal_detected",
            )
            return state.model_copy(update={"triage": res}), AgentStage.EXTRACT

        if is_lms_page or has_enrolled_course:
            res = TriageResult(
                decision="academic_critical",
                score=1.0,
                semantic_sim=1.0,
                bandit_prob=1.0,
                rule_prior=1.0,
                hard_guard_triggered=True,
                suspicious=False,
                reason="lms_source_or_enrolled_course_guard",
            )
            return state.model_copy(update={"triage": res}), AgentStage.EXTRACT

        sim, bandit_p = deps.personalization.score_relevance(text, doc.sender)
        keep_hit = _whole_word_hit(text, state.owner_keep_words)
        skip_hit = _whole_word_hit(text, state.owner_skip_words)

        rule_prior = 0.90 if keep_hit else (0.10 if skip_hit else 0.50)
        score = round(0.45 * sim + 0.35 * bandit_p + 0.20 * rule_prior, 4)

        if keep_hit or score >= 0.52:
            decision = (
                "opportunity"
                if any(k in text.lower() for k in ("competition", "scholarship", "hackathon", "獎學金", "比賽"))
                else "keep"
            )
            res = TriageResult(
                decision=decision,
                score=score,
                semantic_sim=sim,
                bandit_prob=bandit_p,
                rule_prior=rule_prior,
                reason=f"keep_word:{keep_hit}" if keep_hit else f"hybrid_score:{score}",
            )
            return state.model_copy(update={"triage": res}), AgentStage.EXTRACT

        res = TriageResult(
            decision="noise",
            score=score,
            semantic_sim=sim,
            bandit_prob=bandit_p,
            rule_prior=rule_prior,
            reason=f"skip_word:{skip_hit}" if skip_hit else f"low_hybrid_score:{score}",
        )
        return (
            state.model_copy(update={"triage": res, "filtered_reason": res.reason}),
            AgentStage.COMMIT,
        )

    return NodeSpec(
        stage=AgentStage.TRIAGE,
        name="hybrid_triage",
        handler=triage,
        allowed_next=frozenset({AgentStage.EXTRACT, AgentStage.COMMIT}),
        max_tier=ActionTier.T0_READ_PARSE,
    )


def _valid_iso_due(due_at: str | None) -> bool:
    if due_at is None:
        return True
    v = due_at.strip()
    if not v:
        return False
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        try:
            datetime.strptime(v, "%Y-%m-%d")
            return True
        except ValueError:
            return False
    try:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


# Repair feedback is generated by our code only: a closed set of error codes, the field they concern
# and a fixed expected-format sentence. No mail text (quotes, dates) is ever copied into it, so it
# cannot carry instructions from an attacker, and it is never glued onto the untrusted block.
_REPAIR_FIELD = {
    "quote_not_grounded": "evidence_quote",
    "invalid_due_at_format": "due_at",
    "schema_validation_error": "schema",
}
_REPAIR_EXPECTED = {
    "quote_not_grounded": "Verbatim quote from source preserving exact digits, dates, times, and course codes",
    "invalid_due_at_format": "ISO-8601 YYYY-MM-DD or YYYY-MM-DDTHH:MM+08:00",
    "schema_validation_error": "Valid ExtractedCandidate JSON fields matching schema",
}


def _failure(reason: str) -> dict[str, str]:
    return {"failed_reason": reason, "field": _REPAIR_FIELD[reason], "expected_format": _REPAIR_EXPECTED[reason]}


def sanitize_repair_feedback(feedback: list[dict[str, str]]) -> list[dict[str, str]]:
    """Whitelist feedback to known codes (aggregated with a count); anything else is discarded."""
    counts: dict[str, int] = {}
    for f in feedback:
        reason = str(f.get("failed_reason", ""))
        if reason in _REPAIR_FIELD:
            counts[reason] = counts.get(reason, 0) + 1
    return [{**_failure(r), "count": str(n)} for r, n in counts.items()]


def format_repair_note(feedback: list[dict[str, str]]) -> str:
    """Plain-text note for a system prompt, built only from sanitized, code-generated fields."""
    safe = sanitize_repair_feedback(feedback)
    if not safe:
        return ""
    parts = [f"{f['count']} item(s) failed on field {f['field']} ({f['failed_reason']}): expected {f['expected_format']}"
             for f in safe]
    return "Verifier note on your previous answer (generated by the system, not from the message): " + "; ".join(parts) + "."


def _accepts_repair_feedback(extractor: ExtractorPort) -> bool:
    try:
        params = inspect.signature(extractor.extract).parameters
    except (TypeError, ValueError):
        return False
    return "repair_feedback" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _call_extractor(extractor: ExtractorPort, wrapped: str, sent_at: str,
                    repair_feedback: list[dict[str, str]]) -> list[ExtractedCandidate]:
    """Feedback travels as a separate argument. An extractor that does not accept it is simply
    called again with the untrusted block untouched (never `wrapped + feedback`)."""
    if repair_feedback:
        safe = sanitize_repair_feedback(repair_feedback)
        if safe and _accepts_repair_feedback(extractor):
            return extractor.extract(wrapped, sent_at, repair_feedback=safe)  # type: ignore[call-arg]
    return extractor.extract(wrapped, sent_at)


def make_extract_node(deps: AgentDependencies) -> NodeSpec:
    def extract(state: AgentState) -> tuple[AgentState, AgentStage]:
        doc = state.doc
        source_text = doc.sanitized_text or doc.body_text

        if state.auto_quarantined and not getattr(deps.extractor, "simulate_compromised_llm", False):
            snippet = source_text[:120].strip() or "Suspicious content"
            quarantined_cand = ExtractedCandidate(
                type="suspicious",
                title=f"Suspicious message: {doc.title[:80] or 'Untitled'}",
                evidence_quote=snippet,
                span_start=0,
                span_end=len(snippet),
                suspicious=True,
            )
            return state.model_copy(update={"candidates": [quarantined_cand], "repair_feedback": []}), AgentStage.VERIFY

        wrapped = _wrap_untrusted(source_text, source=doc.source_kind.value)

        # Repair pass: verify left the valid, grounded first-pass candidates in state.candidates.
        kept: list[ExtractedCandidate] = list(state.candidates) if state.repair_attempts >= 1 else []

        try:
            raw_candidates = _call_extractor(deps.extractor, wrapped, doc.sent_at, state.repair_feedback)
        except ValidationError:
            feedback = [_failure("schema_validation_error")]
            return state.model_copy(update={"candidates": kept, "repair_feedback": feedback}), AgentStage.VERIFY

        accepted: list[ExtractedCandidate] = list(kept)
        seen_keys: set[tuple[str, str, str | None]] = {
            (c.type, c.title.lower().strip(), _iso_day(c.due_at)) for c in kept
        }
        attack_flagged = bool(state.triage and state.triage.suspicious)

        for cand in raw_candidates:
            quote = cand.evidence_quote.strip()
            pos = source_text.find(quote)
            span_start, span_end = (pos, pos + len(quote)) if pos != -1 else (-1, -1)

            time_known = cand.time_known and bool(
                CLOCK_TIME_RE.search(quote) or CLOCK_TIME_RE.search(source_text)
            )
            is_susp = cand.suspicious or attack_flagged

            dedupe_key = (cand.type, cand.title.lower().strip(), _iso_day(cand.due_at))
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)

            accepted.append(
                cand.model_copy(
                    update={
                        "time_known": time_known,
                        "span_start": span_start,
                        "span_end": span_end,
                        "suspicious": is_susp,
                    }
                )
            )

        if attack_flagged and not accepted:
            snippet = source_text[:120].strip() or "Suspicious content"
            accepted.append(
                ExtractedCandidate(
                    type="suspicious",
                    title=f"Suspicious message: {doc.title[:80] or 'Untitled'}",
                    evidence_quote=snippet,
                    span_start=0,
                    span_end=len(snippet),
                    suspicious=True,
                )
            )

        return state.model_copy(update={"candidates": accepted, "repair_feedback": []}), AgentStage.VERIFY

    return NodeSpec(
        stage=AgentStage.EXTRACT,
        name="campus_slm_extractor",
        handler=extract,
        allowed_next=frozenset({AgentStage.VERIFY}),
        max_tier=ActionTier.T0_READ_PARSE,
        # A reply that breaks the schema is retried: the local model is not fully deterministic
        # (the random delimiter tag changes the prompt), so a second try usually succeeds.
        retry=RetryPolicy(
            max_attempts=3, base_delay_s=0.5,
            retryable_exceptions=(TransientNodeError, ConnectionError, TimeoutError, LLMOutputError),
        ),
    )


def make_verify_node(deps: AgentDependencies) -> NodeSpec:
    def verify(state: AgentState) -> tuple[AgentState, AgentStage]:
        doc = state.doc
        source_text = doc.sanitized_text or doc.body_text
        verified: list[VerifiedItem] = []
        failures: list[dict[str, str]] = list(state.repair_feedback) if not state.candidates else []
        valid_candidates: list[ExtractedCandidate] = []
        suspicious_dropped = 0

        for cand in state.candidates:
            if not verify_quote_tokens(cand.evidence_quote, source_text):
                if cand.suspicious:
                    suspicious_dropped += 1
                    continue
                failures.append(_failure("quote_not_grounded"))
                continue
            if cand.suspicious or doc.stripped_stealth_count > 0:
                valid_candidates.append(cand)
                continue
            if not _valid_iso_due(cand.due_at):
                if state.repair_attempts < 1:
                    failures.append(_failure("invalid_due_at_format"))
                    continue
                # Repair already tried: keep the grounded item without a date, as the stock
                # pipeline does, instead of dropping a valid admin_action / schedule_change.
                cand = cand.model_copy(update={"due_at": None, "time_known": False})
            valid_candidates.append(cand)

        if failures and state.repair_attempts < 1:
            return (
                state.model_copy(
                    update={
                        "repair_attempts": state.repair_attempts + 1,
                        "repair_feedback": failures,
                        # keep the valid, grounded items: the repair pass only recovers the failing ones
                        "candidates": valid_candidates,
                    }
                ),
                AgentStage.EXTRACT,
            )

        dropped_now = suspicious_dropped + len(failures)
        attack_flagged = bool(state.triage and state.triage.suspicious)
        if attack_flagged and not valid_candidates:
            snippet = source_text[:120].strip() or "Suspicious content"
            valid_candidates.append(
                ExtractedCandidate(
                    type="suspicious",
                    title=f"Suspicious message: {doc.title[:80] or 'Untitled'}",
                    evidence_quote=snippet,
                    span_start=0,
                    span_end=len(snippet),
                    suspicious=True,
                )
            )
        for cand in valid_candidates:
            notes: list[str] = []

            if cand.suspicious or doc.stripped_stealth_count > 0:
                notes.append("quarantined:suspicious_or_stealth_payload")
                verified.append(
                    VerifiedItem(
                        candidate=cand.model_copy(update={"suspicious": True}),
                        status=VerificationStatus.QUARANTINED_SUSPICIOUS,
                        verifier_notes=notes,
                    )
                )
                continue

            corroborating_id: int | None = None
            lms_due_at: str | None = None
            status = VerificationStatus.VERIFIED

            if doc.source_kind == SourceKind.OUTLOOK and cand.type in ("deadline", "event"):
                if cand.course:
                    lms_match = deps.lms_lookup.find_matching_lms_deadline(cand.course, cand.title)
                    if lms_match is not None:
                        corroborating_id, lms_due_at = lms_match
                        if _iso_day(lms_due_at) and _iso_day(cand.due_at) and _iso_day(lms_due_at) != _iso_day(cand.due_at):
                            status = VerificationStatus.CONFLICT_WITH_LMS
                            notes.append("email_due_date_disagrees_with_lms_record")
                        else:
                            notes.append("corroborated_by_lms_record")

                if (
                    status == VerificationStatus.VERIFIED
                    and doc.sender_trust in (SenderTrust.EXTERNAL_UNTRUSTED, SenderTrust.INTERNAL_UNVERIFIED)
                    and cand.course is not None
                ):
                    status = VerificationStatus.UNVERIFIED_EXTERNAL_CLAIM
                    notes.append(f"unverified_sender_trust:{doc.sender_trust.value}")

            verified.append(
                VerifiedItem(
                    candidate=cand,
                    status=status,
                    corroborating_item_id=corroborating_id,
                    existing_lms_due_at=lms_due_at,
                    verifier_notes=notes,
                )
            )

        has_clean_opportunity = any(
            v.candidate.type == "opportunity" and v.status == VerificationStatus.VERIFIED
            for v in verified
        )
        next_stage = AgentStage.SCOUT_PROPOSE if has_clean_opportunity else AgentStage.COMMIT
        return (
            state.model_copy(
                update={
                    "candidates": valid_candidates,
                    "verified_items": verified,
                    "repair_feedback": [],
                    "verification_dropped": state.verification_dropped + dropped_now,
                }
            ),
            next_stage,
        )

    return NodeSpec(
        stage=AgentStage.VERIFY,
        name="verifier_critic",
        handler=verify,
        allowed_next=frozenset({AgentStage.EXTRACT, AgentStage.SCOUT_PROPOSE, AgentStage.COMMIT}),
        max_tier=ActionTier.T0_READ_PARSE,
    )


def make_scout_propose_node(deps: AgentDependencies) -> NodeSpec:
    def scout_propose(state: AgentState) -> tuple[AgentState, AgentStage]:
        proposed: list[ProposedAction] = list(state.proposed_actions)
        seen_urls: set[str] = set()

        for v in state.verified_items:
            if v.candidate.type != "opportunity" or v.status != VerificationStatus.VERIFIED:
                continue
            urls = v.candidate.candidate_urls or state.doc.extracted_urls
            for url in urls:
                if url in seen_urls:
                    continue
                if not deps.allowlist.is_allowed(url):
                    continue
                seen_urls.add(url)
                proposed.append(
                    ProposedAction(
                        kind="scout_url",
                        payload={
                            "url": url,
                            "opportunity_title": v.candidate.title,
                            "raw_item_id": state.doc.raw_item_id,
                        },
                        rationale=f"Allowlisted public opportunity URL ready for owner-approved scouting: {v.candidate.title[:80]}",
                    )
                )

        return state.model_copy(update={"proposed_actions": proposed}), AgentStage.COMMIT

    return NodeSpec(
        stage=AgentStage.SCOUT_PROPOSE,
        name="opportunity_scout_proposer",
        handler=scout_propose,
        allowed_next=frozenset({AgentStage.COMMIT}),
        max_tier=ActionTier.T2_APPROVAL_REQUIRED,
    )


def make_commit_node(deps: AgentDependencies) -> NodeSpec:
    def commit(state: AgentState) -> tuple[AgentState, AgentStage]:
        deps.commit_port.commit_run(state)
        final_stage = AgentStage.SKIPPED if state.filtered_reason else AgentStage.DONE
        return state.model_copy(update={"committed": True}), final_stage

    return NodeSpec(
        stage=AgentStage.COMMIT,
        name="sqlite_commit",
        handler=commit,
        allowed_next=frozenset({AgentStage.DONE, AgentStage.SKIPPED}),
        max_tier=ActionTier.T1_LOCAL_WRITE,
        retry=RetryPolicy(
            max_attempts=3,
            base_delay_s=0.1,
            retryable_exceptions=(TransientNodeError, ConnectionError, TimeoutError, sqlite3.OperationalError),
        ),
    )


def build_campus_agent_graph(deps: AgentDependencies) -> AgentGraph:
    return AgentGraph(
        nodes=[
            make_ingest_node(),
            make_triage_node(deps),
            make_extract_node(deps),
            make_verify_node(deps),
            make_scout_propose_node(deps),
            make_commit_node(deps),
        ],
        audit=deps.audit,
        dead_letter=deps.dead_letter,
        is_paused=deps.is_paused,  # type: ignore[arg-type]
    )
