"""Turn extracted `opportunity` items into opportunity cards with a simple, explainable fit score.

No LLM: the score is keep-list and profile word overlap, so it is fast, repeatable and easy to
explain on a card. The link on a card is only "a link found in the mail", never treated as an
official page: mail is untrusted and could carry a phishing link.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from secretary.domain import Opportunity
from secretary.prefs import Interests, first_match, load_interests
from secretary.store import repo

_URL = re.compile(r"https?://[^\s<>()\"'\]]+", re.IGNORECASE)
_PROFILE_WORD = re.compile(r"[a-z][a-z+#]{3,}|[一-鿿]{2,}")  # English words of 4+ letters, Chinese 2+
_PROFILE_STOP = frozenset({"year", "student", "students", "university", "full", "time", "full-time",
                           "polyu", "bachelor", "degree", "programme", "program"})

_YEAR_RE = re.compile(r"\byear\s*([1-6])\b|\by([1-6])\b|([一二三四五六])年級", re.IGNORECASE)
_GPA_RE = re.compile(r"\bgpa\s*(?:>=|≥|of|at\s+least|min(?:imum)?|:)?\s*(\d(?:\.\d{1,2})?)", re.IGNORECASE)
_TEAM_RE = re.compile(r"(\d+\s*(?:-|to|至)\s*\d+\s*(?:members|students|名成員)?|up\s+to\s+\d+\s+members)", re.IGNORECASE)
_ZH_YEAR_MAP = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}


class Eligibility(BaseModel):
    degree_levels: list[str] = Field(default_factory=list)
    allowed_years: list[int] = Field(default_factory=list)
    departments: list[str] = Field(default_factory=list)
    gpa_min: float | None = Field(default=None, ge=0.0, le=4.5)
    team_size: str | None = None
    evidence_quote: str = ""


@dataclass(frozen=True)
class EligibilityVerdict:
    status: Literal["eligible", "check", "ineligible"]
    badge: str
    reasons: list[str] = field(default_factory=list)


def parse_eligibility_rules(rules: list[str]) -> Eligibility | None:
    """Extract structured Eligibility fields deterministically from raw rule strings."""
    cleaned = [str(r).strip() for r in (rules or []) if str(r).strip()]
    if not cleaned:
        return None
    blob = " ; ".join(cleaned)
    low = blob.lower()

    degrees: list[str] = []
    if any(k in low for k in ("undergraduate", "bachelor", "ug", "本科")):
        degrees.append("undergraduate")
    if any(k in low for k in ("postgraduate", "master", "phd", "pg", "研究生", "碩士", "博士")):
        degrees.append("postgraduate")

    years: list[int] = []
    for m in _YEAR_RE.finditer(blob):
        tok = m.group(1) or m.group(2) or m.group(3)
        if tok:
            yr = int(tok) if tok.isdigit() else _ZH_YEAR_MAP.get(tok, 0)
            if 1 <= yr <= 6 and yr not in years:
                years.append(yr)

    gpa_min: float | None = None
    if m_gpa := _GPA_RE.search(blob):
        try:
            gpa_min = float(m_gpa.group(1))
        except ValueError:
            gpa_min = None

    team_size: str | None = None
    if m_team := _TEAM_RE.search(blob):
        team_size = m_team.group(1).strip()

    departments: list[str] = []
    for dept_kw in ("engineering", "computing", "computer science", "radiography", "business", "design", "nursing"):
        if dept_kw in low:
            departments.append(dept_kw)

    return Eligibility(
        degree_levels=degrees,
        allowed_years=years,
        departments=departments,
        gpa_min=gpa_min,
        team_size=team_size,
        evidence_quote=blob[:300],
    )


def _norm_degree(raw: str) -> str | None:
    low = (raw or "").strip().lower()
    if not low:
        return None
    if any(k in low for k in ("ug", "undergrad", "bachelor", "bsc", "beng", "bba", "ba", "本科")):
        return "undergraduate"
    if any(k in low for k in ("pg", "postgrad", "master", "msc", "mphil", "phd", "研究生", "碩士", "博士")):
        return "postgraduate"
    return None


def _parse_profile_year(raw: str) -> int | None:
    m = re.search(r"(\d)", raw or "")
    return int(m.group(1)) if m else None


def evaluate_eligibility(elig: Eligibility | None, profile: dict[str, str]) -> EligibilityVerdict:
    """Deterministically compare opportunity eligibility criteria against owner's `/profile`."""
    if elig is None:
        return EligibilityVerdict(status="check", badge="⚠️ Check Eligibility", reasons=["no structured rules"])

    reasons_bad: list[str] = []
    reasons_missing: list[str] = []

    if elig.degree_levels:
        prof_deg = _norm_degree(profile.get("degree_level") or profile.get("degree") or profile.get("programme") or "")
        if prof_deg is None:
            reasons_missing.append("degree level unset")
        elif prof_deg not in elig.degree_levels:
            reasons_bad.append(f"requires {'/'.join(elig.degree_levels)}")

    if elig.allowed_years:
        prof_yr = _parse_profile_year(profile.get("year") or "")
        if prof_yr is None:
            reasons_missing.append("year unset")
        elif prof_yr not in elig.allowed_years:
            reasons_bad.append(f"requires Year {'/'.join(str(y) for y in elig.allowed_years)}")

    if elig.departments:
        prof_dept = (profile.get("department") or profile.get("major") or profile.get("programme") or "").lower()
        if not prof_dept.strip():
            reasons_missing.append("department/major unset")
        elif not any(d in prof_dept for d in elig.departments):
            reasons_bad.append(f"requires {'/'.join(elig.departments)}")

    if elig.gpa_min is not None:
        raw_gpa = (profile.get("gpa") or "").strip()
        if not raw_gpa:
            reasons_missing.append("GPA unset")
        else:
            try:
                if float(raw_gpa) < elig.gpa_min:
                    reasons_bad.append(f"requires GPA >= {elig.gpa_min:.2f}")
            except ValueError:
                reasons_missing.append("GPA invalid")

    if reasons_bad:
        reason_str = "; ".join(reasons_bad)
        return EligibilityVerdict(status="ineligible", badge=f"❌ Ineligible ({reason_str})", reasons=reasons_bad)

    has_any_criterion = bool(elig.degree_levels or elig.allowed_years or elig.departments or elig.gpa_min is not None)
    if not has_any_criterion or reasons_missing:
        return EligibilityVerdict(
            status="check",
            badge="⚠️ Check Eligibility",
            reasons=reasons_missing or ["verify rules on official page"],
        )
    return EligibilityVerdict(status="eligible", badge="✅ Eligible", reasons=[])


def rank_opportunities_with_eligibility(
    opps: list[Opportunity], profile: dict[str, str]
) -> list[tuple[Opportunity, EligibilityVerdict]]:
    """Attach eligibility verdicts and sort ineligible cards to the bottom without deleting them."""
    scored: list[tuple[Opportunity, EligibilityVerdict]] = []
    for opp in opps:
        verdict = evaluate_eligibility(parse_eligibility_rules(opp.eligibility), profile)
        scored.append((opp, verdict))

    order_rank = {"eligible": 0, "check": 1, "ineligible": 2}
    scored.sort(key=lambda pair: (order_rank[pair[1].status], -(pair[0].fit_score or 0.0), pair[0].id or 0))
    return scored


def first_link(text: str) -> str | None:
    m = _URL.search(text or "")
    return m.group(0).rstrip(".,;:!?") if m else None


def profile_terms(profile: dict[str, str]) -> list[str]:
    words: list[str] = []
    for value in profile.values():
        for w in _PROFILE_WORD.findall(str(value).casefold()):
            if w not in _PROFILE_STOP and w not in words:
                words.append(w)
    return words


def score_fit(text: str, *, profile: dict[str, str], interests: Interests) -> tuple[float, str]:
    """(score 0.1-1.0, reason). Base 0.3; keep words add up to 0.45; profile words up to 0.25;
    a skip word with no keep or profile match drops it to 0.1."""
    keep = [t for t in interests.keep if first_match(text, (t,))]
    prof = [t for t in profile_terms(profile) if first_match(text, (t,))]
    score, reasons = 0.3, []
    if keep:
        score += min(0.45, 0.3 + 0.075 * (len(keep) - 1))
        reasons.append("matches your interests: " + ", ".join(keep[:3]))
    if prof:
        score += min(0.25, 0.15 + 0.05 * (len(prof) - 1))
        reasons.append("matches your profile: " + ", ".join(prof[:3]))
    if not reasons and (skip := first_match(text, interests.skip)):
        return 0.1, f"you skip “{skip}”"
    return round(min(score, 1.0), 2), "; ".join(reasons) or "general campus opportunity"


def sync_opportunity_cards(conn: sqlite3.Connection, *, now: datetime) -> int:
    """Create a card for every active opportunity item that has none yet. Returns how many."""
    profile, interests = repo.get_profile(conn), load_interests(conn)
    made = 0
    for r in repo.opportunity_items_without_card(conn):
        text = f"{r['title']}\n{r['evidence_quote']}\n{r['raw_title']}\n{r['raw_body'][:3000]}"
        score, reason = score_fit(text, profile=profile, interests=interests)
        sender = r["source_name"].split(":", 1)[-1] if r["kind"] == "outlook" else r["kind"]
        repo.insert_opportunity(conn, Opportunity(
            item_id=r["id"], name=r["title"], organiser=sender,
            official_url=r["raw_url"] or first_link(r["raw_body"]),
            deadline=datetime.fromisoformat(r["due_at"]) if r["due_at"] else None,
            deadline_time_known=bool(r["time_known"]), fit_score=score, fit_reason=reason,
        ))
        made += 1
    if made:
        repo.audit(conn, "collector", "opportunity_cards", {"count": made}, now=now)
    return made


def rescore_all(conn: sqlite3.Connection) -> None:
    """Recompute fit for open cards after /interests or /profile changes."""
    profile, interests = repo.get_profile(conn), load_interests(conn)
    for r in repo.open_opportunities_with_text(conn):
        text = f"{r['name']}\n{r['evidence_quote'] or ''}\n{r['raw_title'] or ''}\n{(r['raw_body'] or '')[:3000]}"
        score, reason = score_fit(text, profile=profile, interests=interests)
        repo.set_opportunity_fit(conn, r["id"], score, reason)
