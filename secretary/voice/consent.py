"""What the owner answered when a step waits for a yes: "yes", "no", "other" (a new request) or "unclear".

Only the owner's own words from the talk key or the box are read here. The text of the step is never shown to the model,
because it can hold words from a page or an app. Whatever is not surely a yes is not a yes."""
from __future__ import annotations

import re
from typing import Any

SURE = 0.9
_PLAIN = re.compile(r"[\W_]+")
_YES = frozenset("yes yeah yep ok okay approve approved goahead goon doit sendit sure yesplease okgo 好 好呀 好啊 係 係呀 得 可以 批准 "
                 "冇問題 無問題 noproblem 同意 繼續 去啦 做啦 送出 send okgoahead yesgoahead yessendit".split())
_NO = frozenset("no nope dont cancel stop never nothanks 唔好 唔使 唔得 唔要 取消 停 不要 不用".split())
# a yes with one of these in it is a no, a condition or a change: never taken as a yes
_NOT_PLAIN = re.compile(r"\b(?:no|not|don'?t|do not|never|cancel|stop|wait|but|instead|change|unless|if|later|only|except|hold on|which|who|what|why)\b"
                        r"|唔|不|冇|未|咪|停|取消|等|但|改|如果|除咗|邊|乜|咩|點解|遲", re.I)
# the model alone may not give a yes: it once read "open Spotify" as one. A yes also needs a word that says yes
_AGREES = re.compile(r"\b(?:yes|yeah|yep|yup|ok|okay|sure|approved?|fine|agreed?|please do|go (?:ahead|on|for it)|do (?:it|that)|"
                     r"(?:send|post|delete|share|book) (?:it|that)|looks? good|sounds good|all good)\b"
                     r"|好|得|可以|係|同意|批准|繼續", re.I)
_MEANS = {"permission given": "yes", "permission refused": "no", "a different request": "other", "not clear": "unclear"}


def read(words: str, llm: Any = None) -> str:
    said = _PLAIN.sub("", words or "").casefold()
    if said in _YES:
        return "yes"
    if not said:
        return "unclear"
    if said in _NO:
        return "no"
    ask = getattr(llm, "short_reply", None)
    if not callable(ask):
        return "unclear"
    try:
        choice, sure = ask(step="voice_yes", messages=[{"role": "user", "content": (
            "An assistant asked its owner: \"May I do this step?\" The owner answered:\n"
            f"{(words or '')[:400]}\n\nWhat does the answer mean? Choose one: {'; '.join(_MEANS)}.")}])
        if _MEANS.get(" ".join(choice.casefold().strip(" .").split())) == "yes" and len(re.findall(r"[a-z0-9\']+|[\u4e00-\u9fff]", words, re.I)) > 3:
            # "ok, open Spotify" agrees and asks for something else: a longer yes is looked at once more
            more, _ = ask(step="voice_yes", messages=[{"role": "user", "content": (
                "An assistant asked its owner: \"May I do this step?\" The owner answered:\n"
                f"{words[:400]}\n\nDoes the answer also ask for another task? Choose one: only agrees; asks for another task.")}])
            if "only" not in more.casefold():
                return "unclear"
    except Exception:  # noqa: BLE001 - no model: the owner is asked again
        return "unclear"
    got = _MEANS.get(" ".join(choice.casefold().strip(" .").split()), "unclear")
    if got == "yes" and (sure < SURE or len(words) > 80 or _NOT_PLAIN.search(words)
                         or not _AGREES.search(words)):
        return "unclear"
    return got if got == "yes" or sure >= 0.6 else "unclear"
