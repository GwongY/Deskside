"""What the small box says and what is spoken, in English and Cantonese. Fixed sentences only: nothing private is ever
read out loud."""
from __future__ import annotations

import re

BUTTONS = {"right ctrl": 0xA3, "right alt": 0xA5, "f8": 0x77, "f9": 0x78}
BUTTON_NAMES = {"right ctrl": "Right Ctrl", "right alt": "Right Alt", "f8": "F8", "f9": "F9"}

BOX = {
    "listening": ("Listening... let go when you are done", "聽緊... 講完就放手"),
    "writing": ("Writing it down...", "寫緊低..."),
    "nothing": ("I heard nothing. Is your microphone switched on?", "聽唔到聲，個咪開咗未？"),
    "no_mic": ("I cannot use the microphone. Check it in Windows Settings, Privacy, Microphone.",
               "用唔到個咪，去 Windows 設定、私隱、麥克風睇下。"),
    "locked": ("The app is locked. Unlock it first.", "個 app 鎖咗，解鎖先。"),
    "no_page": ("The app window is not ready yet. Try again in a moment.", "個 app 未準備好，等陣再試。"),
    "not_ready": ("The listening part is not set up. Open Settings, Talk to the AI.", "未裝好聽聲嘅部分，去設定、同 AI 講嘢。"),
    "failed": ("I could not listen just now. Please try again.", "啱啱聽唔到，再試一次。"),
    "cancelled": ("Cancelled", "取消咗"),
    "again": ("Press {button} to cancel", "撳 {button} 取消"),
    "working": ("On it. You can go on with your work.", "做緊，你繼續做你嘅嘢。"),
    "queued": ("I will do this next.", "做完手頭嗰樣就做呢樣。"),
}
# outcome from the chat page -> (box title, spoken sentence)
OUTCOMES = {
    "finished": (("Finished", "做完喇"), ("Finished.", "做完喇。")),
    "approval": (("I need your yes in the app", "要你喺個 app 撳個掣"), ("I need your yes.", "要你撳個掣。")),
    "yours": (("The last step is yours", "最後一步要你自己做"), ("The last step is yours.", "最後一步要你自己做。")),
    "failed": (("That did not work", "做唔到"), ("That did not work.", "做唔到。")),
    "stopped": (("Stopped", "停咗"), ("Stopped.", "停咗。")),
}


def is_chinese(text: str) -> bool:
    return bool(re.search(r"[\u3400-\u9fff]", text or ""))


def box(key: str, zh: bool, **values: str) -> str:
    return BOX[key][1 if zh else 0].format(**values)


def short(reply: str, limit: int = 180) -> str:
    """The first lines of the chat's answer for the box, without its formatting marks."""
    text = " ".join(re.sub(r"[*_`#]+", "", reply or "").split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def is_stop(text: str) -> bool:
    """The whole sentence is a stop order (the same words as on Discord)."""
    from secretary.bot.natural import is_stop_word

    t = (text or "").strip(" .!?,。！？，")
    return is_stop_word(t) or is_stop_word(t.rstrip("呀啊啦喇吖"))
