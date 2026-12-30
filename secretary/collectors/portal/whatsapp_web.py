"""WhatsApp Web: read-only collector in the owner's signed-in Agent Chrome.

No passwords or tokens are stored: the owner scans the WhatsApp Web QR code once in Agent Chrome.
This reader uses ReadOnlyPage (GET-only navigations, host-pinned to web.whatsapp.com, never types,
submits, sends, deletes, or forwards). Every chat message passes through strip_hidden_content and
hide_codes (so 2FA/OTP codes never enter SQLite), and document/file cards (including .bat/.exe/.apk
malware attachments) are captured in both meta["attachments"] and the message body so Deskside's
deterministic scam checker and AgentGraph catch them automatically.
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime
from html.parser import HTMLParser
from typing import Iterable

from secretary.codes.detect import hide_codes
from secretary.collectors.base import FetchedPage
from secretary.collectors.cdp import SessionExpired, quiet_tab
from secretary.collectors.portal.readonly import ElementMissing, NavigationRefused, ReadOnlyPage
from secretary.collectors.sites import WHATSAPP_HOSTS, SiteRunReport
from secretary.safety import phishing
from secretary.safety.untrusted import strip_hidden_content

MAX_CHATS = 20
MAX_BODY_CHARS = 24_000

_SIGNED_OUT_RE = re.compile(
    r"log\s*in\s*to\s*whatsapp|use\s*whatsapp\s*on\s*your\s*computer|"
    r"scan\s*(?:the\s*)?qr\s*code|link\s*with\s*phone\s*number|"
    r"在電腦上使用\s*whatsapp|掃描\s*qr|連結裝置",
    re.I,
)
_PRE_PLAIN_RE = re.compile(r"^\[([^\]]{4,40})\]\s*([^:]{1,80}):\s*")
_FILE_NAME_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\-])([\w\u3400-\u9fff\u4e00-\u9fff\-()]{1,80}?\.(?:[a-z0-9]{2,5}\.)?"
    r"(?:bat|cmd|exe|scr|vbs|vbe|ps1|lnk|msi|hta|wsf|pif|reg|dll|apk|jar|iso|img|jse|"
    r"pdf|docx?|xlsx?|pptx?|zip|rar|7z|csv|ics|txt))(?![A-Za-z0-9_])",
    re.I,
)
_URL_STRIP_RE = re.compile(r"https?://\S+|www\.\S+", re.I)


def is_whatsapp_signed_out(html: str) -> bool:
    """True when WhatsApp Web is showing the QR / link-device sign-in screen."""
    raw = (html or "")[:200_000]
    if not raw.strip():
        return False
    if 'data-ref="' in raw and "pane-side" not in raw:
        return True
    if _SIGNED_OUT_RE.search(raw) and "pane-side" not in raw:
        return True
    return False


# ---------------------------------------------------------------- page parsing (pure)


class _ChatRowParser(HTMLParser):
    """Extract chat list items from WhatsApp Web's sidebar (#pane-side or role=listitem/row)."""

    _VOID = ("br", "img", "input", "meta", "link", "hr", "wbr", "source", "area", "col")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict] = []
        self._stack: list[dict | None] = []

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        a = {k: (v or "") for k, v in attrs}
        row = None
        role = a.get("role", "").lower()
        testid = a.get("data-testid", "").lower()
        if role in ("listitem", "row") or testid == "cell-frame-container":
            row = {"title": "", "texts": [], "unread": False}
        if tag in self._VOID:
            if row:
                self.rows.append(row)
            return
        self._stack.append(row)
        # Capture chat title from <span title="..."> inside an active row
        active = next((r for r in reversed(self._stack) if r is not None), None)
        if active is not None:
            t = a.get("title", "").strip()
            if tag == "span" and t and not active["title"] and a.get("dir") in ("auto", "ltr", "rtl", ""):
                active["title"] = t
            aria = a.get("aria-label", "").casefold()
            if "unread" in aria or "未讀" in aria or testid == "icon-unread-count":
                active["unread"] = True

    def handle_startendtag(self, tag, attrs):  # noqa: ANN001
        self.handle_starttag(tag, attrs)
        if tag not in self._VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):  # noqa: ANN001
        if self._stack:
            row = self._stack.pop()
            if row is not None:
                self.rows.append(row)

    def handle_data(self, data):  # noqa: ANN001
        txt = " ".join((data or "").split())
        if not txt:
            return
        for r in self._stack:
            if r is not None:
                r["texts"].append(txt)


def chat_rows(html: str) -> list[dict]:
    """Return deduplicated chat rows [{"title", "preview", "unread"}] in sidebar order."""
    cleaned, _f, _h = strip_hidden_content(html or "")
    p = _ChatRowParser()
    try:
        p.feed(cleaned)
        p.close()
    except Exception:  # noqa: BLE001
        pass
    p.rows.extend(r for r in p._stack if r is not None)
    out, seen = [], set()
    for r in p.rows:
        title = " ".join((r["title"] or (r["texts"][0] if r["texts"] else "")).split())[:120]
        if not title:
            continue
        key = title.casefold()
        if key in seen:
            continue
        seen.add(key)
        preview = " ".join(r["texts"])[:400]
        out.append({"title": title, "preview": preview, "unread": bool(r["unread"])})
    return out


class _ChatPaneParser(HTMLParser):
    """Extract messages, links, and file/document attachments from an open WhatsApp Web chat."""

    _VOID = ("br", "img", "input", "meta", "link", "hr", "wbr", "source", "area", "col")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.messages: list[dict] = []
        self.links: list[tuple[str, str]] = []
        self.attachments: list[str] = []
        self._msg_stack: list[dict | None] = []
        self._link: dict | None = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        a = {k: (v or "") for k, v in attrs}
        if tag in ("script", "style", "noscript"):
            self._skip += 1
            return
        if self._skip:
            return
        msg = None
        cls = a.get("class", "")
        testid = a.get("data-testid", "").lower()
        pre_plain = a.get("data-pre-plain-text", "")
        is_msg_box = (
            testid == "msg-container"
            or "message-in" in cls
            or "message-out" in cls
            or bool(pre_plain)
        )
        # Avoid nesting a duplicate message container inside an already-open one
        already_in = any(m is not None for m in self._msg_stack)
        if is_msg_box and not already_in:
            msg = {"meta": pre_plain, "direction": "out" if "message-out" in cls else "in", "texts": [], "files": []}
        elif pre_plain and already_in:
            active = next(m for m in reversed(self._msg_stack) if m is not None)
            if not active["meta"]:
                active["meta"] = pre_plain

        # Capture document/file names from title / aria-label / download attributes
        for attr_val in (a.get("title", ""), a.get("aria-label", ""), a.get("download", "")):
            if not attr_val:
                continue
            for m in _FILE_NAME_RE.finditer(_URL_STRIP_RE.sub(" ", attr_val)):
                fname = m.group(1).strip(" \"'()[]<>")
                if fname and fname not in self.attachments:
                    self.attachments.append(fname)
                active = msg or next((x for x in reversed(self._msg_stack) if x is not None), None)
                if active is not None and fname and fname not in active["files"]:
                    active["files"].append(fname)

        if tag == "a" and a.get("href"):
            self._link = {"href": a["href"], "text": []}

        if tag in self._VOID:
            if msg:
                self.messages.append(msg)
            return
        self._msg_stack.append(msg)

    def handle_startendtag(self, tag, attrs):  # noqa: ANN001
        self.handle_starttag(tag, attrs)
        if tag not in self._VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag == "a" and self._link is not None:
            self.links.append((" ".join(self._link["text"]).strip(), self._link["href"]))
            self._link = None
        if self._msg_stack:
            msg = self._msg_stack.pop()
            if msg is not None:
                self.messages.append(msg)

    def handle_data(self, data):  # noqa: ANN001
        if self._skip:
            return
        txt = " ".join((data or "").split())
        if not txt:
            return
        if self._link is not None:
            self._link["text"].append(txt)
        active = next((m for m in reversed(self._msg_stack) if m is not None), None)
        if active is not None:
            active["texts"].append(txt)
            for m in _FILE_NAME_RE.finditer(_URL_STRIP_RE.sub(" ", txt)):
                fname = m.group(1).strip(" \"'()[]<>")
                if fname and fname not in self.attachments:
                    self.attachments.append(fname)
                if fname and fname not in active["files"]:
                    active["files"].append(fname)


def parse_chat_pane(html: str, *, chat_title: str, url: str, now: datetime) -> FetchedPage | None:
    """Convert an open WhatsApp Web chat pane HTML into a FetchedPage (pure, offline-testable)."""
    cleaned, _f, _h = strip_hidden_content(html or "")
    p = _ChatPaneParser()
    try:
        p.feed(cleaned)
        p.close()
    except Exception:  # noqa: BLE001
        pass
    p.messages.extend(m for m in p._msg_stack if m is not None)

    lines: list[str] = []
    for m in p.messages:
        body_part = " ".join(m["texts"]).strip()
        file_tags = " ".join(f"[Attachment: {fn}]" for fn in m["files"] if fn not in body_part)
        combined = " ".join(x for x in (body_part, file_tags) if x).strip()
        if not combined:
            continue
        prefix = ""
        pm = _PRE_PLAIN_RE.match(m["meta"] or "")
        if pm:
            prefix = f"[{pm.group(1)}] {pm.group(2).strip()}: "
        lines.append(f"{prefix}{combined}")

    if not lines:
        return None

    raw_body = "\n".join(lines)[:MAX_BODY_CHARS]
    safe_title, safe_body = hide_codes((chat_title or "WhatsApp chat").strip()[:120], raw_body)

    # Collect links and structured attachments for message_facts / scam_check
    links_meta: list[dict[str, str]] = []
    for txt, href in p.links[:phishing.MAX_LINKS]:
        parsed_links = phishing.links_from_text(href)
        if parsed_links:
            lk = dict(parsed_links[0])
            if txt:
                lk["text"] = txt[:200]
            links_meta.append(lk)

    attachments_meta = [{"name": fn[:120], "inner": []} for fn in p.attachments[:phishing.MAX_ATTACHMENTS]]
    digest = hashlib.sha256(f"{safe_title}\n{safe_body}".encode("utf-8", errors="ignore")).hexdigest()[:16]

    return FetchedPage(
        kind="whatsapp",
        source_name=f"whatsapp:{safe_title}",
        external_id=f"wa:{digest}",
        title=f"WhatsApp: {safe_title}",
        body_text=safe_body,
        url=url or "https://web.whatsapp.com/",
        received=now,
        meta={
            "read_by": "whatsapp_web",
            "chat": safe_title,
            "links": links_meta,
            "attachments": attachments_meta,
        },
    )


def collect_whatsapp_web(
    browser,
    *,
    now: datetime,
    start_url: str = "https://web.whatsapp.com/",
    base_url: str = "",
    report: SiteRunReport | None = None,
    deadline: float | None = None,
    signin_hosts: Iterable[str] = (),
    site_hosts: Iterable[str] = (),
    page_budget: int = 40,
    time_limit_s: int = 90,
    max_chats: int = MAX_CHATS,
    **_ignored,
) -> list[FetchedPage]:
    """Read recent WhatsApp Web chats in the owner's signed-in Agent Chrome (strictly read-only)."""
    hosts = tuple(dict.fromkeys([*WHATSAPP_HOSTS, *(site_hosts or ())]))
    url = start_url or base_url or "https://web.whatsapp.com/"
    end_at = deadline if deadline is not None else (time.monotonic() + time_limit_s)
    pages: list[FetchedPage] = []

    with quiet_tab(browser, hosts) as raw_page:
        ro = ReadOnlyPage(
            raw_page,
            allowed_hosts=hosts,
            signin_hosts=tuple(signin_hosts or ()),
            page_budget=page_budget,
            deadline=end_at,
        )
        try:
            ro.goto(url)
        except NavigationRefused:
            return []

        html = ro.html()
        if is_whatsapp_signed_out(html):
            raise SessionExpired("WhatsApp Web needs QR sign-in in Agent Chrome.", url=url)

        rows = chat_rows(html)[: min(max_chats, max(1, page_budget - 1))]
        for row in rows:
            if time.monotonic() >= end_at:
                if report is not None:
                    report.time_limit_hit = True
                break
            title = row["title"]
            # Click chat row by exact title attribute inside the sidebar (never types or sends)
            escaped = title.replace("\\", "\\\\").replace('"', '\\"')
            selector = f'#pane-side span[title="{escaped}"]'
            try:
                ro.click(selector)
            except (ElementMissing, NavigationRefused):
                continue
            pane_html = ro.html()
            if is_whatsapp_signed_out(pane_html):
                raise SessionExpired("WhatsApp Web signed out during read.", url=url)
            fp = parse_chat_pane(pane_html, chat_title=title, url=url, now=now)
            if fp is not None:
                pages.append(fp)

    return pages
