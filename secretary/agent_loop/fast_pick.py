"""The fast picker: which link to open next, decided with a few words instead of a page of thinking.

Most steps of a computer-use task are "open the right page". Asking the planner to think that through costs hundreds of
tokens; asking the same model for just the link's name costs a handful. The question is added to the end of the planner's
own messages, so the model server has already read (and keeps) everything before it: when the picker is not sure, the
planner goes on from the same place and little time is lost. It works with any model whose server reports token
probabilities, on Windows and on a Mac.

It can only do two things, and only when the model is nearly certain:
- open a plain link (T0, same website, not a file, not opened before) that is on the page now. The gate still judges it.
- say that the page just read already states the answer. The planner then writes it without thinking first, and the evidence check
  still has to accept it; if it does not, the planner thinks as usual.
Everything else (typing, buttons, choices, files, other websites) is left to the planner.

Names, not letters or numbers: a small model mixes up which letter stands for which link (it leaned to "A").
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from secretary.agent_loop.schemas import PlannerCall
from secretary.collectors.portal.links import openable_links
from secretary.safety.untrusted import wrap_untrusted

SURE = 0.9  # how likely the model must find its own reply, all tokens together (eval/fast_pick_cases.py)
MAX_IN_A_ROW = 4  # then the planner thinks once, so a wrong turn is noticed
MAX_LINKS = 50
SURE_ANSWERED = 0.7  # lower: a "yes" was never wrong in the cases, and the evidence check still judges the answer
NONE = "OTHER"
_PAGE_RESULT_RE = re.compile(r"Step \d+ result \((?:open|look|click|back), ok\):")


@dataclass(frozen=True)
class FastChoice:
    """`call`: open this link. Without one: the answer is already on screen, so no thinking is needed to write it."""

    call: PlannerCall | None = None


def links_to_offer(session: Any) -> list[tuple[str, str]]:
    """(name, address) of the plain links on the page now that the picker may open."""
    obs = getattr(session, "last_browser_obs", None)
    if obs is None or getattr(session, "needs_reconcile", False):
        return []
    return openable_links(obs, session.opened_urls)[:MAX_LINKS]


def question(request: str, links: list[tuple[str, str]]) -> str:
    listed = "\n".join(name for name, _url in links)
    return ("Quick choice. Do not write a tool call now.\n"
            f"Links that can be opened from here:\n{wrap_untrusted(listed, source='page:links')}\n"
            f"The owner asked: {request.strip()[:500]}\n"
            "If the answer is most likely behind one of these links, or it is the next page on the way there, reply with "
            "that link's name exactly as listed.\n"
            f"If something else is needed (typing, a button, a file, another website), reply {NONE}.\n"
            "Reply with that alone.")


def answered_question(request: str) -> str:
    return ("Quick check. Do not write a tool call now.\n"
            f"The owner asked: {request.strip()[:500]}\n"
            "Does the page text above state the complete answer to that, for the same course, person or thing? A menu, a "
            "link's name or a mention that it is somewhere else does not count. Reply yes or no.")


def choose(llm: Any, messages: list[dict[str, Any]], ctx: Any, *, step: str, in_a_row: int = 0,
           model_override: str | None = None, base_url_override: str | None = None) -> FastChoice | None:
    """The fast choice for this step, or None when the planner should think."""
    ask = getattr(llm, "short_reply", None)
    session = getattr(ctx, "session", None)
    if (not callable(ask) or session is None or not ctx.computer_use or ctx.mode != "live" or in_a_row >= MAX_IN_A_ROW
            or not getattr(ctx.settings, "agent_fast_pick", True) or not messages
            or not _PAGE_RESULT_RE.match(str(messages[-1].get("content") or ""))):
        return None
    links = links_to_offer(session)
    last = messages[-1]

    def put(text: str, begin: str) -> tuple[str, float]:
        reply, sure = ask(messages=[*messages[:-1], {**last, "content": f"{last['content']}\n\n{text}"}], step=step,
                          begin=begin, model_override=model_override, base_url_override=base_url_override)
        return " ".join(str(reply).split()).strip("\"'`*.").casefold(), float(sure)

    try:
        reply, sure = ("", 0.0) if getattr(session, "lead", "") else put(answered_question(ctx.owner_request), "Reply: **")  # first: a menu link also fits a page it led to
        if reply == "yes" and sure >= SURE_ANSWERED:
            return FastChoice()
        obs = getattr(session, "last_browser_obs", None)
        controls = getattr(obs, "controls", ()) or ()
        if sum(1 for c in controls if getattr(c, "kind", "") in ("input", "select")) >= 2:
            return None  # filter/form page: don't waste a link-picker call
        reply, sure = put(question(ctx.owner_request, links), "Choice: **") if links else ("", 0.0)
        found = [(name, url) for name, url in links if name.casefold() == reply]
        if sure >= SURE and len(found) == 1:  # not OTHER, a name that is not on the page, or one that two links share
            name, url = found[0]
            site = str((session.current_site or {}).get("name") or "")[:80]
            return FastChoice(PlannerCall(tool="open", args={"site": site, "url": url}, reason=f"Open {name}"[:240]))
    except Exception:  # noqa: BLE001 - only a shortcut: the planner's own call reports what is wrong
        return None
    return None
