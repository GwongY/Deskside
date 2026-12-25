"""Gmail collector: PolyU Outlook auto-forwards to Gmail, so Gmail is the mail source.

Reads over IMAP (imap.gmail.com) with a Google app password that the owner pastes in Settings -> Mail account
(sealed on this PC; .env still works). Nothing else is installed and the mail goes straight from Google to this PC.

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
import io
import re
import zipfile
from html.parser import HTMLParser
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from typing import Callable, Protocol

from secretary.codes.detect import hide_codes
from secretary.collectors.attachments import extract_attachments_from_email
from secretary.collectors.base import FetchedPage
from secretary.safety import mail_clean, phishing
from secretary.safety.untrusted import strip_hidden_content
from secretary.textutil import estimate_tokens, longest_prefix_within

IMAP_HOST = "imap.gmail.com"
_MSGID_RE = re.compile(r"[^\x21-\x7e]")  # a Message-ID is printable ASCII with no spaces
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


# "<span>2</span><span>3 January" is shown as "23 January". Only digits are joined: a mail whose text changes is read
# again and its saved items are replaced, so no more of the text may change than that.
_SPLIT_NUMBER_RE = re.compile(r"(?<=\d)(?:</?(?:span|b|i|u|em|strong|font|o:p)(?:\s[^<>]*)?>)+(?=\d)", re.I)


def _clean_html_text(html: str) -> str:
    """Strip basic HTML tags and normalise whitespace. Active and tracking content (scripts, frames, forms,
    remote images, event handlers, script links) is removed first by `safety/mail_clean.clean_html`."""
    html, _report = mail_clean.clean_html(html)
    html = _SPLIT_NUMBER_RE.sub("", html)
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


class _AnchorCollector(HTMLParser):
    """(visible text, href) of every <a> in an HTML body. Nothing is fetched or rendered."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.anchors: list[tuple[str, str]] = []
        self._open: list[list] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._open.append([dict(attrs).get("href") or "", []])
        elif tag == "img" and self._open:
            self._open[-1][1].append(dict(attrs).get("alt") or "")

    def handle_data(self, data: str) -> None:
        if self._open:
            self._open[-1][1].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._open:
            href, parts = self._open.pop()
            self.anchors.append((" ".join(parts), href))


MAX_HTML_FOR_LINKS = 2 * 1024 * 1024
MAX_ZIP_BYTES = 5 * 1024 * 1024


def _part_text(part: EmailMessage) -> str:
    try:
        return str(part.get_content())
    except (LookupError, UnicodeError):
        return (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace")


_UNSUB_WORDS = ("unsubscribe", "opt out", "opt-out", "取消訂閱", "取消订阅", "退訂", "退订")
_LIST_UNSUB_RE = re.compile(r"<\s*([^>\s]+)\s*>")
MAX_UNSUB_URL = 500


def _unsubscribe_info(msg: EmailMessage, anchors: list[tuple[str, str]]) -> dict | None:
    """How to leave a mailing list (docs/LOYAL_UPGRADES_SPEC.md B1): the List-Unsubscribe header first, else an
    unsubscribe link in the body. Stored for the promo cleanup card; never fetched, never sent to."""
    url = mailto = ""
    source = ""
    try:
        header = str(msg.get("List-Unsubscribe") or "")
    except Exception:  # noqa: BLE001 - a malformed header must not stop the mail from being read
        header = ""
    for target in _LIST_UNSUB_RE.findall(header):
        low = target.lower()
        if low.startswith("https://") and not url and len(target) <= MAX_UNSUB_URL:
            url, source = target, "header"
        elif low.startswith("mailto:") and not mailto:
            addr = target[7:].split("?", 1)[0].strip()
            if "@" in addr and len(addr) <= 254:
                mailto, source = addr, source or "header"
    if not url:
        for text, href in anchors:
            blob = f"{text} {href}".lower()
            if any(w in blob for w in _UNSUB_WORDS) and href.lower().startswith("https://") \
                    and len(href) <= MAX_UNSUB_URL:
                url, source = href, source or "body"
                break
    if not url and not mailto:
        return None
    return {"url": url or None, "mailto": mailto or None, "source": source}


def _mail_meta(msg: EmailMessage, sender: str, plain_body: str) -> dict:
    """What a warning needs but the body text no longer shows: each link as (visible text, host, scheme),
    the Reply-To domain and attachment file names (with the file names inside a .zip). Nothing is fetched
    and no attachment is opened beyond reading a zip's file list."""
    links: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def keep(rec: dict[str, str] | None) -> None:
        if rec and (rec["text"], rec["host"]) not in seen and len(links) < phishing.MAX_LINKS:
            seen.add((rec["text"], rec["host"]))
            links.append(rec)

    html_part = msg.get_body(preferencelist=("html",))
    anchors: list[tuple[str, str]] = []
    if html_part is not None:
        collector = _AnchorCollector()
        try:
            collector.feed(_part_text(html_part)[:MAX_HTML_FOR_LINKS])
            collector.close()
        except Exception:  # noqa: BLE001 - broken HTML: keep the anchors read so far
            pass
        anchors = list(collector.anchors)
        for text, href in collector.anchors:
            keep(phishing.link_record(text, href))
    else:
        for rec in phishing.links_from_text(plain_body):
            keep(rec)

    attachments: list[dict] = []
    for part in msg.walk():
        if part.is_multipart() or len(attachments) >= phishing.MAX_ATTACHMENTS:
            continue
        try:
            name = str(part.get_filename() or "").strip()
        except Exception:  # noqa: BLE001 - a malformed header must not stop the mail from being read
            name = ""
        if not name:
            continue
        entry: dict = {"name": name[:120], "inner": []}
        if name.lower().endswith(".zip") or part.get_content_type() == "application/zip":
            try:
                data = part.get_payload(decode=True)
                if isinstance(data, (bytes, bytearray)) and len(data) <= MAX_ZIP_BYTES:
                    with zipfile.ZipFile(io.BytesIO(bytes(data))) as zf:
                        entry["inner"] = [n[:120] for n in zf.namelist()[:50]]
            except Exception:  # noqa: BLE001 - not a readable zip: the name alone is kept
                pass
        attachments.append(entry)

    reply_to = ""
    try:
        reply_to = parseaddr(str(msg.get("Reply-To") or ""))[1].rsplit("@", 1)[-1]
    except Exception:  # noqa: BLE001
        reply_to = ""
    to_addresses: list[str] = []
    for hdr in ("Delivered-To", "X-Forwarded-To", "To"):
        try:
            raw_hdr = str(msg.get(hdr) or "")
        except Exception:  # noqa: BLE001
            raw_hdr = ""
        if not raw_hdr:
            continue
        addr = parseaddr(raw_hdr)[1].strip().lower()
        if "@" in addr and addr not in to_addresses and len(to_addresses) < 3:
            to_addresses.append(addr[:254])
    from_addr = parseaddr(sender)[1]
    cleaning = None
    if html_part is not None:
        try:
            html = _part_text(html_part)[:MAX_HTML_FOR_LINKS]
            _cleaned, report = mail_clean.clean_html(html)
            _text, _frags, hidden_hits = strip_hidden_content(html)
            cleaning = {**report.as_dict(), "hidden_instructions": int(hidden_hits)}
        except Exception:  # noqa: BLE001 - the report is for display; a broken mail is still read
            cleaning = None
    return {"v": 1,
            "cleaning": cleaning,
            "unsubscribe": _unsubscribe_info(msg, anchors),
            "to_addresses": to_addresses,
            "from_domain": phishing.clean_host(from_addr.rsplit("@", 1)[-1]) if "@" in from_addr else "",
            "reply_to_domain": phishing.clean_host(reply_to) or None,
            "links": links, "attachments": attachments,
            # the mail's own id, so an archive the owner approves finds exactly this message in Gmail
            "message_id": _MSGID_RE.sub("", str(msg.get("Message-ID") or "").strip())[:300] or None}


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

    subject, body = hide_codes(subject, body)
    key = str(msg.get("Message-ID") or "").strip() or f"uid:{uid}"
    return FetchedPage(
        kind="outlook",
        source_name=f"outlook:{sender}",
        external_id="email_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16],
        title=subject,
        body_text=fit_to_budget(body),
        url=None,
        received=received,
        meta=_mail_meta(msg, sender, body),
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


def test_login(address: str, app_password: str, *,
               imap_factory: Callable[[str], ImapLike] | None = None) -> tuple[bool, str]:
    """Settings -> Mail account -> Test connection: sign in to Gmail's IMAP server read-only, open All Mail, sign
    out. Reads no message. The answer is a plain sentence; it never holds the password or Google's raw error."""
    try:
        imap = (imap_factory or imaplib.IMAP4_SSL)(IMAP_HOST)
    except (OSError, imaplib.IMAP4.error):
        return False, "Could not reach Gmail. Check this PC's internet connection, then try again."
    try:
        try:
            imap.login(address, "".join((app_password or "").split()))
        except imaplib.IMAP4.error as exc:
            low = str(exc).lower()
            if "web login required" in low or "application-specific password" in low:
                return False, ("Google wants an app password here, not your normal password. Make one in your Google "
                               "Account: Security, 2-Step Verification, App passwords.")
            if "imap" in low and ("disabled" in low or "not enabled" in low):
                return False, "IMAP is off for this Gmail. In Gmail: Settings, Forwarding and POP/IMAP, Enable IMAP."
            return False, ("Google refused this address or app password. Check the address, and make a new app "
                           "password if you are not sure (Security, 2-Step Verification, App passwords).")
        try:
            typ, _ = imap.select(_all_mail_folder(imap), readonly=True)
        except imaplib.IMAP4.error:
            typ = "NO"
        if typ != "OK":
            return False, "Signed in, but All Mail could not be opened. In Gmail, check that IMAP is enabled."
        return True, "Connected to Gmail. I can read your mail (read-only); nothing is marked read or moved."
    except OSError:
        return False, "The connection to Gmail broke off. Check the internet connection, then try again."
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001 - the connection may already be closed
            pass


def archive_message(address: str, app_password: str, message_id: str, *,
                    imap_factory: Callable[[str], ImapLike] | None = None) -> tuple[bool, str]:
    """Archive one message the owner approved on a card: Gmail's Inbox label is taken off, so it leaves the inbox
    and stays in All Mail. Nothing is deleted, moved to Trash, marked read or sent. It acts only when the search by
    the mail's own Message-ID finds exactly one message. The answer is a plain sentence (no Google error)."""
    mid = _MSGID_RE.sub("", message_id or "")
    if not mid or '"' in mid or len(mid) > 300:
        return False, "This mail has no id I can use to find it in Gmail, so nothing was changed."
    try:
        imap = (imap_factory or imaplib.IMAP4_SSL)(IMAP_HOST)
    except (OSError, imaplib.IMAP4.error):
        return False, "Could not reach Gmail. Nothing was changed."
    try:
        imap.login(address, "".join((app_password or "").split()))
        typ, _ = imap.select(_all_mail_folder(imap), readonly=False)
        if typ != "OK":
            return False, "Gmail's All Mail could not be opened. Nothing was changed."
        typ, data = imap.uid("SEARCH", "X-GM-RAW", _quote("rfc822msgid:" + mid))
        uids = (data[0] or b"").split() if typ == "OK" and data else []
        if len(uids) != 1:
            return False, ("I could not find exactly one matching mail in Gmail, so nothing was changed."
                           if uids else "That mail is no longer in Gmail, so nothing was changed.")
        typ, _ = imap.uid("STORE", uids[0], "-X-GM-LABELS", "(\\Inbox)")
        if typ != "OK":
            return False, "Gmail did not take the change. Nothing else was changed."
        return True, "Archived in Gmail: it left your inbox and is still in All Mail (nothing was deleted)."
    except imaplib.IMAP4.error:
        return False, "Google refused the sign-in or the change. Check Settings -> Mail account. Nothing was changed."
    except OSError:
        return False, "The connection to Gmail broke off. Nothing was changed."
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001 - the connection may already be closed
            pass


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
