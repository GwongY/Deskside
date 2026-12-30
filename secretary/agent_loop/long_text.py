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
from secretary.safety.untrusted import wrap_untrusted

DRAFT = "draft:"
SHORT = 25  # a name, a month or a price the planner types stays as it is


def is_short(text: str) -> bool:
    """Short titles, names or dates stay as typed; CJK characters carry more per character than ASCII."""
    return "\n" not in text and sum(4 if "\u3400" <= c <= "\u9fff" else 1 for c in text) < SHORT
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


def asks_for_a_text(request: str, llm: Any) -> bool:
    """The owner wants a text that the AI words itself."""
    said = " ".join(words_about_the_task(request).split())[:600]
    if not said or not callable(getattr(llm, "short_reply", None)) or text_to_paste(request) or len(texts_given(request)) > 1:
        return False
    turns = [{"role": "system", "content": _ASK}]
    for wish, word in _SHOTS:
        turns += [{"role": "user", "content": f"The owner: {wish}"}, {"role": "assistant", "content": f"Word: **{word}**"}]
    try:
        reply, sure = llm.short_reply(messages=[*turns, {"role": "user", "content": f"The owner: {said}"}], step="agent_writes", begin="Word: **")
        return str(reply).strip("* .").upper() == "WRITE" and float(sure) >= SURE
    except Exception:  # noqa: BLE001 - the planner's own words are typed, as before
        return False


def wanted(request: str, session: Any, llm: Any) -> bool:
    """Asked once for a task."""
    if session.composes is None:
        session.composes = asks_for_a_text(request, llm)
    return session.composes


_SEND_ASK = """An owner tells his assistant to write a text on his computer. After writing, may the assistant also press Send or Publish?
SENT: only when he says to send, post, publish, email, reply to or tell somebody.
STAYS: when he says draft, write, prepare or compose. What the person in the text is asked does not matter."""
_SEND_SHOTS = (
    ("draft an email to Ann about the broken lift", "STAYS"), ("email Ann that the lift is broken", "SENT"),
    ("write a poem about snow in Scribble", "STAYS"), ("draft a message to Joe in Pingo asking if the room is free", "STAYS"),
    ("ask Joe in Pingo if the room is free", "SENT"), ("post something nice about our trip on Corner", "SENT"),
    ("compose an email to Lee asking if he can lend me his bike", "STAYS"), ("喺 Corner 寫篇帖先，唔好出", "STAYS"),
    ("寫封電郵俾 Ann 並寄出", "SENT"), ("write to Ann that I am ill and send it", "SENT"), ("write an email to my boss about Monday", "STAYS"),
)
SURE_SENT = 0.8  # in doubt the text stays where it is, and the reply says that it was not sent


def stays(request: str, session: Any, llm: Any) -> bool:
    """A text of the AI's own is wanted and only has to stand in its box: it is never sent then, and no card is shown for it."""
    if not wanted(request, session, llm):
        return False
    if session.draft_stays is None:
        session.draft_stays = False
        turns = [{"role": "system", "content": _SEND_ASK}]
        for wish, word in _SEND_SHOTS:
            turns += [{"role": "user", "content": f"The owner: {wish}"}, {"role": "assistant", "content": f"Word: **{word}**"}]
        said = " ".join(words_about_the_task(request).split())[:600]
        try:
            reply, sure = llm.short_reply(messages=[*turns, {"role": "user", "content": f"The owner: {said}"}], step="agent_writes_send",
                                          begin="Word: **")
            decision = str(reply).strip("* .").upper()
            session.draft_stays = decision != "SENT" or float(sure) < SURE_SENT
        except Exception:  # noqa: BLE001 - then sending is asked about, as before
            pass
    return session.draft_stays


_BOX_ASK = """A window has several boxes to write in. Which one is for the text itself (the body, the note, the story), not for a name, a title, a
subject, an address, a date or a search? Reply with the name of that box exactly, or none."""
_BOX_SHOTS = (("Recipient | Topic | Your letter", "Your letter"), ("Name of the recipe | Minutes", "none"), ("標題 | 內容", "內容"))


def is_for_the_text(ctrl: Any, controls: Any, session: Any, llm: Any) -> bool:
    """The long text goes only into the box made for it; a subject or a title keeps the planner's own short words."""
    boxes = tuple(dict.fromkeys(" ".join(c.label.split())[:80] for c in controls
                                if (getattr(c, "control_type", "") in ("edit", "box") or getattr(c, "kind", "") == "input") and not is_search_box(c.label)))
    if len(boxes) < 2:
        return True
    if boxes not in session.text_boxes:
        turns = [{"role": "system", "content": _BOX_ASK}]
        for shown, name in _BOX_SHOTS:
            turns += [{"role": "user", "content": f"Boxes: {shown}"}, {"role": "assistant", "content": f"Box: **{name}**"}]
        try:
            reply, _sure = llm.short_reply(messages=[*turns, {"role": "user", "content": f"Boxes: {wrap_untrusted(' | '.join(boxes), 'app-boxes')}"}],
                                           step="agent_text_box", begin="Box: **", max_tokens=30)
        except Exception:  # noqa: BLE001 - the planner's own words are typed
            reply = ""
        session.text_boxes[boxes] = " ".join(str(reply).replace("*", "").split()).casefold()
    return " ".join(ctrl.label.split())[:80].casefold() == session.text_boxes[boxes]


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
    known = {a.casefold() for a in _ADDRESS_RE.findall(seen)} | {a.strip().casefold() for a in contacts}
    return [a for a in dict.fromkeys(_ADDRESS_RE.findall(text)) if a.casefold() not in known]


def hand_over(args: TypeArgs, request: str, session: Any, llm: Any, *, name: str = "") -> tuple[TypeArgs, str]:
    """(the step with the whole text, a word back to the planner when nothing is to be typed)."""
    from secretary.chat import write_here
    from secretary.collectors.desktop.clicked import Spot

    draft = args.text
    if draft.startswith(("owner:", "vault:", DRAFT)) or is_short(draft) or not wanted(request, session, llm):
        return args, ""
    obs = session.last_desktop_obs if args.target == "desktop" else session.last_browser_obs
    ctrl = next((c for c in getattr(obs, "controls", ()) or () if c.n == args.n), None)
    if ctrl is None or is_search_box(ctrl.label) or not is_for_the_text(ctrl, obs.controls, session, llm):
        return args, ""
    where = (args.target, str(getattr(obs, "window_id", "") or getattr(obs, "url", "")))
    value = str(getattr(ctrl, "value", "") or "")
    for text, at in session.drafts_typed:
        if at == where and value and "".join(text.split())[:60] in "".join(value.split()):
            return args, "Nothing was typed: the text you wrote is in that box already, whole. Go on with what is still to do, or finish."
    box = SimpleNamespace(label=ctrl.label, text=value, marked="")
    sketch = "" if " ".join(draft.split()).casefold() in " ".join(request.split()).casefold() else draft
    text = ""
    for _ in range(2):  # a small model breaks its form now and then
        try:
            text = write_here.write(llm, request, box if ctrl.label or value else Spot(0), name=name, draft=sketch, compose=True)
            break
        except Exception:  # noqa: BLE001 - then the short draft is typed, as before
            continue
    if not text.strip():
        if write_here._echoes_request(draft, request):
            return args, "Nothing was typed: write the actual text the owner asked for, not his request itself."
        return args, ""
    return args.model_copy(update={"text": remember_draft(session, text)}), ""


def remember_draft(session: Any, text: str) -> str:
    """Bind a long value to the short reference accepted by TypeArgs."""
    key = DRAFT + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
    session.drafts[key] = text
    return key


PAGE_HIGH = 150  # a box this high is a page of the owner's, not a field of a form


def is_added(ctrl: Any, text: str, session: Any) -> bool:
    """What the owner wrote himself is never replaced: on a page of his, and for a long text, the new words go below it."""
    value, rect = str(getattr(ctrl, "value", "") or "").strip(), getattr(ctrl, "rect", None)
    if not value or any("".join(t.split()).startswith("".join(value.split())[:200]) for t in session.desktop_typed):
        return False
    return (rect is not None and rect.height >= PAGE_HIGH) or (text in session.drafts.values() and ("\n" in value or len(value) > 60 or len(text) > 120))
