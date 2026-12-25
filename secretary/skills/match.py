"""Pure matching logic to pick at most one enabled skill for a request.

No model call, no database. Ignores common words. Uses a skill without a name only on a
clear, single match.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

_COMMON_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "could", "do", "does",
    "for", "from", "get", "give", "have", "help", "how", "i", "in", "is", "it", "list",
    "me", "my", "of", "on", "or", "please", "read", "run", "show", "skill", "skills",
    "steps", "summary", "task", "tell", "that", "the", "then", "this", "to", "use",
    "using", "want", "what", "when", "with", "would", "you", "your",
})

_EXPLICIT_USE_EN_RE = re.compile(
    r"\b(?:use|run|apply|follow)\s+(?:the\s+|my\s+)?(?P<name>[a-z0-9][a-z0-9 \-]{0,62}?)\s+skill\b",
    re.I,
)
_EXPLICIT_USE_EN_AFTER_RE = re.compile(
    r"\b(?:use|run|apply|follow)\s+(?:the\s+|my\s+)?skill\s+[\"'\u201c\u201d]?(?P<name>[a-z0-9][a-z0-9 \-]{0,62}?)[\"'\u201c\u201d]?(?:\s+(?:for|to|on|please|now)\b|[.,!?;:]|\Z)",
    re.I,
)
_EXPLICIT_USE_ZH_RE = re.compile(
    r"(?:\u7528|\u4f7f\u7528|\u8ddf|\u7167)\s*(?:[\u500b\u5010\u5462\u6211\u5605\u7684\s]*)?(?P<name>[a-z0-9][a-z0-9 \-]{0,62}?)\s*(?:skill|\u6280\u80fd)",
    re.I,
)


@dataclass(frozen=True)
class MatchResult:
    skill: dict[str, Any] | None = None
    ambiguous: tuple[dict[str, Any], ...] = ()
    explicit: bool = False
    requested_name: str = ""


def extract_requested_skill_name(text: str) -> str | None:
    """Return the skill name explicitly asked for in English/Cantonese/Mandarin, or None."""
    raw = (text or "").strip()
    for pat in (_EXPLICIT_USE_EN_RE, _EXPLICIT_USE_EN_AFTER_RE, _EXPLICIT_USE_ZH_RE):
        m = pat.search(raw)
        if m:
            name = " ".join(m.group("name").strip().lower().split())
            if name and name not in ("a", "an", "the", "my", "this", "that", "one"):
                return name
    return None


def _norm_slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").strip().lower()).strip("-")


def _keywords(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{2,}", (text or "").lower())
    return {w for w in words if w not in _COMMON_WORDS}


def match_skill_by_name(request: str, enabled_skills: Sequence[dict[str, Any]]) -> MatchResult:
    """Match an enabled skill only by its saved name phrase (never description alone).

    Matches when either:
    - the full normalized name phrase appears as a word-bounded phrase in `request`
      (e.g. "friday-check" matches "Do my Friday check."), or
    - the skill name has at least 2 non-common keywords and all appear in `request`.
    Single-word overlap and description keywords are intentionally excluded so ordinary
    requests like "What did you do on Friday?" are never hijacked.
    """
    skills = [s for s in enabled_skills if s.get("enabled", 1)]
    if not skills:
        return MatchResult()
    raw = re.sub(r"[^\w\s-]+", " ", (request or "").lower()).strip()
    if not raw:
        return MatchResult()
    req_kw = _keywords(raw)
    matched: list[dict[str, Any]] = []
    for s in skills:
        slug = _norm_slug(str(s.get("name") or ""))
        if not slug:
            continue
        parts = [re.escape(p) for p in slug.split("-") if p]
        if not parts:
            continue
        phrase_re = re.compile(r"\b" + r"[\s\-]+".join(parts) + r"\b", re.I)
        if phrase_re.search(raw):
            matched.append(s)
            continue
        name_kw = _keywords(slug.replace("-", " "))
        if len(name_kw) >= 2 and name_kw <= req_kw:
            matched.append(s)
    if len(matched) == 1:
        return MatchResult(skill=matched[0], requested_name=str(matched[0].get("name") or ""))
    if len(matched) > 1:
        return MatchResult(ambiguous=tuple(matched))
    return MatchResult()


def match_skill(request: str, enabled_skills: Sequence[dict[str, Any]]) -> MatchResult:
    """Pick at most one enabled skill for `request`.

    1. Explicit name ("use the X skill"): exact slug match first, then substring/token match.
       If two or more fit, returns them in `ambiguous` so the caller asks which one.
    2. Without a name: compares request keywords against each enabled skill's name + description.
       Returns a skill only on a clear, single match (score >= 2, or >= 1 unique keyword from name).
    """
    skills = [s for s in enabled_skills if s.get("enabled", 1)]
    if not skills:
        return MatchResult()

    req_name = extract_requested_skill_name(request)
    if req_name:
        want_slug = _norm_slug(req_name)
        exact = [s for s in skills if _norm_slug(str(s.get("name") or "")) == want_slug]
        if len(exact) == 1:
            return MatchResult(skill=exact[0], explicit=True, requested_name=req_name)
        if len(exact) > 1:
            return MatchResult(ambiguous=tuple(exact), explicit=True, requested_name=req_name)
        partial = [
            s for s in skills
            if want_slug and (
                want_slug in _norm_slug(str(s.get("name") or ""))
                or _norm_slug(str(s.get("name") or "")) in want_slug
            )
        ]
        if len(partial) == 1:
            return MatchResult(skill=partial[0], explicit=True, requested_name=req_name)
        if len(partial) > 1:
            return MatchResult(ambiguous=tuple(partial), explicit=True, requested_name=req_name)
        # Try keyword overlap on explicit name
        want_kw = _keywords(req_name)
        if want_kw:
            by_kw = [s for s in skills if want_kw <= _keywords(str(s.get("name") or "").replace("-", " "))]
            if len(by_kw) == 1:
                return MatchResult(skill=by_kw[0], explicit=True, requested_name=req_name)
            if len(by_kw) > 1:
                return MatchResult(ambiguous=tuple(by_kw), explicit=True, requested_name=req_name)
        return MatchResult(explicit=True, requested_name=req_name)

    req_kw = _keywords(request)
    if not req_kw:
        return MatchResult()

    scored: list[tuple[int, dict[str, Any]]] = []
    for s in skills:
        name_kw = _keywords(str(s.get("name") or "").replace("-", " "))
        desc_kw = _keywords(str(s.get("description") or ""))
        name_hits = len(req_kw & name_kw)
        desc_hits = len(req_kw & desc_kw)
        total = name_hits * 2 + desc_hits
        # Require a meaningful overlap: at least one name keyword or two description keywords
        if (name_hits >= 1 and total >= 2) or desc_hits >= 2:
            scored.append((total, s))

    if not scored:
        return MatchResult()
    scored.sort(key=lambda x: x[0], reverse=True)
    if len(scored) == 1:
        return MatchResult(skill=scored[0][1])
    if scored[0][0] > scored[1][0]:
        return MatchResult(skill=scored[0][1])
    return MatchResult()
