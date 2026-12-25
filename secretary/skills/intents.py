"""Code-only detectors for owner-typed skill requests (EN / Cantonese / Mandarin).

Never included in the model's intent router schema: only the owner's own typed words
can create, list, toggle, or remove a skill.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class SkillCommand:
    kind: Literal["create", "edit", "list", "toggle", "remove"]
    name: str = ""
    enabled: bool = True
    reply_language: Literal["en", "zh-HK"] = "en"


_ZH_RE = re.compile(r"[\u3400-\u9fff]")

# Create: "make a skill: ...", "create a skill ...", "save a skill ...", "整個 skill", "幫我寫個 skill", "建立技能"
_CREATE_EN_RE = re.compile(
    r"^\s*(?:please\s+)?(?:make|create|save|write|build)\s+(?:a\s+|me\s+a\s+)?(?:new\s+)?skill(?:\s*[:,\-]\s*\S|\s+(?:for|that|when|to|called|named)\b|\s+\w+)",
    re.I,
)
_CREATE_ZH_RE = re.compile(
    r"(?:\u5e6b\u6211\s*)?(?:\u6574|\u5efa\u7acb|\u5beb|\u5132\u5b58|\u4fdd\u5b58|\u505a)\s*(?:\u500b|\u4e00\u500b|\u4e00\u4e2a|\u5462\u500b)?\s*(?:skill|\u6280\u80fd)(?:\s*[:\uff1a,\uff0c\-]|\s|$)",
    re.I,
)

# Negative guards for profile skills / questions about skills
_NOT_SKILL_CMD_RE = re.compile(
    r"\b(?:add|put|append|update|set)\b.{0,40}\b(?:to|in|on|under)\s+my\s+skills?\b"
    r"|\bwhat\s+skills?\s+(?:does|do|should|would|is|are)\b"
    r"|\bskills?\s+(?:needed|required|for\s+this\s+job|list\s+on\s+my\s+profile)\b"
    r"|\bmy\s+profile\s+skills?\b"
    r"|\bprofile\b.{0,20}\bskills?\b",
    re.I,
)

# List: "show my skills", "list my skills", "what skills do I have", "睇下我有咩 skill", "列出技能"
_LIST_EN_RE = re.compile(
    r"^\s*(?:please\s+)?(?:show|list|view|display)\s+(?:me\s+)?(?:all\s+)?(?:my\s+|saved\s+)?skills?\s*[.!?]*\s*$"
    r"|^\s*what\s+skills?\s+do\s+(?:i|you)\s+have(?:\s+saved)?\s*[.?]*\s*$",
    re.I,
)
_LIST_ZH_RE = re.compile(
    r"(?:\u7747\u4e0b|\u7747|\u986f\u793a|\u5217\u51fa|\u67e5\u770b).{0,10}(?:\u6211\u6709\u54a9|\u6211\u6709\u4e5c|\u6211\u5605|\u6211\u7684|\u5df2\u5132\u5b58|\u5168\u90e8)?\s*(?:skill|\u6280\u80fd)",
    re.I,
)

# Toggle: "turn off skill X", "turn on skill X", "disable skill X", "enable skill X", "關咗 skill X", "開返 skill X"
_TOGGLE_OFF_EN_RE = re.compile(
    r"^\s*(?:please\s+)?(?:turn\s+off|switch\s+off|disable|pause)\s+(?:the\s+|my\s+)?skill\s+[\"'\u201c\u201d]?([a-z0-9][a-z0-9 \-]{0,62}?)[\"'\u201d']?\s*[.!?]*\s*$",
    re.I,
)
_TOGGLE_ON_EN_RE = re.compile(
    r"^\s*(?:please\s+)?(?:turn\s+on|switch\s+on|enable|resume)\s+(?:the\s+|my\s+)?skill\s+[\"'\u201c\u201d]?([a-z0-9][a-z0-9 \-]{0,62}?)[\"'\u201d']?\s*[.!?]*\s*$",
    re.I,
)
_TOGGLE_OFF_ZH_RE = re.compile(
    r"(?:\u95dc\u5497|\u95dc\u9589|\u95dc\u6389|\u505c\u7528|\u7981\u7528)\s*(?:skill|\u6280\u80fd)\s*([a-z0-9][a-z0-9 \-]{0,62}?)\s*[\u3002\uff01!\uff1f?]*\s*$",
    re.I,
)
_TOGGLE_ON_ZH_RE = re.compile(
    r"(?:\u958b\u8fd4|\u958b\u555f|\u958b\u56de|\u555f\u7528)\s*(?:skill|\u6280\u80fd)\s*([a-z0-9][a-z0-9 \-]{0,62}?)\s*[\u3002\uff01!\uff1f?]*\s*$",
    re.I,
)

# Edit: "edit my Friday check skill: ...", "update skill friday-check ...", "改我個 friday-check skill：..."
_EDIT_EN_RE = re.compile(
    r"^\s*(?:please\s+)?(?:edit|update|change|modify)\s+(?:the\s+|my\s+)?(?P<name>[a-z0-9][a-z0-9 \-]{0,62}?)\s+skill(?:\s*[:,\-]|\s|$)"
    r"|^\s*(?:please\s+)?(?:edit|update|change|modify)\s+(?:the\s+|my\s+)?skill\s+[\"'\u201c\u201d]?(?P<name2>[a-z0-9][a-z0-9 \-]{0,62}?)[\"'\u201d']?(?:\s*[:,\-]|\s|$)",
    re.I,
)
_EDIT_ZH_RE = re.compile(
    r"(?:\u6539|\u4fee\u6539|\u66f4\u65b0)\s*(?:[\u6211\u500b\u5010\u5462\u7684\s]*)?(?P<name>[a-z0-9][a-z0-9 \-]{0,62}?)\s*(?:skill|\u6280\u80fd)(?:\s*[:\uff1a,\uff0c\-]|\s|$)",
    re.I,
)

# Remove: "remove skill X", "delete skill X", "移除 skill X", "刪除 skill X"
_REMOVE_EN_RE = re.compile(
    r"^\s*(?:please\s+)?(?:remove|delete|forget)\s+(?:the\s+|my\s+)?skill\s+[\"'\u201c\u201d]?([a-z0-9][a-z0-9 \-]{0,62}?)[\"'\u201d']?\s*[.!?]*\s*$",
    re.I,
)
_REMOVE_ZH_RE = re.compile(
    r"(?:\u79fb\u9664|\u522a\u9664|\u5220\u9664|\u522a\u5497|\u5fd8\u8a18)\s*(?:skill|\u6280\u80fd)\s*([a-z0-9][a-z0-9 \-]{0,62}?)\s*[\u3002\uff01!\uff1f?]*\s*$",
    re.I,
)


def detect_skill_command(text: str) -> SkillCommand | None:
    """Detect an owner-typed skill create/list/toggle/remove request by code."""
    raw = (text or "").strip()
    if not raw:
        return None
    lang: Literal["en", "zh-HK"] = "zh-HK" if _ZH_RE.search(raw) else "en"

    # Check explicit list commands before _NOT_SKILL_CMD_RE so "What skills do you/I have?"
    # routes to skills rather than general capabilities, while job/profile questions stay None.
    if _LIST_EN_RE.match(raw) or _LIST_ZH_RE.search(raw):
        return SkillCommand(kind="list", reply_language=lang)

    if _NOT_SKILL_CMD_RE.search(raw):
        return None

    for pat in (_TOGGLE_OFF_EN_RE, _TOGGLE_OFF_ZH_RE):
        m = pat.search(raw)
        if m:
            return SkillCommand(kind="toggle", name=m.group(1).strip(), enabled=False, reply_language=lang)

    for pat in (_TOGGLE_ON_EN_RE, _TOGGLE_ON_ZH_RE):
        m = pat.search(raw)
        if m:
            return SkillCommand(kind="toggle", name=m.group(1).strip(), enabled=True, reply_language=lang)

    for pat in (_REMOVE_EN_RE, _REMOVE_ZH_RE):
        m = pat.search(raw)
        if m:
            return SkillCommand(kind="remove", name=m.group(1).strip(), reply_language=lang)

    for pat in (_EDIT_EN_RE, _EDIT_ZH_RE):
        m = pat.search(raw)
        if m:
            nm = (m.group("name") or (m.group("name2") if "name2" in m.groupdict() else "") or "").strip()
            if nm and nm.lower() not in ("a", "an", "the", "my", "this", "that"):
                return SkillCommand(kind="edit", name=nm, reply_language=lang)

    if _CREATE_EN_RE.search(raw) or _CREATE_ZH_RE.search(raw):
        return SkillCommand(kind="create", reply_language=lang)

    return None
