"""Buttons under a question, so the owner can answer with one press (docs: README "Chat").

Two kinds. A question the AI wrote gets the answers that are in the question itself: Yes and No, or the options it names;
the model only sorts it, and an option that is not in the question is dropped. A question code asks ("which of the two
dentists?") comes with what each button does, so the press needs no second reading. Pressing sends the words on the
button as the owner's next message; typing them does the same.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from secretary.safety.untrusted import UNTRUSTED_RULES, wrap_untrusted

MOST = 5
OPEN_FOR = timedelta(minutes=10)


@dataclass(frozen=True)
class Choice:
    label: str
    do: Callable[[], str] | None = None  # None: the label is simply the next message


@dataclass
class Offer:
    """The buttons on the screen. Only the owner's very next message can be one of them."""
    choices: list[Choice]
    until: datetime

    def taken(self, text: str, now: datetime) -> Choice | None:
        said = " ".join((text or "").split()).casefold().rstrip(".!。！")
        return next((c for c in self.choices if c.label.casefold() == said), None) if now <= self.until else None


def label(text: str, most: int = 80) -> str:
    one = " ".join((text or "").split())
    return one if len(one) <= most else one[: most - 1].rstrip() + "…"


def apart(labels: list[str]) -> bool:
    return len({x.casefold() for x in labels}) == len(labels)


class Sorted(BaseModel):
    answer: Literal["yes or no", "one of the options it names", "own words"]
    options: list[str] = Field(default_factory=list, max_length=MOST)


_SYSTEM = (
    "An assistant asked a person a question. Say how it can be answered.\n"
    "yes or no: a yes or a no answers it completely.\n"
    "one of the options it names: the question itself names the things to pick from. Copy each option exactly as it is written, "
    "without the words around it.\n"
    "own words: everything else, such as a name, a date, a place, or which one of things it does not name.\n"
    "Return JSON only.\n"
) + UNTRUSTED_RULES


def asks(text: str) -> bool:
    return (text or "").rstrip().rstrip("\"'”’）)").endswith(("?", "？"))


def last_question(text: str) -> str:
    """The question at the end of a reply, with the lines just above it when they are its list."""
    return "\n".join((text or "").strip().splitlines()[-8:])[-600:]


def for_question(llm: Any, text: str, *, zh: bool) -> list[Choice]:
    """Buttons for a question the AI wrote; none when it needs the owner's own words."""
    if not asks(text) or llm is None:
        return []
    asked = last_question(text)
    try:
        got = llm.complete_json(system=_SYSTEM, user=wrap_untrusted(asked, "chat:question"), schema=Sorted, step="question_choices",
                                private=True, max_tokens=120)
    except Exception:  # noqa: BLE001 - the question can still be answered by typing
        return []
    if getattr(got, "answer", "") == "yes or no":
        return [Choice(x) for x in (("好", "唔使喇") if zh else ("Yes", "No"))]
    if getattr(got, "answer", "") != "one of the options it names":
        return []
    there = " ".join(asked.split()).casefold()
    named = [label(o) for o in got.options if o.strip() and " ".join(o.split()).casefold() in there and len(o) <= 80]
    return [Choice(o) for o in named] if 2 <= len(named) and apart(named) else []


def card(choices: list[Choice]) -> dict[str, Any]:
    return {"choices": [c.label for c in choices[:MOST]]}
