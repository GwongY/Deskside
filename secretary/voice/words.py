"""What the small boxes say and what is spoken, in English and Cantonese. A short answer is read out loud too; what the
page marks as private (money, health) and the text of a step that waits for a yes are only shown."""
from __future__ import annotations

import re

BOX = {
    "listening": ("Listening... let go when you are done", "聽緊... 講完就放手"),
    "listening_tap": ("Listening... press {button} again when you are done", "聽緊... 講完再撳一下 {button}"),
    "writing": ("Writing it down...", "寫緊低..."),
    "nothing": ("I heard nothing. Is your microphone switched on?", "聽唔到聲，個咪開咗未？"),
    "no_mic": ("I cannot use the microphone. Check it in Windows Settings, Privacy, Microphone.",
               "用唔到個咪，去 Windows 設定、私隱、麥克風睇下。"),
    "locked": ("The app is locked. Unlock it first.", "個 app 鎖咗，解鎖先。"),
    "no_page": ("The app window is not ready yet. Try again in a moment.", "個 app 未準備好，等陣再試。"),
    "not_ready": ("The listening part is not set up. Open Settings, AI, Talking and using apps.", "未裝好聽聲嘅部分，去 Settings 嘅「AI」裝返。"),
    "failed": ("I could not listen just now. Please try again.", "啱啱聽唔到，再試一次。"),
    "unclear": ("I did not catch that. Please say it again.", "聽唔清楚，再講一次。"),
    "cancelled": ("Cancelled", "取消咗"),
    "again": ("Press {button} to cancel", "撳 {button} 取消"),
    "no": ("OK, I did not do it.", "好，冇做到。"),
    "say_yes": ("Say yes or no, or type it below.", "講「好」或者「唔好」，或者喺下面打字。"),
    "say_again": ("Was that a yes? Say yes or no, or type it below.", "即係好定唔好？講多次，或者喺下面打字。"),
    "call_yes": ("May I do this? It is on the screen. Say yes or no.", "可唔可以做呢步？寫咗喺個 mon 度，講好定唔好。"),
    "say_answer": ("Answer by voice, or type below.", "講出嚟答，或者喺下面打字。"),
    "no_answer": ("I got no answer, so I did not do it.", "冇人答，所以我冇做。"),
    "on_screen": ("The answer is on the screen.", "答案喺個 mon 度。"),
    "say_again_call": ("Was that a yes? Say yes or no.", "即係好定唔好？講多次。"),
    "call_quiet": ("The call ended because nobody spoke.", "冇人講嘢，所以收咗線。"),
    "done": ("Done.", "搞掂。"),
    "rest": ("The rest is in the chat.", "其餘嘅喺對話度。"),
    "queued": ("I will do this next.", "做完手頭嗰樣就做呢樣。"),
}
# outcome from the chat page -> (bubble title, spoken sentence)
OUTCOMES = {
    "finished": (("", ""), ("", "")),  # the answer itself
    "question": (("", ""), ("I have a question.", "我有嘢想問你。")),
    "approval": (("May I do this?", "可唔可以做呢步？"), ("May I do this?", "可唔可以做呢步？")),
    "look": (("Please check this one in the app", "呢樣要你喺個 app 睇一睇"), ("Please check this one in the app.", "呢樣要你喺個 app 睇一睇。")),
    "yours": (("The last step is yours", "最後一步要你自己做"), ("The last step is yours.", "最後一步要你自己做。")),
    "failed": (("That did not work", "做唔到"), ("That did not work.", "做唔到。")),
    "stopped": (("Stopped", "停咗"), ("", "")),
}


def is_chinese(text: str) -> bool:
    return bool(re.search(r"[\u3400-\u9fff]", text or ""))


def box(key: str, zh: bool, **values: str) -> str:
    return BOX[key][1 if zh else 0].format(**values)


def plain(reply: str, limit: int = 700) -> str:
    """An answer for the bubble, without its formatting marks. The page puts a longer one in the app as well."""
    text = re.sub(r"\*\*|`|^#+ ", "", reply or "", flags=re.M).strip()
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def aloud(reply: str) -> str:
    """The answer when it is short enough to listen to, else ""."""
    text = plain(reply)
    return text if 0 < len(text) <= 140 and "\n" not in text and "://" not in text else ""


_CALL_S = 320  # characters read out in a call; the whole answer stands in the chat
_BYE = frozenset("bye|bye bye|goodbye|good bye|ok bye|thanks bye|hang up|end the call|end call|拜拜|拜|再見|收線|掛線|收線啦|唔該拜拜|多謝拜拜".split("|"))


def ends_call(text: str) -> bool:
    """The whole sentence says goodbye, or stop."""
    said = " ".join(re.sub(r"[^\w\s]", " ", text or "").casefold().split())
    return said in _BYE or is_stop(text)


def for_call(outcome: str, reply: str, zh: bool, private: bool) -> tuple[str, bool]:
    """What is spoken in a live call: the answer itself, without formatting and links, up to a few sentences."""
    if outcome == "approval":
        return box("call_yes", zh), zh
    if outcome in ("look", "yours", "failed", "stopped") and (outcome != "yours" or not reply):
        return OUTCOMES[outcome][1][1 if zh else 0], zh
    if private:
        return box("on_screen", zh), zh
    lines = []
    for line in plain(reply, 6000).splitlines():
        line = re.sub(r"^\s*(?:[-*\u2022\u00b7]|\d{1,3}[.)])\s+", "", line)
        line = " ".join(re.sub(r"\bhttps?://\S+", "", line).split())
        if line:
            lines.append(line if re.search(r"[.!?:,;。！？：，；]$", line) else line + ("。" if is_chinese(line) else "."))
    text = " ".join(lines)
    if not text:
        return "", zh
    zh = is_chinese(text)
    if len(text) <= _CALL_S:
        return text, zh
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)|[。！？]", text[:_CALL_S])]
    cut = ends[-1] if ends else (text.rfind(" ", 0, _CALL_S) if " " in text[60:_CALL_S] else _CALL_S)
    return f"{text[:cut].strip()} {box('rest', zh)}", zh


def is_stop(text: str) -> bool:
    """The whole sentence is a stop order (the same words as on Discord)."""
    from secretary.bot.natural import is_stop_word

    t = (text or "").strip(" .!?,。！？，")
    return is_stop_word(t) or is_stop_word(t.rstrip("呀啊啦喇吖"))
