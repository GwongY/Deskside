"""Answer a question from the owner's own notes, with every claim tied to a passage (docs/TRUST_UPGRADES_SPEC.md U4).

Retrieval is local SQL (`notes_cortex.search_passages`). The model, when there is one, only phrases an
answer from the retrieved passages, which reach it wrapped as untrusted data. Its answer is REJECTED, and
the passages are shown instead, when it:
- has no citations, or cites an id that was not retrieved (or that was held back as suspicious),
- names a number that is not in the cited passages (same rule as pipeline/briefing.py),
- is too long, or holds a link, a mention, a code mark or a delimiter.

A question with no hits never calls the model. A note passage that trips the injection detector is flagged,
never sent to the model, and shown as data only.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

from secretary.collectors.notes_cortex import Passage, passages_prompt_block, search_passages
from secretary.llm.client import JsonLLM
from secretary.safety.untrusted import UNTRUSTED_RULES, detect_injection

TOP_K = 6
MAX_ANSWER_CHARS = 600
_NUMBER = re.compile(r"\d+")
_FORBIDDEN = re.compile(r"https?://|www\.|@|`|<<<|>>>", re.IGNORECASE)
_CITE_MARK = re.compile(r"\[\s*(?:id\s*=\s*)?\d+(?:\s*,\s*(?:id\s*=\s*)?\d+)*\s*\]", re.IGNORECASE)

NOT_SET_UP = "No notes folder is set up. Add NOTES_DIR to .env and I will index it on this PC."
NOTHING_FOUND = "I found nothing about that in your notes."
DISCORD_REFUSAL = "Open the desktop app to search your notes."


class NotesAnswer(BaseModel):
    answer: str
    citations: list[int]


SYSTEM = (
    "You answer a student's question using ONLY the note passages given. Each passage starts with [id=N].\n"
    "Write 1 to 3 plain sentences (under 600 characters). Never add a fact, date, number or name that is not "
    "in the passages. Do not mention page or line numbers, file names or ids in the answer.\n"
    "Put the id of every passage you used in `citations`. If the passages do not answer the question, "
    "return an empty answer and an empty `citations` list.\n"
) + UNTRUSTED_RULES


@dataclass
class NotesReply:
    """What the chat shows. `status`: not_set_up | no_hits | answered | passages_only."""

    status: Literal["not_set_up", "no_hits", "answered", "passages_only"]
    answer: str | None = None
    passages: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""  # why the answer was not used: no_model, model_error, rejected, all_flagged, unanswerable

    @property
    def message(self) -> str:
        if self.status == "not_set_up":
            return NOT_SET_UP
        if self.status == "no_hits":
            return NOTHING_FOUND
        if self.status == "answered" and self.answer:
            return self.answer
        return ("These passages in your notes match your question. I did not write an answer from them."
                if self.passages else NOTHING_FOUND)


def _card(p: Passage, *, cited: bool, flagged: bool) -> dict[str, Any]:
    return {"chunk_id": p.chunk_id, "file_name": p.file_name, "heading": p.heading, "location": p.location,
            "snippet": p.snippet, "cited": cited, "flagged": flagged}


def _clean(answer: str) -> str:
    return " ".join(_CITE_MARK.sub(" ", str(answer)).split())


def check_answer(answer: str, citations: list[int], retrieved: dict[int, Passage]) -> tuple[str, list[int]] | None:
    """(clean answer, cited ids in order) when the model's reply is grounded, else None.

    `retrieved` holds only the passages that were sent to the model."""
    text = _clean(answer)
    if not text or len(text) > MAX_ANSWER_CHARS or _FORBIDDEN.search(text) or detect_injection(text):
        return None
    ids = [c for c in dict.fromkeys(citations) if isinstance(c, int) and not isinstance(c, bool)]
    if not ids or any(c not in retrieved for c in ids):
        return None
    known = set(_NUMBER.findall("\n".join(f"{retrieved[c].heading}\n{retrieved[c].text}" for c in ids)))
    if any(n not in known for n in _NUMBER.findall(text)):
        return None
    return text, ids


def ask_notes(conn: sqlite3.Connection, notes_configured: bool, llm: JsonLLM | None, question: str) -> NotesReply:
    """Retrieve, then (with a model) phrase a grounded answer. Never raises for a model problem."""
    if not notes_configured:
        return NotesReply("not_set_up")
    passages = search_passages(conn, question, TOP_K)
    if not passages:
        return NotesReply("no_hits")  # nothing retrieved: the model is never called
    flagged = {p.chunk_id for p in passages if detect_injection(p.text) or detect_injection(p.heading)}
    shown_all = [_card(p, cited=False, flagged=p.chunk_id in flagged) for p in passages]
    sendable = {p.chunk_id: p for p in passages if p.chunk_id not in flagged}
    if llm is None:
        return NotesReply("passages_only", passages=shown_all, reason="no_model")
    if not sendable:
        return NotesReply("passages_only", passages=shown_all, reason="all_flagged")
    try:
        reply = llm.complete_json(system=SYSTEM, user=f"Question: {question[:300]}\n\n{passages_prompt_block(list(sendable.values()))}",
                                  schema=NotesAnswer, step="notes_answer", max_tokens=400)
        answer, citations = str(reply.answer), [c for c in reply.citations]
    except Exception:  # noqa: BLE001 - the passages are shown instead
        return NotesReply("passages_only", passages=shown_all, reason="model_error")
    if not _clean(answer) and not citations:
        return NotesReply("passages_only", passages=shown_all, reason="unanswerable")
    checked = check_answer(answer, citations, sendable)
    if checked is None:
        return NotesReply("passages_only", passages=shown_all, reason="rejected")
    text, ids = checked
    by_id = {p.chunk_id: p for p in passages}
    return NotesReply("answered", answer=text, passages=[_card(by_id[c], cited=True, flagged=False) for c in ids])
