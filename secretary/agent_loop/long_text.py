"""The agent writes a real text inside a task: "write a shopping list in Notepad", "draft an email to Ben".

The planner opens the app, finds the box and types a short draft, as always (at most 500 characters, its form is unchanged).
When the owner asked for a text of the AI's own, code then hands the box, the request and that draft to the long-text writer
(`chat/write_here.write`), and the whole text takes the draft's place before the gate sees the step: the card shows all of it,
and only that text can be typed, because its name in the step is made from its own content.
"""
from __future__ import annotations

import hashlib
import re
from types import SimpleNamespace
from typing import Any

from secretary.agent_loop.schemas import TypeArgs
from secretary.collectors.desktop.policy import is_search_box, text_to_paste, texts_given, words_about_the_task

DRAFT = "draft:"
SHORT = 25  # a name, a month or a price the planner types stays as it is
SURE = 0.6
_ADDRESS_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

_ASK = """An owner tells his assistant what he wants done on his computer. Is a text wanted that the assistant has to make up and word itself?
WRITE: an email, letter, story, poem, list, note, post, summary, plan or paragraph that the assistant writes.
NO: a short message that passes on a fact, words the owner gives himself, a value for a form, or anything else.
Reply with one word."""
_SHOTS = (
    ("write a packing list for Seoul in Scribble", "WRITE"), ("draft an email to Ann about the broken lift", "WRITE"),
    ("let Joe know when the shop opens", "NO"), ("open Pingo and type hello there", "NO"), ("喺記事簿寫個短故事", "WRITE"),
    ("add a card with front \"Femur\" and back \"Thigh\"", "NO"), ("post something nice about our trip on Corner", "WRITE"),
    ("which room is free at three", "NO"), ("話俾 Ann 知幾點開會", "NO"), ("write the meeting notes into my Journal app", "WRITE"),
    ("set the timer to ten minutes", "NO"), ("rewrite the first paragraph so it sounds friendlier", "WRITE"),
)


def wanted(request: str, session: Any, llm: Any) -> bool:
    """Asked once for a task."""
    if session.composes is None:
        session.composes = False
        said = " ".join(words_about_the_task(request).split())[:600]
        if said and callable(getattr(llm, "short_reply", None)) and not text_to_paste(request) and len(texts_given(request)) < 2:
            turns = [{"role": "system", "content": _ASK}]
            for wish, word in _SHOTS:
                turns += [{"role": "user", "content": f"The owner: {wish}"}, {"role": "assistant", "content": f"Word: **{word}**"}]
            try:
                reply, sure = llm.short_reply(messages=[*turns, {"role": "user", "content": f"The owner: {said}"}], step="agent_writes",
                                              begin="Word: **")
                session.composes = str(reply).strip("* .").upper() == "WRITE" and float(sure) >= SURE
            except Exception:  # noqa: BLE001 - the planner's own words are typed, as before
                pass
    return session.composes


def shortened(args: dict[str, Any], request: str, session: Any, llm: Any) -> dict[str, Any]:
    """The planner wrote more than its form takes. For a text the writer does anyway that is no mistake: the start is its draft."""
    text = args.get("text")
    if isinstance(text, str) and len(text) > 500 and wanted(request, session, llm):
        return {**args, "text": text[:500]}
    return args


def text_of(raw: str, session: Any) -> str:
    """The whole text behind "draft:...", or the words themselves."""
    return getattr(session, "drafts", {}).get(raw, raw) if raw.startswith(DRAFT) else raw


def unknown_addresses(text: str, seen: str, contacts: list[str]) -> list[str]:
    """Email addresses in a text the planner wrote that no one gave: never typed, a guess could reach a stranger."""
    known = seen.casefold() + "\n" + "\n".join(contacts).casefold()
    return [a for a in dict.fromkeys(_ADDRESS_RE.findall(text)) if a.casefold() not in known]


def hand_over(args: TypeArgs, request: str, session: Any, llm: Any, *, name: str = "") -> tuple[TypeArgs, str]:
    """(the step with the whole text, a word back to the planner when nothing is to be typed)."""
    from secretary.chat import write_here
    from secretary.collectors.desktop.clicked import Spot

    draft = args.text
    if draft.startswith(("owner:", "vault:", DRAFT)) or len(draft) < SHORT and "\n" not in draft or not wanted(request, session, llm):
        return args, ""
    if " ".join(draft.split()).casefold() in " ".join(request.split()).casefold():
        return args, ""  # his own words
    obs = session.last_desktop_obs if args.target == "desktop" else session.last_browser_obs
    ctrl = next((c for c in getattr(obs, "controls", ()) or () if c.n == args.n), None)
    if ctrl is None or is_search_box(ctrl.label):
        return args, ""
    where = (args.target, str(getattr(obs, "window_id", "") or getattr(obs, "url", "")))
    value = str(getattr(ctrl, "value", "") or "")
    for text, at in session.drafts_typed:
        if at == where and value and "".join(text.split())[:60] in "".join(value.split()):
            return args, "Nothing was typed: the text you wrote is in that box already, whole. Go on with what is still to do, or finish."
    box = SimpleNamespace(label=ctrl.label, text=value, marked="")
    try:
        text = write_here.write(llm, request, box if ctrl.label or value else Spot(0), name=name, draft=draft)
    except Exception:  # noqa: BLE001 - the short draft is typed, as before
        return args, ""
    if not text.strip():
        return args, ""
    key = DRAFT + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
    session.drafts[key] = text
    return args.model_copy(update={"text": key}), ""


def is_added(text: str, value: str) -> bool:
    """A long text goes below what already stands in the box. A short one takes its place, as in any form."""
    return bool(value.strip()) and ("\n" in text or "\n" in value or len(text) > 120)
