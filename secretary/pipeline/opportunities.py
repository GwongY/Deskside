"""Turn extracted `opportunity` items into opportunity cards with a simple, explainable fit score.

No LLM: the score is keep-list and profile word overlap, so it is fast, repeatable and easy to
explain on a card. The link on a card is only "a link found in the mail", never treated as an
official page: mail is untrusted and could carry a phishing link.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime

from secretary.domain import Opportunity
from secretary.prefs import Interests, first_match, load_interests
from secretary.store import repo

_URL = re.compile(r"https?://[^\s<>()\"'\]]+", re.IGNORECASE)
_PROFILE_WORD = re.compile(r"[a-z][a-z+#]{3,}|[一-鿿]{2,}")  # English words of 4+ letters, Chinese 2+
_PROFILE_STOP = frozenset({"year", "student", "students", "university", "full", "time", "full-time",
                           "polyu", "bachelor", "degree", "programme", "program"})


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
