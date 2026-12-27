"""Which of the owner's allowed Windows apps a request needs, when he says what he wants and not which app.

Decided once, before anything is read, from the owner's own words and the names of the apps he allowed: so nothing an app, a
mail or a page says can add an app to the task. Apps he names always count. A text to paste is left out: it is content.
The choice opens nothing by itself and is no permission: every step in an app still goes through the gate and its cards."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from secretary.collectors.desktop.policy import ALLOWED_APP_IDS, names_app, words_about_the_task
from secretary.llm.client import every_field

MAX_APPS = 4
_SYSTEM = (
    "The owner of a PC tells his assistant what he wants done. Say which apps on the PC the assistant has to open for it.\n"
    "Without any app the assistant already has: his mail, deadlines, tasks, reminders, calendar, class timetable, grades, "
    "bank summary, health numbers, saved notes, school websites, and it can talk, explain and answer questions.\n"
    "Give the numbers of the apps that are needed, in the order they are used: first where something is looked up, then where it "
    "is used. An app is needed when he names it, or when what he wants is what that app is for. If a fact has to be found first "
    "and then written or sent, both apps are needed. Most messages need no app: then the list is empty. JSON only.")


class _Needed(BaseModel):
    model_config = ConfigDict(json_schema_extra=every_field)

    app_numbers: list[int] = Field(default_factory=list, max_length=6)


_last: tuple[tuple[str, tuple[str, ...]], tuple[str, ...]] | None = None  # the chat asks first, then the task: one call


def added_apps(allowed: Any) -> list[str]:
    raw = allowed.split(",") if isinstance(allowed, str) else list(allowed)
    names = [" ".join(str(p).casefold().split()) for p in raw]
    return [a for a in dict.fromkeys(names) if a and a not in ALLOWED_APP_IDS and a not in ("off", "none")]


def apps_needed(request: str, allowed: Any, llm: Any) -> tuple[str, ...]:
    """The apps of this task in the order of use. Without a model: the ones the owner named, in his order."""
    global _last
    said, apps = " ".join(words_about_the_task(request).split()), added_apps(allowed)
    if not said or not apps:
        return ()
    named = sorted((a for a in apps if names_app(a, said)), key=lambda a: said.casefold().find(a))
    if len(named) == len(apps) == 1 or not callable(getattr(llm, "complete_json", None)):
        return tuple(named[:MAX_APPS])
    key = (said, tuple(apps))
    if _last is not None and _last[0] == key:
        return _last[1]
    try:
        out = llm.complete_json(system=_SYSTEM, user="Apps:\n" + "\n".join(f"{i}. {a}" for i, a in enumerate(apps, 1))
                                + f"\n\nThe owner: {said[:600]}", schema=_Needed, step="app_choice", private=True, max_tokens=40)
        picked = [apps[n - 1] for n in out.app_numbers if 0 < n <= len(apps)]
    except Exception:  # noqa: BLE001 - only the named apps then
        return tuple(named[:MAX_APPS])
    needed = tuple(dict.fromkeys([*picked, *named] if set(named) <= set(picked) else [*named, *picked]))[:MAX_APPS]
    _last = (key, needed)
    return needed
