"""Collect plain, verifiable facts about a message without judging it.

Pure and deterministic (plus an optional read-only SQLite lookup for whether this sender has
written before). Nothing is ever opened, fetched, or executed. Reuses the link, host,
attachment, and hidden-AI-instruction helpers from `secretary.safety.phishing`.
"""
from __future__ import annotations

import json
import re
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
    has_obfuscated_command: bool = False
    obfuscated_command_evidence: str = ""

    def format_for_prompt(self) -> str:
        """Unusual factual findings placed OUTSIDE wrap_untrusted in the scam-check prompt.

        Returns an empty string when nothing unusual was found (never emits routine
        boilerplate like 'Sender: not provided', 'first time seen', or 'Links: none').
        """
        items: list[str] = []

        if self.reply_to_domain and self.reply_to_differs:
            items.append(f"- Reply-To domain: {self.reply_to_domain} (different domain from sender)")

        unusual_links: list[str] = []
        for lk in self.links[:10]:
            flags: list[str] = []
            if lk.differs:
                flags.append("SHOWN DOMAIN DIFFERS FROM REAL DESTINATION")
            if lk.is_ip:
                flags.append("bare IP address")
            if lk.is_tracker:
                flags.append("shortener/tracker")
            if not flags:
                continue
            shown = ", ".join(lk.shown_domains) if lk.shown_domains else "(no domain in link text)"
            unusual_links.append(
                f"  * text shows: {shown} -> real destination host: {lk.real_host} ({lk.scheme}) [{' ; '.join(flags)}]"
            )
        if unusual_links:
            items.append(f"- Unusual links ({len(unusual_links)}):")
            items.extend(unusual_links)

        risky_atts = [att for att in self.attachments[:10] if att.is_program_or_risky]
        if risky_atts:
            items.append(f"- Risky attachments ({len(risky_atts)}):")
            for att in risky_atts:
                items.append(f"  * {att.name} (type: .{att.ext or 'none'}) [RISKY: {att.risk_reason}]")

        if self.has_hidden_ai_instructions:
            items.append("- Hidden or AI-directed instructions detected by code: yes")

        if self.has_obfuscated_command:
            items.append(f"- Disguised Windows command detected by code: {self.obfuscated_command_evidence[:120]}")

        if not items:
            return ""
        return "\n".join(["Unusual message facts (collected by code; nothing was opened or fetched):", *items])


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


def _extract_links(body: str, subject: str, meta: dict[str, Any], sender_domain: str,
                   known_domains: frozenset[str] = frozenset()) -> list[LinkFact]:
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
            if not same and phishing.registrable(host) in known_domains:
                same = True  # an organisation's own click counter: the link still goes to a website the owner uses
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


# Risky executable/script/installer extensions that scammers send over WhatsApp, SMS, or email
# (excludes web page extensions like .html/.htm/.com/.js to avoid false positives on URLs/domains).
_TEXT_RISKY_EXTS = (
    "bat|cmd|exe|scr|vbs|vbe|ps1|lnk|msi|hta|wsf|pif|reg|dll|apk|jar|iso|img|jse"
)
_URL_STRIP_RE = re.compile(r"https?://\S+|www\.\S+|\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}\b", re.I)
_TEXT_FILE_RE = re.compile(
    rf"(?<![A-Za-z0-9_./\\-])([\w\u3400-\u9fff\u4e00-\u9fff\-\(\)]{{1,80}}?\.(?:[a-z0-9]{{2,5}}\.)?(?:{_TEXT_RISKY_EXTS}))(?![A-Za-z0-9_])",
    re.I,
)


def _extract_text_attachments(subject: str, body: str, existing: list[AttachmentFact]) -> list[AttachmentFact]:
    """Detect dangerous executable/script filenames mentioned in chat text, WhatsApp file cards, or OCR."""
    cleaned = _URL_STRIP_RE.sub(" ", f"{subject}\n{body}")
    seen = {a.name.casefold() for a in existing}
    out: list[AttachmentFact] = []
    for m in _TEXT_FILE_RE.finditer(cleaned):
        raw_name = m.group(1).strip(" \t\r\n\"'()[]<>「」『』,;:!?")
        if not raw_name or len(raw_name) > 120:
            continue
        key = raw_name.casefold()
        if key in seen:
            continue
        why = phishing.attachment_risk(raw_name)
        if not why:
            continue
        seen.add(key)
        parts = raw_name.lower().rstrip(". ").split(".")
        ext = parts[-1].strip() if len(parts) > 1 else ""
        out.append(AttachmentFact(
            name=raw_name[:120],
            ext=ext[:16],
            is_program_or_risky=True,
            risk_reason=why,
        ))
        if len(existing) + len(out) >= phishing.MAX_ATTACHMENTS:
            break
    return out


# Disguised Windows shell/PowerShell payload patterns (Freefall U1.6 clean-room rules)
_OBFUSCATED_CMD_PATTERNS: tuple[re.Pattern[str], ...] = (
    # cmd caret-split dangerous verbs, e.g. d^el, p^owershell, c^md, m^shta, c^ertutil, r^undll32
    re.compile(
        r"\b(?="
        r"[a-z0-9]*\^[a-z0-9]+"
        r")"
        r"(?:d\^?e\^?l|e\^?r\^?a\^?s\^?e|c\^?m\^?d|p\^?o\^?w\^?e\^?r\^?s\^?h\^?e\^?l\^?l"
        r"|m\^?s\^?h\^?t\^?a|c\^?e\^?r\^?t\^?u\^?t\^?i\^?l|r\^?u\^?n\^?d\^?l\^?l\^?3\^?2|c\^?u\^?r\^?l)\b",
        re.I,
    ),
    # PowerShell backtick-split execution/delete verbs, e.g. i`ex, r`m, p`owershell, i`nvoke-expression
    re.compile(
        r"\b(?="
        r"[a-z0-9-]*`[a-z0-9-]+"
        r")"
        r"(?:i`?e`?x|r`?m|p`?o`?w`?e`?r`?s`?h`?e`?l`?l|i`?n`?v`?o`?k`?e-?e`?x`?p`?r`?e`?s`?s`?i`?o`?n"
        r"|r`?e`?m`?o`?v`?e-?i`?t`?e`?m)\b",
        re.I,
    ),
    # %COMSPEC% /c or $env:ComSpec indirect shell invocation
    re.compile(r"%comspec%\s*(?:/c|/k)\b|\$env:comspec\b", re.I),
    # PowerShell short/full -EncodedCommand with base64-like payload
    re.compile(
        r"(?:powershell(?:\.exe)?|pwsh(?:\.exe)?|-(?:w|windowstyle)\s+hidden|-(?:nop|noprofile)|-(?:ep|executionpolicy)\s+bypass)"
        r"[^\n]{0,120}\s-(?:e|ec|en|enc|enco|encod|encode|encoded|encodedcommand)\s+[A-Za-z0-9+/=]{16,}",
        re.I,
    ),
)


def detect_obfuscated_command(text: str) -> str:
    """Return a short matched snippet if `text` contains a disguised Windows shell/PowerShell payload, else ''."""
    if not text:
        return ""
    sample = text[:phishing.MAX_TEXT]
    for pat in _OBFUSCATED_CMD_PATTERNS:
        m = pat.search(sample)
        if m:
            return " ".join(m.group(0).split())[:160]
    return ""


def collect_facts(
    sender: str = "",
    subject: str = "",
    body: str = "",
    meta: dict[str, Any] | str | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    exclude_raw_item_id: int | None = None,
    known_domains: frozenset[str] = frozenset(),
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

    links = _extract_links(body_s, subject_s, meta_dict, sender_domain, known_domains)
    attachments = _extract_attachments(meta_dict)
    attachments.extend(_extract_text_attachments(subject_s, body_s, attachments))

    sig = phishing._injection_signal(f"{subject_s}\n{body_s}")
    has_hidden_ai = sig is not None and sig[0] == "hidden_instructions"
    hidden_ev = sig[1] if has_hidden_ai else ""

    obf_ev = detect_obfuscated_command(f"{subject_s}\n{body_s}")
    has_obf = bool(obf_ev)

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
        has_obfuscated_command=has_obf,
        obfuscated_command_evidence=obf_ev,
    )
