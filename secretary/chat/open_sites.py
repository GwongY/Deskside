"""Bounded navigation shortcuts: consume the whole request or leave it to normal chat."""
from __future__ import annotations

import re

from secretary.chat.intents import OpenSitesIntent


_START = re.compile(
    r"^(?:(?:can|could|would) you |please |just |kindly |幫我|請|麻煩你)*"
    r"(?:open(?: up)? |pull up |bring up |launch |go to |take me to |pop open |"
    r"get me (?:to )?|show me |打開|開埋|開啟|開)\s*"
    r"(?:(?:both|my|the|these|two|2|sites?|websites?|tabs?)\s+|[:：]\s*)*", re.I)
_END = re.compile(
    r"(?:\s+(?:please|for me|too|as well|also|again|together|side by side|"
    r"(?:each )?(?:in |on )?(?:a |their own |two |2 )?(?:new|separate|different|own|another) tabs?|"
    r"without (?:closing|replacing|overwriting) (?:the )?(?:current|other) tab)|唔該|都開|都打開|都開埋|分開開)+$", re.I)
_SEP = re.compile(r"\s*(?:,\s*(?:and\s+)?|、|，|&|\+|/|同埋|同|和|及|\band\b|\bthen\b)\s*", re.I)


def parse(text: str, names: list[str], previous: tuple[str, ...] = (),
          courses: tuple[str, ...] = ()) -> OpenSitesIntent | None:
    raw = " ".join(text.split()).strip(" .!?。！？")
    if not raw or len(raw) > 300:
        return None
    lang = "zh-HK" if re.search(r"[\u4e00-\u9fff]", raw) else "en"
    lookup = {name.casefold(): name for name in names}
    keep = re.fullmatch(r"(?:leave|keep) (.+?) (?:where it is|open|alone|as is)[, ]+(?:and )?(.+)", raw, re.I)
    if keep and keep[1].casefold() in lookup:
        raw = keep[2]
    correction = re.fullmatch(
        r"(?:don't|do not|don’t) open (.+?) in (?:the )?current (.+?) (?:site|tab)"
        r"(?:[,; ]+you (?:overwrite|overwrote|replaced) (.+))?", raw, re.I)
    if correction and correction[2].casefold() in lookup and correction[1].casefold() in lookup:
        raw = "open " + correction[1]
    start = _START.match(raw)
    body = raw[start.end():] if start else raw
    body = _END.sub("", body).strip(" ,:：")
    if start and body.casefold() in {"course sites", "course portals", "learning platforms", "lms", "課程網站"}:
        if len(courses) != 2 or not re.search(r"\b(?:both|two|2)\b|兩", raw, re.I):
            return None
        selected = list(courses)
    elif previous and raw.casefold() in {"retry", "try again", "open them again", "再試", "再開"}:
        selected = list(previous)
    elif previous and body.casefold() in {"the other one", "the other", "另一個"}:
        selected = [name for name in courses if name not in previous]
        if not set(previous).intersection(courses):
            return None
        if len(selected) != 1:
            return None
    else:
        parts = _SEP.split(body)
        if not start and not previous and not re.search(r" too$| as well$|都開|都打開", raw, re.I):
            return None
        if not start and body == raw and len(parts) > 1:
            return None
        selected = []
        for part in parts:
            key = re.sub(r"^(?:open |also |and |the |my |埋)", "", part, flags=re.I).strip().casefold()
            if key not in lookup:
                return None
            if lookup[key] not in selected:
                selected.append(lookup[key])
    if not 1 <= len(selected) <= 8 or any(name not in names for name in selected):
        return None
    return OpenSitesIntent(names=selected, reply_language=lang)
