"""Gmail collector: PolyU Outlook auto-forwards to Gmail, so Gmail is the mail source.

Reads over IMAP (imap.gmail.com) with a Google app password that the owner puts in .env
themselves. Nothing else is installed and the mail goes straight from Google to this PC.

- Read-only: the folder is opened with readonly=True and bodies are fetched with BODY.PEEK,
  so messages are never marked read, moved or deleted.
- The search is a Gmail search string (X-GM-RAW), e.g. "newer_than:7d polyu.edu.hk".
- The app password is never logged; errors are reported by type only (see pipeline/collect.py).
- Very long bodies are capped (about 6000 tokens); the extractor splits the rest into chunks
  that fit the model's context.
"""
from __future__ import annotations

import email
import email.policy
import hashlib
import imaplib
import re
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from typing import Callable, Protocol

from secretary.collectors.attachments import extract_attachments_from_email
from secretary.collectors.base import FetchedPage
from secretary.textutil import estimate_tokens, longest_prefix_within

IMAP_HOST = "imap.gmail.com"
TOKEN_BUDGET = 6000  # safety cap; extract.py chunks long mail to fit the model's context
TRUNCATED_MARK = "\n[... rest of a very long message not read ...]"

_LIST_LINE = re.compile(r'\((?P<flags>[^)]*)\) "(?P<delim>[^"]*)" (?P<name>.+)')


# --- finance routing: bank / card / FPS / e-wallet mail belongs to the finance vault, not the campus pipeline
FINANCE_SENDER_DOMAINS = (
    "hsbc.com.hk", "hsbc.com", "hangseng.com", "bochk.com", "sc.com", "standardchartered.com",
    "citibank.com.hk", "citi.com", "payme.hsbc", "payme.hk", "octopus.com.hk", "alipayhk.com",
    "wechatpay.com.hk", "hkicl.com.hk",
)
_CAMPUS_SENDER_DOMAINS = ("polyu.edu.hk", "connect.polyu.hk")
_FINANCE_SUBJECT_RE = re.compile(
    r"(e-?statement|transaction alert|card alert|credit card|debit card|\bFPS\b|faster payment|payme|"
    r"(?:overdue|final notice|unpaid|outstanding)[^\n]{0,40}(?:invoice|bill|fee|tuition|payment)|\binvoice\b|"
    r"octopus|alipay\s?hk|wechat\s?pay|bank statement|bill (?:due|reminder)|payment (?:received|due))",
    re.IGNORECASE)


def is_finance_email(sender: str, subject: str) -> bool:
    """Heuristic: sender domain of a known HK bank/e-wallet, or a finance subject from a non-campus sender."""
    domain = parseaddr(sender)[1].rsplit("@", 1)[-1].lower()
    if any(domain == d or domain.endswith("." + d) for d in FINANCE_SENDER_DOMAINS):
        return True
    if any(domain == d or domain.endswith("." + d) for d in _CAMPUS_SENDER_DOMAINS):
        return False
    return bool(_FINANCE_SUBJECT_RE.search(subject))


def _default_finance_sink(page: "FetchedPage") -> None:
    """Hand a finance mail to the local finance vault (data/finance.db). Errors never break collection."""
    try:
        from secretary.pipeline import finance
        from secretary.store import finance_db
        conn = finance_db.connect()
        try:
            finance.handle_finance_email(
                conn, sender=page.source_name.split(":", 1)[-1], subject=page.title, body=page.body_text,
                external_id=page.external_id, today=page.received.date())
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - finance side must never break campus mail collection
        pass


class ImapLike(Protocol):
    def login(self, user: str, password: str): ...
    def list(self, directory: str = ..., pattern: str = ...): ...
    def select(self, mailbox: str = ..., readonly: bool = ...): ...
    def uid(self, command: str, *args): ...
    def logout(self): ...


def _clean_html_text(html: str) -> str:
    """Strip basic HTML tags and normalise whitespace."""
    text = re.sub(r"<style[\s\S]*?</style>", "", html, flags=re.IGNORECASE)
    text = re.sub(r"<script[\s\S]*?</script>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|tr|li|h\d)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
            .replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'"))
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def fit_to_budget(text: str, budget: int = TOKEN_BUDGET) -> str:
    if estimate_tokens(text) <= budget:
        return text
    return text[:longest_prefix_within(text, budget)].rstrip() + TRUNCATED_MARK


def _body_text(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (LookupError, UnicodeError):  # unknown or broken charset
        payload = part.get_payload(decode=True) or b""
        content = payload.decode("utf-8", errors="replace")
    if part.get_content_subtype() == "html":
        return _clean_html_text(content)
    return "\n".join(line.rstrip() for line in content.strip().splitlines())


def parse_email_bytes(raw: bytes, *, uid: str, now: datetime) -> FetchedPage:
    """One RFC 822 message -> FetchedPage (kind 'outlook': it was forwarded from PolyU Outlook)."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    subject = str(msg.get("Subject") or "").strip() or "No Subject"
    sender = str(msg.get("From") or "").strip() or "Unknown"

    received = now
    if msg.get("Date"):
        try:
            dt = parsedate_to_datetime(str(msg["Date"]))
            received = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            received = now

    body = _body_text(msg)
    attachments = extract_attachments_from_email(msg)
    if attachments:
        sections: list[str] = []
        for att in attachments:
            if att.text:
                sections.append(f"[Attachment: {att.filename}]\n{att.text}")
            if att.hidden_text_detected and att.hidden_fragments:
                hidden_blob = " ".join(att.hidden_fragments)[:500]
                sections.append(f"[Attachment Hidden Text: {att.filename}]\n{hidden_blob}")
        if sections:
            body = (body + "\n\n" + "\n\n".join(sections)).strip()

    key = str(msg.get("Message-ID") or "").strip() or f"uid:{uid}"
    return FetchedPage(
        kind="outlook",
        source_name=f"outlook:{sender}",
        external_id="email_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16],
        title=subject,
        body_text=fit_to_budget(body),
        url=None,
        received=received,
    )


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _all_mail_folder(imap: ImapLike) -> str:
    """The folder flagged \\All ('All Mail', whatever the account's language), else INBOX."""
    typ, lines = imap.list()
    if typ == "OK":
        for line in lines or []:
            m = _LIST_LINE.match(line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line))
            if m and "\\All" in m.group("flags").split():
                name = m.group("name").strip()
                return name if name.startswith('"') else _quote(name)
    return "INBOX"


def collect_gmail_messages(*, address: str, app_password: str, query: str, max_results: int,
                           now: datetime,
                           imap_factory: Callable[[str], ImapLike] | None = None,
                           finance_sink: Callable[[FetchedPage], None] | None = None) -> list[FetchedPage]:
    """Newest max_results messages matching the Gmail search `query`, newest first.

    Bank/card/FPS/e-wallet mail (see is_finance_email) is handed to `finance_sink` (default: the local
    finance vault) and is NOT returned, so it never reaches the campus pipeline or its LLM prompts."""
    if not query.isascii():
        raise ValueError("GMAIL_QUERY must be plain ASCII")
    imap = (imap_factory or imaplib.IMAP4_SSL)(IMAP_HOST)
    try:
        imap.login(address, app_password)
        typ, _ = imap.select(_all_mail_folder(imap), readonly=True)
        if typ != "OK":
            raise imaplib.IMAP4.error("could not open the mail folder")
        typ, data = imap.uid("SEARCH", "X-GM-RAW", _quote(query))
        if typ != "OK":
            raise imaplib.IMAP4.error("search failed")
        uids = (data[0] or b"").split() if data else []
        pages: list[FetchedPage] = []
        for uid in reversed(uids[-max_results:]):
            typ, parts = imap.uid("FETCH", uid, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts or [] if isinstance(p, tuple) and len(p) > 1), None)
            if typ != "OK" or not raw:
                continue
            page = parse_email_bytes(raw, uid=uid.decode("ascii", "replace"), now=now)
            if is_finance_email(page.source_name.split(":", 1)[-1], page.title):
                (finance_sink or _default_finance_sink)(page)
                continue
            pages.append(page)
        return pages
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001 - the connection may already be closed
            pass
