"""A chat message about a Windows app: hand it to the agent, or say how to allow the app first.

The apps are the ones the owner added by name (`collectors/desktop/policy.py`). Reading "open Gemini" here takes no model,
and nothing is opened here: a task goes to the agent loop and its gate, a new app ends on the signed settings card."""
from __future__ import annotations

import os
import re
from typing import Any

from secretary.collectors.desktop import start_apps
from secretary.collectors.desktop.policy import ALLOWED_APP_IDS, is_app_name_allowed, is_process_allowed, names_app, words_about_the_task

_OPEN_RE = re.compile(
    r"^\W*(?:(?:please|can you|could you|hey|唔該|請|幫我)\W+)*(?:open(?: up)?|launch|start|use|bring up|開啟|打開|開|用)\s*"
    r"(?:the |my )?(?P<app>[^\n,.;:，。；：]{2,40}?)(?:\s+app)?"
    r"(?=\s*(?:$|[\n,.;:!?，。；：！？]|\band\b|\bthen\b|\bto\b|for me\b|please\b|唔該))", re.I)
_ALLOW_RE = re.compile(
    r"^\W*(?:please\s+)?(?:(?:allow|add)\s+(?:the\s+)?(?P<a>[\w+ \-]{2,40}?)\s+(?:app\b(?:\s+to\s+(?:my\s+|the\s+)?allowed\s+(?:desktop\s+)?apps)?"
    r"|to\s+(?:my\s+|the\s+)?allowed\s+(?:desktop\s+)?apps)|(?:允許|准許|加入)\s*(?P<b>[\w+ \-]{2,40}?)\s*(?:程式|應用程式|app))\W*$", re.I)


def _current(settings: Any) -> list[str]:
    raw = str(getattr(settings, "desktop_allowed_apps", "") or "")
    return [a for a in (" ".join(p.casefold().split()) for p in raw.split(",")) if a and a not in ("off", "none")]


def added_app_named(text: str, settings: Any) -> str:
    """The first added app this message names outside its pasted text, or ""."""
    said = words_about_the_task(text)
    named = [a for a in _current(settings) if a not in ALLOWED_APP_IDS and names_app(a, said)]
    return named[0] if named else ""


def list_with(text: str, settings: Any) -> str | None:
    """"allow the Gemini app": the new value of the allowed-apps setting, from the owner's own words."""
    m = _ALLOW_RE.match(text or "")
    app = " ".join((m["a"] or m["b"] or "").casefold().split()) if m else ""
    return ",".join(dict.fromkeys([*_current(settings), app])) if app else None


def place_to_write(text: str, settings: Any) -> str:
    """"write a list in Notepad": the list of allowed apps with that one added, when it is an ordinary app on this PC. The caller
    knows that a text is to be written: "in Photos" alone is no wish to open Photos."""
    said, found = words_about_the_task(text or ""), []
    for name, _id in start_apps.installed_apps() if os.name == "nt" else ():
        if len(name) > 2 and is_app_name_allowed(name)[0] and name.casefold() not in ALLOWED_APP_IDS and re.search(
                r"(?:\b(?:in|into|on|using|with)\s+(?:the\s+|my\s+)?|喺|用|入)\s*" + re.escape(name) + r"(?![A-Za-z0-9])", said, re.I):
            found.append(name)
    if not found:
        return ""
    app = " ".join(max(found, key=len).casefold().split())
    return "" if app in _current(settings) else ",".join([*_current(settings), app])


def how_to_allow(text: str, settings: Any, zh: bool) -> tuple[str, str] | None:
    """"open Gemini", "use my Flash Deck to ..." while that app is on this PC but may not be used yet: what to tell the owner,
    or, when only the app itself is missing from the list, the new list for the signed settings card."""
    m = _OPEN_RE.match(words_about_the_task(text or ""))
    if m is None or os.name != "nt":
        return None
    app = " ".join(m["app"].split())
    found = start_apps.find_app(app, start_apps.installed_apps())
    if app.casefold() in ALLOWED_APP_IDS:
        return None
    if found is None and is_app_name_allowed(app)[0] and any(
            is_process_allowed(p, title=t, allowed_apps=(app.casefold(),))[0] for p, t in start_apps.open_windows()):
        found = (app, "")  # not in the Start menu, but its window is open
    if found is None:
        return None
    if not is_app_name_allowed(found[0])[0] or not is_app_name_allowed(app)[0]:
        return "say", (f"我唔會開 {found[0]}：設定、終端機、瀏覽器、密碼同理財程式要你自己開。" if zh else
                f"I don't open {found[0]}. Settings, terminals, browsers, password and money apps stay yours to open.")
    if getattr(settings, "desktop_control_enabled", False):
        if app.casefold() in _current(settings):
            return None
        return "allow", ",".join(dict.fromkeys([*_current(settings), app.casefold()]))
    if zh:
        return "say", f"{found[0]} 喺呢部電腦有裝。去設定開咗「Talk to the AI」，再叫我一次，之後唔使逐個 app 准。"
    return "say", (f"{found[0]} is on this PC. Turn on \"Talk to the AI\" in Settings and ask me again. "
                   "After that I can use your apps without asking about each one.")
