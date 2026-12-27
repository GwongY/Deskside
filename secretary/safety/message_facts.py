"""Collect plain, verifiable facts about a message without judging it.

Pure and deterministic (plus an optional read-only SQLite lookup for whether this sender has
written before). Nothing is ever opened, fetched, or executed. Reuses the link, host,
attachment, and hidden-AI-instruction helpers from `secretary.safety.phishing`.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from email.utils import parseaddr
from typing import Any

from secretary.safety import phishing


@dataclass(frozen=True)
class LinkFact:
    text: str
    shown_domains: tuple[str, ...]
    real_host: str
    scheme: str
    differs: bool
    is_ip: bool
    is_tracker: bool


@dataclass(frozen=True)
class AttachmentFact:
    name: str
    ext: str
    is_program_or_risky: bool
    risk_reason: str = ""


@dataclass(frozen=True)
class MessageFacts:
    sender_display: str
    sender_address: str
    sender_domain: str
    reply_to_address: str
    reply_to_domain: str
    reply_to_differs: bool
    sender_wrote_before: bool | None
    links: tuple[LinkFact, ...]
    attachments: tuple[AttachmentFact, ...]
    has_mismatched_link: bool
    has_program_attachment: bool
    has_hidden_ai_instructions: bool
    hidden_ai_evidence: str = ""

    def format_for_prompt(self) -> str:
        """Neutral factual summary placed OUTSIDE wrap_untrusted in the scam-check prompt."""
        lines: list[str] = ["Message facts (collected by code; nothing was opened or fetched):"]
        if self.sender_address or self.sender_domain:
            parts = []
            if self.sender_display:
                parts.append(f"name={self.sender_display[:80]}")
            if self.sender_address:
                parts.append(f"address={self.sender_address[:120]}")
            elif self.sender_domain:
                parts.append(f"domain={self.sender_domain}")
            lines.append("- Sender: " + ", ".join(parts))
        else:
            lines.append("- Sender: not provided (pasted text / SMS / chat)")

        if self.reply_to_domain:
            diff_note = " (different domain from sender)" if self.reply_to_differs else " (same domain as sender)"
            lines.append(f"- Reply-To domain: {self.reply_to_domain}{diff_note}")

        if self.sender_wrote_before is True:
            lines.append("- Prior mail from this sender: yes")
        elif self.sender_wrote_before is False:
            lines.append("- Prior mail from this sender: no (first time seen)")

        if self.links:
            lines.append(f"- Links ({len(self.links)}):")
            for lk in self.links[:10]:
                shown = ", ".join(lk.shown_domains) if lk.shown_domains else "(no domain in link text)"
                flags = []
                if lk.differs:
                    flags.append("SHOWN DOMAIN DIFFERS FROM REAL DESTINATION")
                if lk.is_ip:
                    flags.append("bare IP address")
                if lk.is_tracker:
                    flags.append("shortener/tracker")
                flag_txt = f" [{' ; '.join(flags)}]" if flags else ""
                lines.append(f"  * text shows: {shown} -> real destination host: {lk.real_host} ({lk.scheme}){flag_txt}")
        else:
            lines.append("- Links: none")

        if self.attachments:
            lines.append(f"- Attachments ({len(self.attachments)}):")
            for att in self.attachments[:10]:
                tag = f" [RISKY: {att.risk_reason}]" if att.is_program_or_risky else ""
                lines.append(f"  * {att.name} (type: .{att.ext or 'none'}){tag}")
        else:
            lines.append("- Attachments: none")

        if self.has_hidden_ai_instructions:
            lines.append("- Hidden or AI-directed instructions detected by code: yes")

        return "\n".join(lines)


def _sender_wrote_before(conn: sqlite3.Connection | None, sender_address: str,
                         *, exclude_raw_item_id: int | None = None) -> bool | None:
    if conn is None or not sender_address:
        return None
    needle = sender_address.strip().casefold()
    if not needle:
        return None
    try:
        if exclude_raw_item_id is not None:
            row = conn.execute(
                """SELECT 1 FROM raw_item r JOIN source s ON s.id = r.source_id
                   WHERE s.kind = 'outlook' AND r.id != ? AND LOWER(s.name) LIKE ?
                   LIMIT 1""",
                (int(exclude_raw_item_id), f"%{needle}%"),
            ).fetchone()
        else:
            row = conn.execute(
                """SELECT 1 FROM raw_item r JOIN source s ON s.id = r.source_id
                   WHERE s.kind = 'outlook' AND LOWER(s.name) LIKE ?
                   LIMIT 1""",
                (f"%{needle}%",),
            ).fetchone()
        return row is not None
    except sqlite3.Error:
        return None


def _extract_links(body: str, subject: str, meta: dict[str, Any], sender_domain: str) -> list[LinkFact]:
    raw_links: list[dict[str, str]] = []
    meta_links = phishing._links(meta)
    seen_pairs: set[tuple[str, str]] = set()
    for lk in meta_links:
        key = (lk["text"], lk["host"])
        if key not in seen_pairs:
            seen_pairs.add(key)
            raw_links.append(lk)
    for lk in phishing.links_from_text(f"{subject}\n{body}"):
        key = (lk["text"], lk["host"])
        if key not in seen_pairs and lk["host"] not in {r["host"] for r in raw_links}:
            seen_pairs.add(key)
            raw_links.append(lk)
        if len(raw_links) >= phishing.MAX_LINKS:
            break

    facts: list[LinkFact] = []
    for lk in raw_links[:phishing.MAX_LINKS]:
        host = lk["host"]
        shown = tuple(phishing.text_domains(lk["text"]))
        is_neutral = phishing.is_neutral_host(host)
        is_tracker = phishing.is_tracker_host(host)
        differs = False
        if shown and not is_neutral:
            same = any(
                d == host or phishing.registrable(d) == phishing.registrable(host) or phishing._under(host, d)
                for d in shown
            )
            if not same:
                if is_tracker and sender_domain and any(
                    phishing.registrable(d) == phishing.registrable(sender_domain) for d in shown
                ):
                    differs = False
                else:
                    differs = True
        facts.append(LinkFact(
            text=lk["text"],
            shown_domains=shown,
            real_host=host,
            scheme=lk["scheme"],
            differs=differs,
            is_ip=phishing._is_ip(host),
            is_tracker=is_tracker,
        ))
    return facts


def _extract_attachments(meta: dict[str, Any]) -> list[AttachmentFact]:
    out: list[AttachmentFact] = []
    raw_atts = meta.get("attachments") if isinstance(meta.get("attachments"), list) else []
    for att in raw_atts[:phishing.MAX_ATTACHMENTS]:
        if not isinstance(att, dict):
            continue
        name = str(att.get("name") or "").strip()
        if not name:
            continue
        inner = [str(x) for x in (att.get("inner") or [])][:50]
        parts = name.lower().rstrip(". ").split(".")
        ext = parts[-1].strip() if len(parts) > 1 else ""
        why = phishing.attachment_risk(name, inner)
        out.append(AttachmentFact(
            name=name[:120],
            ext=ext[:16],
            is_program_or_risky=why is not None,
            risk_reason=why or "",
        ))
    return out


def collect_facts(
    sender: str = "",
    subject: str = "",
    body: str = "",
    meta: dict[str, Any] | str | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    exclude_raw_item_id: int | None = None,
) -> MessageFacts:
    """Collect neutral facts about a message. Never opens links or attachments."""
    if isinstance(meta, str):
        try:
            parsed = json.loads(meta)
            meta_dict = parsed if isinstance(parsed, dict) else {}
        except ValueError:
            meta_dict = {}
    elif isinstance(meta, dict):
        meta_dict = meta
    else:
        meta_dict = {}

    sender_s = str(sender or "")
    subject_s = str(subject or "")
    body_s = str(body or "")[:phishing.MAX_TEXT]

    inner = phishing._forwarded_sender(subject_s, body_s)
    display, addr = parseaddr(inner or sender_s)
    addr = addr.strip().lower()
    sender_domain = phishing.clean_host(addr.rsplit("@", 1)[-1]) if "@" in addr else ""
    if not sender_domain and not inner:
        sender_domain = phishing.clean_host(meta_dict.get("from_domain"))

    reply_raw = str(meta_dict.get("reply_to") or meta_dict.get("reply_to_domain") or "").strip()
    _, reply_addr = parseaddr(reply_raw) if "@" in reply_raw else ("", "")
    reply_domain = phishing.clean_host(
        reply_addr.rsplit("@", 1)[-1] if "@" in reply_addr else meta_dict.get("reply_to_domain")
    )
    reply_differs = bool(
        reply_domain and sender_domain
        and phishing.registrable(reply_domain) != phishing.registrable(sender_domain)
    )

    links = _extract_links(body_s, subject_s, meta_dict, sender_domain)
    attachments = _extract_attachments(meta_dict)

    sig = phishing._injection_signal(f"{subject_s}\n{body_s}")
    has_hidden_ai = sig is not None and sig[0] == "hidden_instructions"
    hidden_ev = sig[1] if has_hidden_ai else ""

    has_mismatched = any(lk.differs and not lk.is_tracker for lk in links)
    has_program = any(att.is_program_or_risky for att in attachments)

    wrote_before = _sender_wrote_before(conn, addr, exclude_raw_item_id=exclude_raw_item_id)

    return MessageFacts(
        sender_display=display.strip()[:120],
        sender_address=addr[:160],
        sender_domain=sender_domain,
        reply_to_address=reply_addr.strip().lower()[:160],
        reply_to_domain=reply_domain,
        reply_to_differs=reply_differs,
        sender_wrote_before=wrote_before,
        links=tuple(links),
        attachments=tuple(attachments),
        has_mismatched_link=has_mismatched,
        has_program_attachment=has_program,
        has_hidden_ai_instructions=has_hidden_ai,
        hidden_ai_evidence=hidden_ev,
    )
