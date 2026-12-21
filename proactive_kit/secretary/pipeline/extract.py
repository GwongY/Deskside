"""Free text (email, announcement) -> ItemRows, using the local LLM.

Code-side guarantees, whatever the model does:
- the text is wrapped as untrusted data, and private=True keeps it on this PC
- long messages are split into overlapping chunks so deadlines near the bottom are never truncated
- an item is kept only if its evidence_quote really appears in the text
- dates are parsed and normalised here, not trusted as written
- one real-world deadline split into several entries (or repeated across chunks) is merged back into one
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from dateutil import parser as dateparser
from pydantic import BaseModel

from secretary.domain import ItemRow
from secretary.llm.client import JsonLLM
from secretary.safety.untrusted import UNTRUSTED_RULES, detect_injection, wrap_untrusted

ItemType = Literal["deadline", "event", "mark", "announcement", "opportunity", "noise"]


class ExtractedItem(BaseModel):
    type: ItemType
    title: str
    course: str | None
    due_at: str | None
    weight: str | None
    evidence_quote: str
    suspicious: bool


class ExtractResult(BaseModel):
    items: list[ExtractedItem]


SYSTEM_PROMPT = (
    "You extract a university student's action items from one message.\n"
    "Today is {today} ({tz}). The message was received at {received}.\n"
    "Return one entry per distinct real-world item. Never split one task into several entries.\n"
    "Types: deadline (something to submit or finish by a time), event (something to attend), "
    "mark (a grade or result released), announcement (course news without a due date), "
    "opportunity (competition, scholarship, internship, exchange), noise (promotion, newsletter, spam). "
    "If the whole message is noise, return a single noise entry.\n"
    "title: at most 12 words. course: a course code such as RS1010, or null.\n"
    "due_at: YYYY-MM-DDTHH:MM in local time, or YYYY-MM-DD if no time is stated, or null. "
    "Resolve relative dates against the received date. Never invent a time.\n"
    "weight: an assessment weight such as 20%, or null.\n"
    "evidence_quote: copy the exact words from the data that support the item. Do not paraphrase.\n"
) + UNTRUSTED_RULES

_WS = re.compile(r"\s+")
_DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")
# H:MM or H.MM (not the start/middle of a dotted date like 27.11.2026), or 9am / 9 pm.
_HAS_CLOCK = re.compile(r"(?<![\d.])\d{1,2}[:.]\d{2}(?!\d|\.\d)|\b\d{1,2}\s*(am|pm)\b", re.IGNORECASE)


def _norm(s: str) -> str:
    return _WS.sub(" ", s).strip().casefold()


def evidence_is_verbatim(quote: str, source_text: str) -> bool:
    q = _norm(quote)
    return len(q) >= 3 and q in _norm(source_text)


def _states_time(dt: datetime, source_text: str, tz: ZoneInfo) -> bool:
    local = dt.astimezone(tz) if dt.tzinfo else dt
    pattern = rf"(?<!\d)0?{local.hour}:{local.minute:02d}(?!\d)"
    return bool(re.search(pattern, source_text))


def chunk_text(text: str, *, max_chars: int = 4800, overlap_chars: int = 400) -> list[str]:
    """Split long messages on newline boundaries with overlap so boundary deadlines are not lost."""
    if len(text) <= max_chars:
        return [text]
    if overlap_chars >= max_chars:
        raise ValueError("overlap_chars must be smaller than max_chars")

    chunks: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + max_chars, n)
        if end < n:
            split_at = text.rfind("\n", start + max_chars // 2, end)
            if split_at != -1:
                end = split_at + 1
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= n:
            break
        start = max(end - overlap_chars, start + 1)
    return chunks


def parse_due(value: str | None, *, tz: ZoneInfo, reference: datetime,
              evidence: str, source_text: str = "") -> tuple[datetime | None, bool]:
    """Return (aware datetime or None, time_known). Unparseable -> (None, False).

    A clock time counts as known only if the evidence quote contains a clock time, or the
    full source text literally states the parsed HH:MM (also H:MM);
    otherwise the date is kept at midnight and time_known is False (never invent a time).
    """
    if not value or not value.strip():
        return None, False
    v = value.strip()
    if _DATE_ONLY.fullmatch(v):
        d = date.fromisoformat(v)
        return datetime(d.year, d.month, d.day, tzinfo=tz), False
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        if not re.search(r"\d", v):  # "next Friday" etc.: refuse to guess
            return None, False
        base = reference.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        try:
            dt = dateparser.parse(v, dayfirst=True, default=base)
        except (ValueError, OverflowError):
            return None, False
    time_known = bool(_HAS_CLOCK.search(evidence)) or _states_time(dt, source_text, tz)
    if not time_known:
        dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt, time_known


def extract_from_text(llm: JsonLLM, *, text: str, source: str, received: datetime, now: datetime,
                      tz: ZoneInfo, private: bool = True,
                      max_chunk_chars: int = 4800) -> tuple[list[ItemRow], int]:
    """Return (kept items, number dropped for missing evidence or duplication)."""
    system = SYSTEM_PROMPT.format(
        today=now.astimezone(tz).date().isoformat(), tz=tz.key,
        received=received.astimezone(tz).isoformat(timespec="minutes"),
    )
    overlap = min(400, max_chunk_chars // 4)
    chunks = chunk_text(text, max_chars=max_chunk_chars, overlap_chars=overlap)
    is_inj = detect_injection(text)

    kept: list[ItemRow] = []
    seen: set[tuple] = set()
    dropped = 0
    for idx, chunk in enumerate(chunks):
        chunk_source = source if len(chunks) == 1 else f"{source}#part{idx + 1}/{len(chunks)}"
        result = llm.complete_json(
            system=system,
            user=wrap_untrusted(chunk, chunk_source),
            schema=ExtractResult,
            step="extract",
            private=private,
        )
        for e in result.items:
            if not evidence_is_verbatim(e.evidence_quote, text):
                dropped += 1
                continue
            due, time_known = parse_due(e.due_at, tz=tz, reference=received, evidence=e.evidence_quote,
                                      source_text=text)
            key = (e.type, due, _norm(e.title)) if due else (e.type, _norm(e.title))
            if key in seen:
                dropped += 1
                continue
            seen.add(key)
            unparsed_date = bool(e.due_at) and due is None
            kept.append(ItemRow(
                type=e.type, title=e.title.strip(), evidence_quote=e.evidence_quote.strip(),
                course=e.course, due_at=due, time_known=time_known, weight=e.weight,
                confidence=0.5 if unparsed_date else 0.9, suspicious=bool(e.suspicious or is_inj),
            ))

    # Drop filler "noise" items if another chunk already extracted real signal.
    if any(it.type != "noise" for it in kept):
        kept = [it for it in kept if it.type != "noise"]

    if not kept and is_inj:
        # Nothing usable survived, but the owner must still hear that an attack arrived.
        first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")[:80]
        kept.append(ItemRow(
            type="announcement", title=f"Suspicious message: {first_line}", evidence_quote=first_line,
            due_at=None, time_known=False, confidence=0.9, suspicious=True,
        ))
    return kept, dropped
