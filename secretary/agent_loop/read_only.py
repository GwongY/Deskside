"""The owner's own "just look, don't change anything": the task then reads only, and code keeps it so.

Read from the owner's words, never from a page or the model. It only ever takes steps away: a step that would change
something is not even offered as a card. Missing the wording is safe, because such a step still needs its card.
"""
from __future__ import annotations

import re

_READ_ONLY_RE = re.compile(
    r"\b(?:do\s*n[o'\u2019]?t|do\s+not|never|without)\s+(?:actually\s+|you\s+)?"
    r"(?:chang(?:e|ing)|touch(?:ing)?|edit(?:ing)?|modify(?:ing)?|alter(?:ing)?|do(?:ing)?|click(?:ing)?|press(?:ing)?|"
    r"updat(?:e|ing))\s+(?:or\s+\w+\s+)?(?:anything|any\s+of\s+(?:it|them)|a\s+thing)\b"
    r"|\bread[\s-]?only\b|\b(?:just|only)\s+(?:look|read|browse|have\s+a\s+look)\b|\blook\s*,?\s+(?:but\s+)?don['\u2019]?t\s+touch\b"
    r"|(?:\u5514\u597d|\u5514\u8981|\u4e0d\u8981|\u4e0d\u7528|\u5225|\u522b|\u5514\u4f7f)(?:\u6539\u52d5|\u66f4\u6539|\u6539|\u6414|\u90c1|\u64cd\u4f5c)(?:\u4efb\u4f55|\u5622|\u6771\u897f|\u4e1c\u897f)?"
    r"|\u53ea(?:\u7747|\u770b|\u8b80|\u8bfb)|\u7747\u4e0b\u5c31\u597d",
    re.I)
_EXCEPT_RE = re.compile(r"\b(?:except|unless|other\s+than|apart\s+from|but\s+(?:do|you\s+can|please))\b|\u9664\u5497|\u9664\u4e86", re.I)


_PREVIEW_FIRST_RE = re.compile(
    r"\b(?:show|let\s+me\s+(?:see|check|review)|preview)\s+(?:me\s+)?(?:it\s+|them\s+|that\s+|those\s+|everything\s+)?first\b"
    r"|\bpreview\s+(?:only|before\s+(?:you\s+)?(?:add|set|create|write|save|schedule|export|change|do)\w*)\b"
    r"|\bbefore\s+(?:you\s+)?(?:actually\s+)?(?:add|set\s+up|create|write|save|schedule|export|change|make)\w*\b.{0,30}\b(?:show|preview|ask|confirm|check\s+with)\s+me\b"
    r"|\bask\s+(?:me\s+)?(?:first|before)\b"
    r"|先(?:畀|給)我睇|睇(?:下|過)先|先確認",
    re.I,
)


def wants_read_only(text: str) -> bool:
    m = _READ_ONLY_RE.search(text or "")
    return m is not None and not _EXCEPT_RE.match((text or "")[m.end():].lstrip(" ,;-\u2014"))


def wants_preview_first(text: str) -> bool:
    """True when the owner asked to see a preview before anything is written or changed."""
    return _PREVIEW_FIRST_RE.search(text or "") is not None
