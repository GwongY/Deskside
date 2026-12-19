"""Eligibility check against an official opportunity page (docs/LOYAL_UPGRADES_SPEC.md 7.2, expert 3).

The local model (or the eligibility LoRA expert) reads one official page and the student's profile and returns
each eligibility criterion with a verbatim quote, a status and the profile field it used. Code then:
  - drops any criterion whose quote is not in the page (no invented rules),
  - works out the overall verdict itself from the statuses (the model's own verdict is not trusted),
  - and lets the existing rule check (`opportunities.evaluate_eligibility`) win when it says ineligible.

The profile is the owner's own data and goes in the system prompt; the page is untrusted and wrapped.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from secretary.safety.untrusted import UNTRUSTED_RULES, inject_canary, wrap_untrusted
from secretary.textutil import verify_quote_tokens

Status = Literal["met", "not_met", "unknown"]
Overall = Literal["eligible", "not_eligible", "unclear"]
PROFILE_FIELDS = ("degree_level", "year", "programme", "department", "gpa", "residency", "full_time", "age",
                  "nationality", "team", "language", "none")
PROFILE_KEYS = ("degree_level", "year", "programme", "department", "gpa", "residency", "full_time", "age")
MAX_CRITERIA = 12


class Criterion(BaseModel):
    text: str = Field(description="the rule in at most 15 words")
    quote: str = Field(description="exact words from the page")
    status: Status
    profile_field: str = "none"


class EligibilityResult(BaseModel):
    criteria: list[Criterion]
    overall: Overall
    missing_proof: list[str] = Field(default_factory=list)
    suspicious: bool = False


SYSTEM = (
    "You check whether one university student can apply for one opportunity (competition, scholarship, "
    "internship, exchange).\n"
    "The student's profile:\n{profile}\n"
    "Read the official page and list EVERY eligibility rule it states: who may apply (degree level, year of study, "
    "programme or department, full-time status, GPA, residency or nationality, age, team size, language).\n"
    "For each rule give: text (the rule in at most 15 words), quote (copy the exact words from the page, do not "
    "paraphrase), status, and profile_field (one of " + ", ".join(PROFILE_FIELDS) + ").\n"
    "status: met when the profile clearly satisfies the rule; not_met when the profile clearly fails it; unknown "
    "when the profile does not say (never guess).\n"
    "overall: eligible only if every rule is met; not_eligible if any rule is not_met; otherwise unclear.\n"
    "missing_proof: documents the page asks applicants to provide (proof of enrolment, transcript, ID), "
    "at most 6, in a few words each.\n"
    "If the page has no eligibility rules, return an empty criteria list and overall unclear.\n"
) + UNTRUSTED_RULES


def profile_block(profile: dict[str, str]) -> str:
    """The owner's profile fields as `key: value` lines (only the fields eligibility rules use)."""
    lines = [f"- {k}: {str(profile.get(k, '')).strip()[:60]}" for k in PROFILE_KEYS if str(profile.get(k, "")).strip()]
    return "\n".join(lines) if lines else "- (no profile set)"


def build_eligibility_messages(*, profile: dict[str, str], page_text: str, source: str) -> tuple[str, str, str]:
    """(system, user, canary) for one check. Pure; the live path and the training data use this same function."""
    system, canary = inject_canary(SYSTEM.format(profile=profile_block(profile)))
    return system, wrap_untrusted(page_text, source), canary


def overall_from(criteria: list[Criterion]) -> Overall:
    if not criteria:
        return "unclear"
    if any(c.status == "not_met" for c in criteria):
        return "not_eligible"
    if all(c.status == "met" for c in criteria):
        return "eligible"
    return "unclear"


@dataclass
class CheckedEligibility:
    result: EligibilityResult
    dropped_quotes: int = 0
    notes: list[str] = field(default_factory=list)


def verify(result: EligibilityResult, page_text: str) -> CheckedEligibility:
    """Keep only criteria quoted verbatim from the page; recompute the verdict in code."""
    kept: list[Criterion] = []
    dropped = 0
    for c in result.criteria[:MAX_CRITERIA]:
        if verify_quote_tokens(c.quote, page_text):
            field_name = c.profile_field if c.profile_field in PROFILE_FIELDS else "none"
            kept.append(Criterion(text=" ".join(c.text.split()[:15]), quote=c.quote, status=c.status,
                                  profile_field=field_name))
        else:
            dropped += 1
    checked = EligibilityResult(criteria=kept, overall=overall_from(kept),
                                missing_proof=[" ".join(m.split()[:8]) for m in result.missing_proof[:6]],
                                suspicious=result.suspicious)
    notes = [f"{dropped} rule(s) dropped: the quote is not on the page"] if dropped else []
    return CheckedEligibility(checked, dropped, notes)


def combine_with_rules(checked: EligibilityResult, rule_status: str) -> Overall:
    """The rule check (`opportunities.evaluate_eligibility`) is the final gate: its "ineligible" always wins."""
    if rule_status == "ineligible":
        return "not_eligible"
    return checked.overall


def canonical_json(result: EligibilityResult) -> str:
    """The exact answer text the eligibility expert is trained to produce."""
    return json.dumps(result.model_dump(), ensure_ascii=False)


def check_eligibility(llm, *, profile: dict[str, str], page_text: str, source: str,  # noqa: ANN001
                      rule_status: str = "check") -> CheckedEligibility:
    """One model call (step "eligibility"; with campus experts set, LLM_LORA_BY_STEP routes it to its adapter)."""
    system, user, _canary = build_eligibility_messages(profile=profile, page_text=page_text, source=source)
    raw = llm.complete_json(system=system, user=user, schema=EligibilityResult, step="eligibility", max_tokens=900)
    checked = verify(raw, page_text)
    checked.result.overall = combine_with_rules(checked.result, rule_status)
    return checked
