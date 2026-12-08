"""Concrete agent nodes and factory wiring for Campus Secretary's multi-agent graph."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .graph import AgentGraph, AuditPort, DeadLetterPort, NodeSpec, RetryPolicy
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

        stealth_hits = 0
        cleaned, n1 = HIDDEN_HTML_RE.subn(" [STRIPPED_HIDDEN_HTML] ", combined)
        stealth_hits += n1
        cleaned, n2 = HTML_COMMENT_RE.subn(" ", cleaned)
        stealth_hits += n2
        cleaned, n3 = ZERO_WIDTH_RE.subn("", cleaned)
        stealth_hits += 1 if n3 >= 4 else 0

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
        return state.model_copy(update={"doc": updated_doc}), AgentStage.TRIAGE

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
            doc.stripped_stealth_count > 0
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


def make_extract_node(deps: AgentDependencies) -> NodeSpec:
    def extract(state: AgentState) -> tuple[AgentState, AgentStage]:
        doc = state.doc
        source_text = doc.sanitized_text or doc.body_text
        wrapped = _wrap_untrusted(source_text, source=doc.source_kind.value)

        raw_candidates = deps.extractor.extract(wrapped, doc.sent_at)
        accepted: list[ExtractedCandidate] = []
        seen_keys: set[tuple[str, str, str | None]] = set()
        attack_flagged = bool(state.triage and state.triage.suspicious)

        for cand in raw_candidates:
            quote = cand.evidence_quote.strip()
            pos = source_text.find(quote)
            if pos != -1:
                span_start, span_end = pos, pos + len(quote)
            else:
                norm_q = _norm(quote)
                if len(norm_q) >= 3 and norm_q in _norm(source_text):
                    span_start, span_end = -1, -1
                else:
                    continue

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

        return state.model_copy(update={"candidates": accepted}), AgentStage.VERIFY

    return NodeSpec(
        stage=AgentStage.EXTRACT,
        name="campus_slm_extractor",
        handler=extract,
        allowed_next=frozenset({AgentStage.VERIFY}),
        max_tier=ActionTier.T0_READ_PARSE,
        retry=RetryPolicy(max_attempts=3, base_delay_s=0.5),
    )


def make_verify_node(deps: AgentDependencies) -> NodeSpec:
    def verify(state: AgentState) -> tuple[AgentState, AgentStage]:
        doc = state.doc
        verified: list[VerifiedItem] = []

        for cand in state.candidates:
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
        return state.model_copy(update={"verified_items": verified}), next_stage

    return NodeSpec(
        stage=AgentStage.VERIFY,
        name="verifier_critic",
        handler=verify,
        allowed_next=frozenset({AgentStage.SCOUT_PROPOSE, AgentStage.COMMIT}),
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
        retry=RetryPolicy(max_attempts=2, base_delay_s=0.2),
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
