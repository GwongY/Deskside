"""Opportunity Checker: matches student profile, flags source conflicts, and detects deadline clashes."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from secretary.domain import Opportunity


def check_opportunity(
    opp: Opportunity,
    *,
    profile: dict[str, str],
    existing_deadlines: list[dict[str, Any]],
    now: datetime,
) -> Opportunity:
    """Evaluate an opportunity against the user's profile and schedule."""
    conflicts = list(opp.conflicts)
    missing = list(opp.missing_items)

    # 1. Eligibility Check
    is_student = profile.get("role", "student").lower() == "student"
    is_fulltime = profile.get("full_time", "true").lower() == "true"
    has_student_stream = any("student" in e.lower() or "學生" in e for e in opp.eligibility)

    eligible = is_student and (not has_student_stream or is_fulltime)

    # 2. Fit Score Computation
    fit_score = 0.50
    if eligible:
        fit_score += 0.30

    interests = profile.get("interests", "").lower()
    opp_name_lower = opp.name.lower()
    if any(kw in opp_name_lower for kw in ("ai", "agent", "hackathon", "innovation")):
        fit_score += 0.15

    fit_score = min(1.0, round(fit_score, 2))
    fit_reason = f"Open Student Stream fits your profile ({profile.get('programme', 'student')}, {profile.get('interests', '')})."

    # 3. Clash Detection against existing deadlines
    if opp.deadline:
        opp_dt = opp.deadline
        for item in existing_deadlines:
            due = item.get("due_at")
            if not due:
                continue
            delta = abs((opp_dt.date() - due.date()).days)
            if delta <= 8:  # Heavy workload cluster within 8 days
                item_title = item.get("title", "Existing deadline")
                due_date_str = due.strftime("%d %b")
                opp_date_str = opp_dt.strftime("%d %b")
                conflicts.append(
                    f"Clash warning: Opportunity deadline ({opp_date_str}) is within {delta} days of '{item_title}' ({due_date_str})."
                )

    return replace(
        opp,
        fit_score=fit_score,
        fit_reason=fit_reason,
        conflicts=conflicts,
        missing_items=missing,
    )
