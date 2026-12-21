"""Stage-1 narrow email triage for small local LLMs (e.g., Qwen3.8-9B-Q6_K).

Why this exists:
- Keyword promo rules miss university mass-mailers that contain words like "talk" or "competition".
- Running a narrow 3-bucket classification pass on the subject + sender + first ~400 tokens
  lets a 9B model filter campus noise accurately before the heavier extraction pass, while
  learning from the owner's recent one-tap "Not relevant" examples stored in SQLite.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel

from secretary.llm.client import JsonLLM
from secretary.safety.untrusted import UNTRUSTED_RULES, wrap_untrusted

TriageBucket = Literal["course_or_deadline", "opportunity", "promo_or_fyi"]


class TriageDecision(BaseModel):
    bucket: TriageBucket
    reason: str


TRIAGE_SYSTEM_PROMPT = (
    "You classify one university email into exactly one bucket for a student.\n"
    "Buckets:\n"
    "- course_or_deadline: coursework, assignments, quizzes, exams, labs, grades, timetable changes, "
    "mandatory university notices, or personal replies from staff/classmates.\n"
    "- opportunity: competitions, scholarships, internships, research openings, exchanges, or "
    "career/tech events matching the student's profile.\n"
    "- promo_or_fyi: mass campus promotions, general newsletters, club ads, surveys, sports/arts "
    "broadcasts, or irrelevant talks.\n"
    "When unsure between course_or_deadline and promo_or_fyi, choose course_or_deadline.\n"
    "reason: at most 12 words explaining why.\n"
    "{profile_block}"
    "{examples_block}"
) + UNTRUSTED_RULES


def should_auto_mute_sender(dismissed_count: int, kept_count: int, *, threshold: int = 3) -> bool:
    """Auto-mute a sender only after repeated dismissals with zero kept items."""
    return dismissed_count >= threshold and kept_count == 0


def _format_profile(profile: Mapping[str, str] | None) -> str:
    if not profile:
        return ""
    pairs = [f"{k}={v}" for k, v in list(profile.items())[:12]]
    return "Student profile: " + "; ".join(pairs) + "\n"


def _format_examples(examples: Sequence[Mapping[str, Any]] | None) -> str:
    if not examples:
        return ""
    lines = ["Recent owner corrections (follow these preferences):"]
    for ex in examples[:5]:
        sender = str(ex.get("sender", "")).strip()[:60]
        title = str(ex.get("title", "")).strip()[:100]
        label = str(ex.get("label", "")).strip()
        reason = str(ex.get("reason", "")).strip()[:80]
        suffix = f" ({reason})" if reason else ""
        lines.append(f"- [{label}] from={sender} | subject={title}{suffix}")
    return "\n".join(lines) + "\n"


def triage_mail(
    llm: JsonLLM,
    *,
    sender: str,
    title: str,
    body_text: str,
    profile: Mapping[str, str] | None = None,
    examples: Sequence[Mapping[str, Any]] | None = None,
    max_body_chars: int = 1600,
    private: bool = True,
) -> TriageDecision:
    """Classify one email using a tiny bounded preview and strict JSON schema."""
    system = TRIAGE_SYSTEM_PROMPT.format(
        profile_block=_format_profile(profile),
        examples_block=_format_examples(examples),
    )
    preview = (body_text or "").strip()[:max_body_chars]
    payload = f"Sender: {sender}\nSubject: {title}\n\n{preview}"
    decision = llm.complete_json(
        system=system,
        user=wrap_untrusted(payload, f"outlook:{sender}"),
        schema=TriageDecision,
        step="triage",
        private=private,
    )
    return TriageDecision(bucket=decision.bucket, reason=decision.reason.strip()[:120])
