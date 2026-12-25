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


_ASK_AI_RE = re.compile(
    r"^\s*(?:please\s+)?ask\s+([A-Za-z][A-Za-z0-9 _'-]{0,40}?)(?:'s|\u2019s)\s+(?:ai|assistant)\s+(.+)$",
    re.I,
)
_RELAY_RE = re.compile(
    r"^\s*(?:please\s+)?tell\s+([A-Za-z][A-Za-z0-9 _'-]{0,40}?)\s+(?:that\s+)?(.+)$",
    re.I,
)
_STOP_SHARE_RE = re.compile(
    r"^\s*(?:please\s+)?stop\s+sharing\s+(?:my\s+)?([a-z _]+?)\s+with\s+([A-Za-z][A-Za-z0-9 _'-]{0,40}?)\s*[.!?]*\s*$",
    re.I,
)
_ALLOW_COMP_RE = re.compile(
    r"^\s*([A-Za-z][A-Za-z0-9 _'-]{0,40}?)\s+can\s+see\s+(?:which\s+|my\s+)?(competitions?|free\s+times?|plans?|interests?|course\s+deadlines?)\b",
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
}


_NOT_FRIEND_NAMES = frozenset({"me", "us", "you", "him", "her", "them", "it", "someone", "everyone", "anyone", "nobody", "something"})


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
        return FriendPhrase(kind="ask_ai", friend_name=m.group(1).strip(), text=m.group(2).strip())
    m = _RELAY_RE.match(raw)
    if m:
        name = m.group(1).strip()
        if name.lower() not in _NOT_FRIEND_NAMES:
            return FriendPhrase(kind="relay", friend_name=name, text=m.group(2).strip())
    return None
