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


# "send hi to Gemini", "喺 WhatsApp 覆 Ben": the words that go before the app a task is for ("an email from Spotify" is none)
_FOR = r"\b(?:in|into|on|to|with|using|via|through|use|open)\s+(?:the\s+|my\s+)?"
_FOR_ZH = r"(?:喺|在|用|去|俾|畀|同|開|入|叫)\s*(?:個\s*)?"
_SOME_APP_RE = re.compile(_FOR + r"(?P<app>[\w+][\w+\-]*(?:\s+[\w+\-]+){0,3}?)\s+app\b", re.I)
# Windows apps whose names are everyday words that mean this app's own parts or things: only with "app" behind them
_PLAIN_WORDS = frozenset({"calendar", "mail", "clock", "photos", "maps", "weather", "news", "people", "files", "camera", "steps recorder",
                          "vortex", "run", "uninstall", "services", "access", "word", "paint"})


def app_for_the_task(text: str) -> str:
    """The app on this PC that a request is for, though it does not begin with "open ...", or ""."""
    said = words_about_the_task(text or "")
    if os.name != "nt" or not re.search(rf"{_FOR}|{_FOR_ZH}", said, re.I):
        return ""
    folded = said.casefold()
    known = {" ".join(n.split()) for n, _ in start_apps.installed_apps()}
    # A Start menu can have hundreds of entries. Only build patterns for names actually present.
    for name in sorted(known, key=lambda n: (-len(n), n)):
        if not name or name.casefold() not in folded or not is_app_name_allowed(name)[0]:
            continue
        end = r"(?:\s+app\b|\s*(?:程式|app))" if name.casefold() in _PLAIN_WORDS else r"(?![A-Za-z0-9_'’])"  # "喺Notepad寫"
        if re.search(rf"(?:{_FOR}|{_FOR_ZH}){re.escape(name)}{end}", said, re.I):
            return name
    m = _SOME_APP_RE.search(said)  # an app the owner built may only have a window
    return " ".join(m["app"].split()) if m else ""


def how_to_allow(text: str, settings: Any, zh: bool, *, anywhere: bool = False) -> tuple[str, str] | None:
    """"open Gemini", "use my Flash Deck to ..." while that app is on this PC but may not be used yet: what to tell the owner,
    or, when only the app itself is missing from the list, the new list for the signed settings card. `anywhere`: the app may
    be named later in the request ("send hi to Gemini")."""
    m = _OPEN_RE.match(words_about_the_task(text or ""))
    if os.name != "nt":
        return None
    app = " ".join(m["app"].split()) if m else app_for_the_task(text) if anywhere else ""
    if not app:
        return None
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
        return "say", f"{found[0]} 喺呢部電腦有裝。去 Settings 嘅「AI」撳「Turn on talking」，再叫我一次，之後唔使逐個 app 准。"
    return "say", (f"{found[0]} is on this PC. Open Settings, AI, press \"Turn on talking\" and ask me again. "
                   "After that I can use your apps without asking about each one.")
