"""What the owner answered when a step waits for a yes: "yes", "no", "other" (a new request) or "unclear".

Only the owner's own words from the talk key or the box are read here. A yes is decided by code alone, and only when the whole
answer is made of words that agree: the local model once read "open Spotify" and "yes and then delete the old one" as a plain
yes. The model only tells the other answers apart; whatever it says, it cannot give a yes. The text of the step is never shown
to it, because that can hold words from a page or an app."""
from __future__ import annotations

import re
from typing import Any

# words that say yes on their own, and words that may stand beside them; anything else in the answer means it is no plain yes
_AGREES = re.compile(r"冇問題|無問題|没问题|可以|批准|同意|繼續|继续|送出|好|係|得|"
                     r"\b(?:yes|yeah|yea|yep|yup|ok|okay|sure|certainly|absolutely|definitely|of course|approved?|agreed?|confirm(?:ed)?|fine|good|"
                     r"great|perfect|correct|no problem|go (?:ahead|on|for it)|do (?:it|that|this)|"
                     r"(?:send|post|share|delete|book|save|submit) (?:it|that|this))\b", re.I | re.A)
_BESIDE = re.compile(r"唔該晒?|多謝晒?|幫我|[呀啊啦喇吧嘅㗎咁就你佢去做晒]|"
                     r"\b(?:please|thanks|thank you|just|you can|you may|that'?s|that is|that looks|looks|sounds|thing|now|then|send)\b", re.I | re.A)
_NO = frozenset("no nope dont cancel stop never nothanks 唔好 唔使 唔得 唔要 取消 停 不要 不用".split())
_MEANS = {"permission given": "unclear", "permission refused": "no", "a different request": "other", "not clear": "unclear"}


def plain_yes(words: str) -> bool:
    if re.search(r"[?？]", words) or not _AGREES.search(words):
        return False
    left = _BESIDE.sub(" ", _AGREES.sub(" ", words))
    return not re.sub(r"[\W_]+", "", left)


def read(words: str, llm: Any = None) -> str:
    said = re.sub(r"[\W_]+", "", words or "").casefold()
    if not said:
        return "unclear"
    if said in _NO:
        return "no"
    if plain_yes(words):
        return "yes"
    ask = getattr(llm, "short_reply", None)
    if not callable(ask):
        return "unclear"
    try:
        choice, sure = ask(step="voice_yes", messages=[{"role": "user", "content": (
            "An assistant asked its owner: \"May I do this step?\" The owner answered:\n"
            f"{words[:400]}\n\nWhat does the answer mean? Choose one: {'; '.join(_MEANS)}.")}])
    except Exception:  # noqa: BLE001 - no model: the owner is asked again
        return "unclear"
    return _MEANS.get(" ".join(choice.casefold().strip(" .").split()), "unclear") if sure >= 0.6 else "unclear"
