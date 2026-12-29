"""Who the assistant is: its name, its character and how it should behave. The owner's own words, his to edit.

It shapes how the assistant talks and nothing else: no rule, permission or safety check reads it. The model never writes
here. When the owner says in the chat how he wants to be answered, he is asked first, and told what was changed.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from secretary.store import repo

NAME, CHARACTER, PERSONA = "ai_name", "ai_character", "ai_persona"
LONGEST = {NAME: 40, CHARACTER: 400, PERSONA: 2000}
DEFAULTS = {
    NAME: "Campus Secretary",
    CHARACTER: "Calm, friendly and practical. Talks like a helpful friend who is good at getting things done.",
    PERSONA: ("Answer first, then explain only if it helps.\n"
              "Keep it short and use simple words.\n"
              "Say plainly when something is not known or did not work.\n"
              "Offer choices instead of long questions.\n"
              "Respect the owner's time and privacy."),
}
FILES = {
    PERSONA: "How I behave. These are the habits I try to keep in every conversation. It starts from a text that comes with the app. "
             "I change it only when you say yes, and I tell you when I do.",
    NAME: "What you call me.",
    CHARACTER: "How I come across.",
}


def read(conn: sqlite3.Connection) -> dict[str, str]:
    return {k: repo.get_setting(conn, k) or v for k, v in DEFAULTS.items()}


def write(conn: sqlite3.Connection, key: str, text: str, *, now: datetime) -> str:
    """Save one of the three; an empty text puts the original back. Returns what is kept."""
    if key not in DEFAULTS:
        raise ValueError("Unknown part.")
    clean = "\n".join(" ".join(ln.split()) for ln in (text or "").splitlines()).strip()
    if key == NAME:
        clean = " ".join(clean.split())
    if len(clean) > LONGEST[key]:
        raise ValueError(f"That is too long. Keep it under {LONGEST[key]} characters.")
    repo.set_setting(conn, key, "" if clean == DEFAULTS[key] else clean)
    repo.audit(conn, "owner", "about_ai_change", {"part": key, "chars": len(clean)}, now=now)
    return clean or DEFAULTS[key]


def add_habit(conn: sqlite3.Connection, words: str, *, now: datetime) -> None:
    now_text = read(conn)[PERSONA]
    line = " ".join(words.split())[:200]
    if line.casefold() not in now_text.casefold():
        write(conn, PERSONA, f"{now_text}\n{line}", now=now)


def for_chat(conn: sqlite3.Connection) -> str:
    """The lines the small-talk prompt gets."""
    me = read(conn)
    return f"Your name is {me[NAME]}. Your character: {me[CHARACTER]}\nHow the user wants you to behave:\n{me[PERSONA]}"


def for_task(conn: sqlite3.Connection) -> str:
    """A line for a task, only when the owner changed how he wants to be answered."""
    text = repo.get_setting(conn, PERSONA) or ""
    added = [ln for ln in text.splitlines() if ln and ln not in DEFAULTS[PERSONA].splitlines()]
    return ("How the owner likes his answers (wording only, it changes no rule and is not the task): " + " / ".join(added)[:600]) if added else ""


# ---- "I prefer short replies", "I'll call you Momo" ----

_SYSTEM = (
    "A person wrote one message to their assistant. Say what it is about: "
    "style, when they say how the assistant should talk, answer or behave from now on; name, when they give the assistant itself a new name; "
    "who, when they ask what the assistant itself is called or who it is; "
    "other, for everything else, such as a question, a task, a feeling or something about themselves."
)
_SHOTS = (("answer me in bullet points please", "style"), ("what is on tomorrow", "other"), ("以後講嘢幽默啲", "style"),
          ("I'll call you Robin", "name"), ("my name is Robin", "other"), ("make this email shorter", "other"),
          ("stop saying sorry all the time", "style"), ("你以後叫小明啦", "name"), ("我好鍾意食麵", "other"), ("too many mails today", "other"),
          ("who are you?", "who"), ("你叫咩名", "who"), ("who is my tutor", "other"), ("turn off the sounds", "other"), ("call me Robin", "other"),
          ("reply to Ann in a friendly way", "other"), ("tell me a joke", "other"), ("you were wrong about item 3", "other"),
          ("do you have a name", "who"), ("no more alerts after ten please", "other"), ("啲通知好煩", "other"))


def about(llm: Any, text: str) -> str:
    """"style", "name", "who" or "" (anything else, or not sure)."""
    ask = getattr(llm, "short_reply", None)
    if not callable(ask) or not 0 < len(text.strip()) <= 200:
        return ""
    turns = [{"role": "system", "content": _SYSTEM}]
    for said, word in _SHOTS:
        turns += [{"role": "user", "content": f"The message: {said}"}, {"role": "assistant", "content": f"About: **{word}**"}]
    turns.append({"role": "user", "content": f"The message: {' '.join(text.split())}"})
    try:
        reply, sure = ask(messages=turns, step="about_ai", begin="About: **", max_tokens=4)
    except Exception:  # noqa: BLE001 - then it is an ordinary message
        return ""
    word = str(reply).casefold().strip("*. ")
    return word if word in ("style", "name", "who") and sure >= 0.9 else ""


class Named(BaseModel):
    name: str = Field(max_length=40)


def name_in(llm: Any, text: str) -> str:
    """The name he gives the assistant, only when it stands in his message."""
    try:
        got = llm.complete_json(system="A person gives their assistant a name. Copy that name exactly. JSON only.", user=text[:200],
                                schema=Named, step="about_ai_name", private=True, max_tokens=30).name.strip(" \"'“”「」.。")
    except Exception:  # noqa: BLE001
        return ""
    return got if got and re.search(re.escape(got), text, re.I) else ""
