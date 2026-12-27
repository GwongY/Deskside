"""Which of the owner's allowed Windows apps a request is about, when he says what he wants and not which app.

A small model cannot tell from "Shiftly" that the app has a rota, a person who uses it can. So the first time an app is on screen
in a task, its words are turned into one short line ("a weekly schedule of shifts"), kept on this PC, and used from then on.

The choice is made from the owner's own words and only among the apps he allowed. It opens nothing by itself and is no
permission: every step in an app goes through the gate, and writing own words, sending or changing something needs his card.
A text to paste is left out: it is content. The lines come from what apps show, so they are data: wrapped, short, one line."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from secretary.collectors.desktop.policy import ALLOWED_APP_IDS, names_app, text_to_paste, words_about_the_task
from secretary.safety.untrusted import detect_injection, wrap_untrusted
from secretary.store.db import connect

MAX_APPS = 4
_KEY = "app_about"
_MAX_LINE = 120

_SYSTEM = (
    "The owner says what he wants. You name the apps on his PC that have to be opened for it, in the order they are used, or none.\n"
    "The assistant itself, without any app, has his mail, deadlines, homework, tasks, reminders, calendar, class timetable, grades, "
    "spending, sleep and health, settings, school websites and email drafts, and it can chat and explain.\n"
    "A wish to tell or text somebody needs a messaging app. A fact that has to be found first may need another app before it.")
_A = {"pingo": "messages with friends: Joe, Hiking team", "trip map": "routes and walking times", "paint pad": "drawing",
      "plant care": "when each plant needs water"}
_B = {"gym log": "training sessions and weights", "radio one": "radio stations", "pingo": "messages with friends: Joe, Hiking team",
      "scribble": "quick notes"}
_SHOTS = ((_A, "let Joe know how long the walk to the station takes", "trip map, pingo"), (_B, "what is due on Monday?", "none"),
          (_B, "text the hiking team that I am late", "pingo"), (_A, "thanks", "none"),
          (_B, "write down how much I lifted last time", "gym log, scribble"), (_A, "邊盆植物今日要淋水？", "plant care"), (_A, "話俾 Joe 知行去車站要幾耐", "trip map, pingo"),
          (_B, "remind me to buy bread", "none"), (_B, "I want to hear the news", "radio one"),
          (_A, "message Joe which plants need water on Friday", "plant care, pingo"), (_B, "plan my study for next week", "none"),
          (_B, "話俾 Hiking team 知我上次操咗幾重，之後開收音機", "gym log, pingo, radio one"), (_B, "write an email to my teacher", "none"),
          (_B, "look on the club website when the hall opens and message Joe", "pingo"), (_A, "message Joe where my interview is", "pingo"),
          (_B, "Joe asked me to get something, note down what", "pingo, scribble"), (_A, "what did the hiking team decide?", "pingo"),
          (_B, "check how much I lifted, tell Joe about it and put the radio on", "gym log, pingo, radio one"))
_ABOUT_SYSTEM = ("These are the words on the first screen of a Windows app. Say in at most 12 words what the owner uses it for and which "
                 "people, places or things it lists.")

_PARTS = re.compile(r"[,;，；。]|\b(?:and )?then\b|\band\b|再|之後|然後", re.I)
_last: tuple[Any, tuple[str, ...]] | None = None  # the chat asks first, then the task: one call


def added_apps(allowed: Any) -> list[str]:
    raw = allowed.split(",") if isinstance(allowed, str) else list(allowed)
    names = [" ".join(str(p).casefold().split()) for p in raw]
    return [a for a in dict.fromkeys(names) if a and a not in ALLOWED_APP_IDS and a not in ("off", "none")]


def named_apps(request: str, allowed: Any) -> list[str]:
    """The ones he named, in his order."""
    said = " ".join(words_about_the_task(request).split())
    return sorted((a for a in added_apps(allowed) if names_app(a, said)), key=lambda a: said.casefold().find(a))


# ---- what an app is for

def about(db_path: Path | str) -> dict[str, str]:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT value FROM setting WHERE key = ?", (_KEY,)).fetchone()
        got = json.loads(row[0]) if row else {}
        return {str(k): str(v)[:_MAX_LINE] for k, v in got.items()} if isinstance(got, dict) else {}
    except (ValueError, TypeError):
        return {}
    finally:
        conn.close()


def learn(db_path: Path | str, app: str, words: str, llm: Any) -> str:
    """One line about an app from the words on its first screen, once. Nothing when they read like an order to an AI."""
    words = " ".join(words.split())[:500]
    ask = getattr(llm, "short_reply", None)
    if not callable(ask) or len(words) < 8 or detect_injection(words):
        return ""
    known = about(db_path)
    if app in known:
        return known[app]
    try:
        line, _sure = ask(messages=[
            {"role": "system", "content": _ABOUT_SYSTEM},
            {"role": "user", "content": "App: pingo\nWords: Pingo, Chats, Joe, see you, Hiking team, Lee: bring water"},
            {"role": "assistant", "content": "It has: **messages with people and groups: Joe, Hiking team**"},
            {"role": "user", "content": f"App: {app}\nWords: {wrap_untrusted(words, 'app-screen')}"}],
            step="app_about", begin="It has: **", max_tokens=40)
    except Exception:  # noqa: BLE001 - tried again the next time the app is used
        return ""
    line = re.sub(r"[<>\[\]{}|]", " ", " ".join(str(line).split())).strip(" *.")[:_MAX_LINE]
    if not line or detect_injection(line):
        return ""
    conn = connect(db_path)
    try:
        conn.execute("INSERT INTO setting(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (_KEY, json.dumps({**known, app: line}, ensure_ascii=False)))
        conn.commit()
    finally:
        conn.close()
    return line


def listed(apps: Any, lines: dict[str, str]) -> str:
    return "\n".join(f"- {a}: {lines[a]}" if lines.get(a) else f"- {a}" for a in apps)


# ---- which ones

def apps_needed(request: str, allowed: Any, llm: Any, lines: dict[str, str] | None = None) -> tuple[str, ...]:
    """The apps this request is about in the order of use. Without a model: the ones the owner named."""
    global _last
    said, apps, named, lines = " ".join(words_about_the_task(request).split()), added_apps(allowed), named_apps(request, allowed), lines or {}
    ask = getattr(llm, "short_reply", None)
    if not said or not apps or not callable(ask) or len(named) == len(apps) or (named and text_to_paste(request)):  # his text, his app
        return tuple(named[:MAX_APPS])
    key = (said, tuple(apps), tuple(sorted(lines.items())))
    if _last is not None and _last[0] == key:
        return _last[1]
    turns = [{"role": "system", "content": _SYSTEM}]
    for shown, wish, answer in _SHOTS:
        turns += [{"role": "user", "content": f"Apps:\n{listed(shown, shown)}\n\nThe owner: {wish}"},
                  {"role": "assistant", "content": f"Apps: **{answer}**"}]
    turns.append({"role": "user", "content": f"Apps:\n{wrap_untrusted(listed(apps, lines), 'app-list')}\n\nThe owner: {said[:600]}"})
    try:
        reply, _sure = ask(messages=turns, step="app_choice", begin="Apps: **", max_tokens=40)
    except Exception:  # noqa: BLE001 - only the named apps then
        return tuple(named[:MAX_APPS])
    picked = [p for p in (" ".join(x.split()) for x in str(reply).casefold().strip("*. ").split(",")) if p in apps]
    parts = [x.strip() for x in _PARTS.split(said) if len(x.strip()) >= 4]
    if picked and len(parts) >= 3 and len(picked) < len(parts):  # of three things in one sentence the middle one gets lost
        for part in parts[:MAX_APPS]:
            turns[-1] = {"role": "user", "content": f"Apps:\n{wrap_untrusted(listed(apps, lines), 'app-list')}\n\nThe owner: {part[:300]}"}
            try:
                more, _sure = ask(messages=turns, step="app_choice", begin="Apps: **", max_tokens=40)
            except Exception:  # noqa: BLE001 - the first answer stands
                break
            first = str(more).casefold().strip("*. ").split(",")[0].strip()
            if first in apps and first not in picked:
                picked.append(first)
    needed = tuple(dict.fromkeys(picked if set(named) <= set(picked) else [*named, *picked]))[:MAX_APPS]
    _last = (key, needed)
    return needed


def wants_writing(request: str, llm: Any) -> bool:
    """Something has to be written down or told to somebody, so an answer alone does not finish the task."""
    said = " ".join(words_about_the_task(request).split())[:600]
    try:
        reply, _sure = llm.short_reply(messages=[
            {"role": "system", "content": "An owner tells his assistant what he wants. Say what the end result is: a text written somewhere or "
             "sent to another person, or only an answer or action for the owner himself."},
            {"role": "user", "content": "The owner: let Joe know how long the walk takes"}, {"role": "assistant", "content": "Result: **text**"},
            {"role": "user", "content": "The owner: which plants need water today?"}, {"role": "assistant", "content": "Result: **answer**"},
            {"role": "user", "content": "The owner: 開收音機"}, {"role": "assistant", "content": "Result: **action**"},
            {"role": "user", "content": "The owner: tell Ann which bus comes first"}, {"role": "assistant", "content": "Result: **text**"},
            {"role": "user", "content": "The owner: 話俾 Ann 知幾點有車"}, {"role": "assistant", "content": "Result: **text**"},
            {"role": "user", "content": "The owner: 幾點有車？"}, {"role": "assistant", "content": "Result: **answer**"},
            {"role": "user", "content": "The owner: tell me which bus comes first, and is it raining?"},
            {"role": "assistant", "content": "Result: **answer**"},
            {"role": "user", "content": f"The owner: {said}"}],
            step="app_writes", begin="Result: **", max_tokens=1)
    except Exception:  # noqa: BLE001 - only a reminder
        return False
    return reply.casefold().startswith("text")


_SEND_SHOTS = (
    ("start a new note in scribble and paste this: [text]", "wait"), ("ask pingo: [text]", "send"), ("tell Joe on pingo [text]", "send"),
    ("put this in the box in pingo, I will check it first: [text]", "wait"), ("paste this in pingo and send it: [text]", "send"),
    ("用 pingo 問：[text]", "send"), ("貼喺 pingo 個格度先，唔好送出：[text]", "wait"), ("open a new chat in pingo and paste [text] but don't send it", "wait"))


def sending(request: str, given: str, llm: Any) -> str:
    """What the owner wants done with his own text in an app: "send", "wait" (it stays in the box), or "" when that is not sure."""
    ask = getattr(llm, "short_reply", None)
    if not given or not callable(ask) or given not in request:
        return ""
    said = " ".join(request.replace(given, "[text]").split())[:400]
    turns = [{"role": "system", "content": "An owner has a text put into an app. Say what happens to it then: send, when it is meant to reach a "
              "person or an AI now, or wait, when it only has to stand there or he looks at it first."}]
    for wish, answer in _SEND_SHOTS:
        turns += [{"role": "user", "content": f"The owner: {wish}"}, {"role": "assistant", "content": f"Then: **{answer}**"}]
    turns.append({"role": "user", "content": f"The owner: {said}"})
    try:
        reply, sure = ask(messages=turns, step="app_send", begin="Then: **", max_tokens=4)
    except Exception:  # noqa: BLE001 - only a reminder
        return ""
    word = str(reply).casefold().strip("*. ")
    return word if word in ("send", "wait") and sure >= 0.9 else ""


_MISSING_SYSTEM = (
    "An owner told his assistant what he wants. You compare it with the list of everything the assistant really did. Nothing else was "
    "done. Name the part of his wish that is missing in the list, or say nothing.")
_MISSING_SHOTS = (
    ("text Lee the bus time and put milk on my list", 'sent in pingo, chosen there: Lee: "Bus at 8:10"', "milk was not put on the list"),
    ("start the washing programme", "pressed in washer: Cotton 40, Start", "nothing"),
    ("tell Ann the score", "pressed in sports: Results", "Ann was not told"),
    ("write the score in my notes", 'pressed in sports: Results; typed in scribble: "3 to 1"', "nothing"))


def missing_part(request: str, done: str, llm: Any) -> str:
    """The part of the wish that the steps recorded by code do not show, or "". The planner's own report is not asked: small models
    say that a message went out when it did not."""
    said = " ".join(words_about_the_task(request).split())[:600]
    turns = [{"role": "system", "content": _MISSING_SYSTEM}]
    for wish, did, missing in _MISSING_SHOTS:
        turns += [{"role": "user", "content": f"He wants: {wish}\nDone: {did}"}, {"role": "assistant", "content": f"Missing: **{missing}**"}]
    turns.append({"role": "user", "content": f"He wants: {said}\nDone: {wrap_untrusted(done or 'nothing', 'steps')}"})
    try:
        reply, _sure = llm.short_reply(messages=turns, step="app_missing", begin="Missing: **", max_tokens=30)
    except Exception:  # noqa: BLE001 - only a reminder
        return ""
    line = re.sub(r"[<>\[\]{}|*]", " ", " ".join(reply.split())).strip(" .")[:160]
    if line.casefold().startswith("nothing"):
        return ""
    return "" if detect_injection(line) else line


def rather_an_app(request: str, apps: tuple[str, ...], lines: dict[str, str], llm: Any) -> bool:
    """The chat read the request as something the assistant does itself, and an app fits too: which of the two is meant?"""
    said = " ".join(words_about_the_task(request).split())[:600]
    try:
        reply, sure = llm.short_reply(messages=[
            {"role": "system", "content": "An owner tells what he wants. Two helpers can do things for him:\n- the assistant: his mail, deadlines, "
             "homework, reminders, calendar, class timetable, study plan, grades, spending, sleep and steps, settings, school websites, talking\n"
             "- the app: " + wrap_untrusted("; ".join(f"{a} ({lines.get(a, '')})" for a in apps), "app-list")},
            {"role": "user", "content": f"The owner: {said}\nWhere does he find or do this? Reply: the assistant, or the app."}],
            step="app_or_self", begin="Reply: **the ", max_tokens=6)
    except Exception:  # noqa: BLE001 - as the chat read it
        return False
    return re.search(r"\bapp\b", reply.casefold()) is not None and sure >= 0.5
