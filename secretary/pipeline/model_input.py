"""'What the model saw' for one item (docs/PRIVACY_PROOF_SPEC.md B4). Code only, no model is called.

The prompts are rebuilt from the stored message with the same pure builders the agent used
(`extract.build_extract_parts`, `triage.build_triage_messages`), so the owner sees the real instruction text
and the real untrusted wrapper. The random tag and canary differ on every call. The model is only ever given
that one message plus fixed rules: never the vault, contacts or other mail.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from secretary.compliance import RETENTION_PLACEHOLDER
from secretary.config import Settings
from secretary.pipeline import triage
from secretary.pipeline.collect import MAIL_KINDS
from secretary import lessons
from secretary.pipeline.extract import build_extract_parts
from secretary.prefs import load_interests
from secretary.store import repo

NOTE = ("Rebuilt now with the same code the agent used. The random tag and canary differ on every call. "
        "The model never saw your vault, contacts or other mail.")
GONE = "The message body was removed by the 30-day rule."
HELD = "The message looked like an attack, so it was held back and the model was never sent it."


class NotAvailable(LookupError):
    """No such item, or one whose input must not be shown (a planted decoy)."""


def build(conn: sqlite3.Connection, settings: Settings, item_id: int, *, now: datetime) -> dict[str, Any]:
    row = conn.execute(
        """SELECT i.id, r.title, vault_body(r.id, r.body_text) AS body_text, r.fetched_at, s.kind AS kind, s.name AS name
           FROM item i JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id
           WHERE i.id = ?""", (item_id,)).fetchone()
    if row is None or row["kind"] == "decoy":
        raise NotAvailable(f"No item #{item_id}.")
    if row["body_text"] == RETENTION_PLACEHOLDER:
        return {"available": False, "reason": GONE}
    received = datetime.fromisoformat(row["fetched_at"])
    text = f"{row['title']}\n\n{row['body_text']}".strip()
    source = f"{row['kind']}:{row['name']}"
    from secretary import user_kind

    owner_kind = user_kind.stored(conn) or "student"
    approved = lessons.active_examples(conn)  # the same examples `ingest` loads: the owner sees them here too
    parts = build_extract_parts(text=text, source=source, received=received, now=now, tz=settings.tz,
                                chunk_tokens=settings.chunk_tokens, lessons=approved, owner_kind=owner_kind)
    out: dict[str, Any] = {"available": True, "note": NOTE if parts else NOTE + " " + HELD,
                           "system": parts[0].system if parts else "",
                           "user_parts": [p.user for p in parts], "triage": None}
    if row["kind"] in MAIL_KINDS and settings.llm_triage and triage.should_triage(row["title"], row["body_text"]):
        sender = row["name"].split(":", 1)[-1]
        ((t_system, t_user),) = triage.build_triage_messages(
            sender=sender, title=row["title"], body=row["body_text"], interests=load_interests(conn),
            profile=repo.get_profile(conn), lessons=approved, owner_kind=owner_kind)
        out["triage"] = {"system": t_system, "user": t_user}
    return out
