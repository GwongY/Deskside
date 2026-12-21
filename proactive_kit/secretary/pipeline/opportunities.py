"""Auto-populate and score `opportunity` rows from extracted `opportunity` items.

Deterministic, zero-LLM scoring against `/profile` + `interests.keep` so `/opps` and digests
surface relevant competitions, scholarships, and internships automatically.
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from typing import Any

from secretary.domain import ItemRow
from secretary.prefs import Interests, first_match
from secretary.store import proactive_repo

_URL_RE = re.compile(r"https?://[^\s<>)\"']+", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}")


def extract_first_url(text: str) -> str | None:
    m = _URL_RE.search(text or "")
    return m.group(0).rstrip(".,;:") if m else None


def score_opportunity_fit(
    *,
    title: str,
    evidence_quote: str,
    body_text: str = "",
    profile: Mapping[str, str] | None = None,
    interests: Interests | None = None,
) -> tuple[float, str]:
    """Return (fit_score in [0.1, 1.0], short reason) using keep-list and profile overlap."""
    haystack = f"{title}\n{evidence_quote}\n{body_text[:1200]}"
    low = haystack.casefold()
    reasons: list[str] = []
    score = 0.25

    if interests and interests.keep:
        matched_keep = [t for t in interests.keep if first_match(haystack, (t,))]
        if matched_keep:
            score += min(0.45, 0.25 + 0.10 * (len(matched_keep) - 1))
            reasons.append("keep match: " + ", ".join(matched_keep[:3]))

    if profile:
        prof_terms: list[str] = []
        for val in profile.values():
            prof_terms.extend(_WORD_RE.findall(str(val).casefold()))
        unique_terms = list(dict.fromkeys(prof_terms))
        matched_prof = [t for t in unique_terms if t in low]
        if matched_prof:
            score += min(0.30, 0.15 + 0.05 * (len(matched_prof) - 1))
            reasons.append("profile match: " + ", ".join(matched_prof[:3]))

    if interests and interests.skip and not reasons:
        if skipped := first_match(haystack, interests.skip):
            score = 0.10
            reasons.append(f"skip term: {skipped}")

    final_score = round(min(1.0, max(0.1, score)), 2)
    reason_text = "; ".join(reasons) if reasons else "general campus opportunity"
    return final_score, reason_text


def sync_opportunity_for_item(
    conn: sqlite3.Connection,
    *,
    item_id: int,
    item: ItemRow,
    raw_title: str,
    raw_body: str,
    raw_url: str | None,
    organiser: str | None,
    profile: Mapping[str, str] | None,
    interests: Interests | None,
    commit: bool = False,
) -> int:
    """Upsert an `opportunity` row linked to `item_id` with computed fit score."""
    official_url = raw_url or extract_first_url(raw_body)
    fit_score, fit_reason = score_opportunity_fit(
        title=item.title,
        evidence_quote=item.evidence_quote,
        body_text=f"{raw_title}\n{raw_body}",
        profile=profile,
        interests=interests,
    )
    return proactive_repo.upsert_opportunity_from_item(
        conn,
        item_id=item_id,
        name=item.title,
        organiser=organiser,
        official_url=official_url,
        deadline=item.due_at,
        deadline_time_known=item.time_known,
        fit_score=fit_score,
        fit_reason=fit_reason,
        commit=commit,
    )
