"""Code-only detectors for owner-typed private chat phrases about friends.

Never added to `FlatIntentCall` — only the owner's own words can change rules or ask friends.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class FriendPhrase:
    kind: Literal["ask_ai", "relay", "set_rule"]
    friend_name: str
    text: str = ""
    topic: str = ""
    decision: str = ""
    sharing_note: str = ""
    preview: bool = False


_ASK_AI_RE = re.compile(
    r"^\s*(?:please\s+)?ask\s+([A-Za-z][A-Za-z0-9 _'-]{0,40}?)(?:'s|\u2019s)\s+(?:ai|assistant)\s+(.+)$",
    re.I,
)
_RELAY_RE = re.compile(
    r"^\s*(?:please\s+)?(?:tell|let)\s+([A-Za-z][A-Za-z0-9 _'-]{0,40}?)(?:\s+know)?\s+(?:that\s+)?(.+)$",
    re.I,
)
_STOP_SHARE_RE = re.compile(
    r"^\s*(?:please\s+)?stop\s+sharing\s+(?:my\s+)?([a-z _]+?)\s+with\s+([A-Za-z][A-Za-z0-9 _'-]{0,40}?)\s*[.!?]*\s*$",
    re.I,
)
_ALLOW_COMP_RE = re.compile(
    r"^\s*([A-Za-z][A-Za-z0-9 _'-]{0,40}?)\s+can\s+see\s+(?:which\s+|my\s+)?(competitions?|free\s+times?|plans?|interests?|course\s+deadlines?|courses?|grades?|study\s+plans?|profile|notes?)\b",
    re.I,
)

# Preview / hold-before-send cues (EN + Cantonese/Traditional Chinese)
_PREVIEW_CLAUSE_RE = re.compile(
    r"(?:[\(\[\uFF08]\s*)?"
    r"(?:(?:,\s*|\s*[\-\u2013\u2014;:]\s*|\s+)(?:(?:and|but)\s+)?(?:please\s+)?)?"
    r"(?:"
    r"show\s+me\s+(?:it\s+)?first"
    r"|let\s+me\s+(?:see|look(?:\s+at)?|review|check)(?:\s+it)?\s+first"
    r"|preview(?:\s+it)?(?:\s+first)?"
    r"|(?:just\s+|only\s+)?(?:make|write|prepare|save|as)\s+(?:a\s+)?draft(?:\s+first)?"
    r"|draft(?:\s+it)?(?:\s+first|\s+only)?"
    r"|\u4ffe\u6211\u7747\u5497\u5148"
    r"|\u7b49\u6211\u7747\u4e0b\u5148"
    r"|\u5514\u597d\s*send\s*\u4f4f"
    r"|\u5148\u4ffe\u6211\u7747"
    r")"
    r"(?:\s*before\s+sending)?"
    r"(?:\s*[\)\]\uFF09])?"
    r"\s*[.!?,\u3002\uff0c\uff01\uff1f]*",
    re.I,
)

_TOPIC_MAP = {
    "free time": "free_times",
    "free times": "free_times",
    "competition": "competitions",
    "competitions": "competitions",
    "plan": "plans",
    "plans": "plans",
    "interest": "interests",
    "interests": "interests",
    "course deadline": "course_deadlines",
    "course deadlines": "course_deadlines",
    "course": "courses",
    "courses": "courses",
    "grade": "grades",
    "grades": "grades",
    "study plan": "study_plan",
    "study plans": "study_plan",
    "profile": "profile",
    "note": "notes",
    "notes": "notes",
}


_NOT_FRIEND_NAMES = frozenset({"me", "us", "you", "him", "her", "them", "it", "someone", "everyone", "anyone", "nobody", "something"})


def _strip_preview_cue(text: str) -> tuple[str, bool]:
    """Detect and cleanly strip preview/draft cues so the outgoing message contains only the actual note."""
    raw = (text or "").strip()
    if not raw or not _PREVIEW_CLAUSE_RE.search(raw):
        return raw, False
    cleaned = _PREVIEW_CLAUSE_RE.sub(" ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # Clean dangling trailing separators/conjunctions left after stripping the cue
    cleaned = re.sub(r"(?:[\s,\-\u2013\u2014;:\uFF0C]+(?:and|but)?\s*)+$", "", cleaned, flags=re.I).strip()
    cleaned = re.sub(r"^(?:[\s,\-\u2013\u2014;:\uFF0C]+)", "", cleaned).strip()
    return cleaned or raw, True


def detect_friend_phrase(text: str) -> FriendPhrase | None:
    raw = (text or "").strip()
    m = _STOP_SHARE_RE.match(raw)
    if m:
        topic = _TOPIC_MAP.get(m.group(1).strip().lower())
        if topic:
            return FriendPhrase(kind="set_rule", friend_name=m.group(2).strip(), topic=topic, decision="never")
    m = _ALLOW_COMP_RE.match(raw)
    if m:
        topic = _TOPIC_MAP.get(m.group(2).strip().lower())
        if topic:
            return FriendPhrase(kind="set_rule", friend_name=m.group(1).strip(), topic=topic, decision="share")
    m = _ASK_AI_RE.match(raw)
    if m:
        msg_text, wants_preview = _strip_preview_cue(m.group(2).strip())
        return FriendPhrase(kind="ask_ai", friend_name=m.group(1).strip(), text=msg_text, preview=wants_preview)
    m = _RELAY_RE.match(raw)
    if m:
        name = m.group(1).strip()
        if name.lower() not in _NOT_FRIEND_NAMES:
            msg_text, wants_preview = _strip_preview_cue(m.group(2).strip())
            return FriendPhrase(kind="relay", friend_name=name, text=msg_text, preview=wants_preview)
    return None
