"""'Prepare this' (docs/LOYAL_UPGRADES_SPEC.md B3): every next step for one deadline or opportunity, ready to
approve. Code only: no model, no network, and nothing here changes the database.

The bundle is a list of steps built from actions that already exist. Each step that changes something carries
the chat command that starts that action's own flow, so approving a step opens the same card as asking for it
by hand: a calendar file (T2 card), a study plan (proposal, then its own Approve card), an email draft (T2S card,
never sent without its own approval), a PDF form (filled only after the student uploads it). The checklist of
what is still needed quotes the source mail for every line.

Never prepared, by design: submitting, uploading, paying, signing in or signing (T3). The bundle says so.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from secretary.compliance import RETENTION_PLACEHOLDER
from secretary.config import Settings
from secretary.pipeline.study_plan import estimate_effort
from secretary.prefs import load_study_prefs
from secretary.store import repo

STAYS_WITH_YOU = "I never submit, upload, pay, sign in or sign for you. Those steps stay yours."

# Documents an application commonly asks for. Each is matched in the source mail and quoted.
_DOCS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Proof of student status", re.compile(r"proof of (?:student )?(?:status|enrol?ment)|student (?:card|id card)"
                                           r"|enrol?ment (?:letter|certificate)|學生證|在學證明", re.I)),
    ("Transcript", re.compile(r"\btranscripts?\b|成績表", re.I)),
    ("CV or résumé", re.compile(r"\b(?:cv|curriculum vitae|r[ée]sum[ée])\b|履歷", re.I)),
    ("Personal statement", re.compile(r"personal statement|statement of purpose|motivation letter|cover letter|"
                                      r"個人陳述", re.I)),
    ("Reference letter", re.compile(r"(?:reference|recommendation) letters?|referee|推薦信", re.I)),
    ("Portfolio", re.compile(r"\bportfolio\b|作品集", re.I)),
    ("Team details", re.compile(r"team (?:members?|details|of \d)|teams? of (?:up to )?\d|組隊|隊員", re.I)),
    ("Proposal or pitch deck", re.compile(r"\bproposal\b|pitch deck|slide deck|計劃書", re.I)),
    ("Photo", re.compile(r"passport[- ]size photo|recent photo|相片", re.I)),
    ("Registration form", re.compile(r"registration form|application form|sign[- ]up form|報名表|申請表", re.I)),
)


@dataclass
class Step:
    key: str                      # calendar | study | form | email | checklist
    title: str
    detail: str
    status: str                   # ready | needs_you | not_possible
    command: str | None = None    # the chat words that start this step's own flow and card
    quotes: list[str] = field(default_factory=list)


def _quote_around(text: str, start: int, end: int, limit: int = 200) -> str:
    """The sentence of `text` that holds [start, end), verbatim, cut to `limit` characters."""
    left = max(text.rfind(c, 0, start) for c in ".!?。！？\n") + 1
    rights = [i for i in (text.find(c, end) for c in ".!?。！？\n") if i != -1]
    right = min(rights) + 1 if rights else len(text)
    s = text[left:right].strip()
    if len(s) > limit:
        mid = max(0, start - left - limit // 3)
        s = s[mid:mid + limit].strip()
    return s


def needed_documents(text: str) -> list[dict[str, str]]:
    """What the source text asks the student to provide, one row per kind, each with a verbatim quote."""
    out: list[dict[str, str]] = []
    for title, rx in _DOCS:
        if (m := rx.search(text or "")) is not None:
            quote = _quote_around(text, m.start(), m.end())
            if quote and quote in text:
                out.append({"title": title, "quote": quote})
    return out


def _source(conn: sqlite3.Connection, raw_item_id: int) -> tuple[str, dict[str, Any], str]:
    row = conn.execute("SELECT vault_body(r.id, r.body_text) AS body_text, r.meta_json, s.name FROM raw_item r JOIN source s ON s.id = r.source_id "
                       "WHERE r.id = ?", (raw_item_id,)).fetchone()
    if row is None:
        return "", {}, ""
    body = "" if row["body_text"] == RETENTION_PLACEHOLDER else (row["body_text"] or "")
    try:
        meta = json.loads(row["meta_json"]) if row["meta_json"] else {}
    except ValueError:
        meta = {}
    return body, meta if isinstance(meta, dict) else {}, str(row["name"] or "")


def _pdf_names(meta: dict[str, Any]) -> list[str]:
    atts = meta.get("attachments") if isinstance(meta.get("attachments"), list) else []
    names = [str(a.get("name") or "") for a in atts if isinstance(a, dict)]
    return [n for n in names if n.lower().endswith(".pdf")][:5]


def prepare(conn: sqlite3.Connection, settings: Settings, *, now: datetime, item_id: int | None = None,
            opp_id: int | None = None) -> dict[str, Any] | None:
    """The Prepared-for-you bundle for one item or one opportunity, or None when neither exists."""
    opp = repo.get_opportunity(conn, opp_id) if opp_id is not None else None
    if opp_id is not None and opp is None:
        return None
    if opp is not None and opp.item_id is not None:
        item_id = opp.item_id
    item = conn.execute("SELECT * FROM item WHERE id = ?", (item_id,)).fetchone() if item_id is not None else None
    if item is None and opp is None:
        return None

    title = opp.name if opp is not None else item["title"]
    due_iso = (opp.deadline.isoformat() if opp is not None and opp.deadline else None) or (
        item["due_at"] if item is not None else None)
    due = datetime.fromisoformat(due_iso) if due_iso else None
    body, meta, source_name = _source(conn, int(item["raw_item_id"])) if item is not None else ("", {}, "")
    evidence = item["evidence_quote"] if item is not None else ""
    text = body or evidence
    ref = f"#{item['id']}" if item is not None else None
    steps: list[Step] = []

    # 1. calendar
    if due is None:
        steps.append(Step("calendar", "Add it to your calendar", "No date was found, so there is nothing to add yet.",
                          "not_possible"))
    elif due <= now:
        steps.append(Step("calendar", "Add it to your calendar", "The date has passed.", "not_possible"))
    elif ref is None:
        steps.append(Step("calendar", "Add it to your calendar", "This opportunity has no item to export yet.",
                          "not_possible"))
    else:
        steps.append(Step("calendar", "Add it to your calendar",
                          "A calendar file with the deadline and its source quote. You approve it on a card.",
                          "ready", f"add {ref} to calendar", [evidence] if evidence else []))

    # 2. study time
    if item is not None and due is not None and due > now and item["type"] in ("deadline", "event"):
        hours = float(item["effort_hours"]) if item["effort_hours"] else estimate_effort(item["title"], item["weight"])[0]
        sp = load_study_prefs(conn)
        blocks = max(1, math.ceil(hours * 60 / sp.block_minutes))
        days_left = max(0, (due - now).days)
        horizon = 14 if days_left > 7 else 7
        steps.append(Step("study", "Plan study time",
                          f"About {hours:g} hours, so {blocks} block(s) of {sp.block_minutes} minutes before the "
                          f"deadline ({days_left} day(s) left). I'll propose the blocks; you approve them.",
                          "ready", f"plan my study for the next {horizon} days"))

    # 3. form
    pdfs = _pdf_names(meta)
    if pdfs:
        steps.append(Step("form", "Fill the form",
                          f"The email came with {', '.join(pdfs)}. Upload it in Forms and I'll fill what I can from "
                          "your profile. You check it and submit it yourself.", "needs_you"))

    # 4. email draft
    if opp is not None:
        question = "whether I am eligible and what I need to submit"
        steps.append(Step("email", "Ask the organiser", "A polite question to the organiser, drafted for you. It is "
                          "sent only if you approve it on its own card.", "ready" if ref else "not_possible",
                          f"draft an email about {ref} asking {question}" if ref else None))
    elif item is not None and not item["time_known"] and due is not None and due > now:
        steps.append(Step("email", "Confirm the due time", "The mail gives a date but no time. A short question "
                          "to the sender, drafted for you; sent only if you approve it on its own card.", "ready",
                          f"draft an email about {ref} asking for the exact due time"))

    # 5. checklist
    docs = needed_documents(text)
    if opp is not None:
        for d in (opp.deliverables or []) + (opp.missing_items or []):
            d = str(d).strip()
            if d and d in text and not any(d == x["quote"] for x in docs):
                docs.append({"title": d[:80], "quote": d})
    if docs:
        steps.append(Step("checklist", "What you still need",
                          "; ".join(d["title"] for d in docs) + ". Each line is quoted from the source.",
                          "needs_you", None, [d["quote"] for d in docs]))

    return {
        "title": title,
        "item_id": int(item["id"]) if item is not None else None,
        "opp_id": opp.id if opp is not None else None,
        "due_at": due_iso,
        "source": source_name.split(":", 1)[-1] if source_name else None,
        "steps": [asdict(s) for s in steps],
        "stays_with_you": STAYS_WITH_YOU,
    }
