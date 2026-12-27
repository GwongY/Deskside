"""Outlook on the web: the student's own mailbox, read in the Agent Chrome where they signed in themselves.

No forwarding and no app password: any school or work account (outlook.office.com) or a personal one
(outlook.live.com) is read in the browser, the same way the other school sites are.

Read only, like every portal read (readonly.ReadOnlyPage), with one narrow exception. Outlook's web app asks its
server for the mail list and for each message with POST requests, so this reader lets through a POST only when
it is a background request (never a navigation) to the site's own host, to Outlook's service endpoint, naming
exactly one action from READ_ACTIONS (list folders, list messages, get one message). Every other action is
aborted in the browser: sending, replying, deleting, moving, flagging, marking read, changing settings, and any
action name Outlook adds later. A change on Outlook's side therefore fails closed: the reader reads less, it
never writes. Opening a message in the reading pane normally marks it read; that request is one of the aborted
ones, so the student's unread mail stays unread.

Each message row (role=option, with Outlook's conversation id) is opened by that id, and the reading pane's text
becomes one FetchedPage of kind "outlook", the same kind as mail read over IMAP, so the promo, phishing, mute and
injection checks all run on it. Nothing is typed and no password is seen: when Outlook asks for a sign-in the run
stops with SessionExpired and the student signs in in Agent Chrome.

The page structure (row and pane markers, READ_ACTIONS) was written from Outlook's public web app and must be
checked on a signed-in Agent Chrome before it is relied on (docs/HANDOFF.md).
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime
from html.parser import HTMLParser
from typing import Callable, Iterable
from urllib.parse import parse_qs, urlsplit

from secretary.codes.detect import hide_codes
from secretary.collectors.base import FetchedPage
from secretary.collectors.cdp import SessionExpired, host_matches, quiet_tab
from secretary.collectors.portal.readonly import ElementMissing, NavigationRefused, ReadOnlyPage
from secretary.collectors.sites import OUTLOOK_HOSTS, SiteRunReport
from secretary.safety import phishing
from secretary.safety.untrusted import strip_hidden_content

# Outlook web service actions that only read. Anything else is aborted (fail closed).
READ_ACTIONS = frozenset({
    "FindItem", "FindConversation", "GetItem", "GetConversationItems", "FindFolder", "GetFolder",
})
_SERVICE_PATH = re.compile(r"^/owa/(?:\d+/)?service\.svc$", re.I)
_STARTUP_PATH = re.compile(r"^/owa/(?:\d+/)?startupdata\.ashx$", re.I)  # the app's boot data: read only
MAX_MESSAGES = 30
MAX_BODY_CHARS = 24_000
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}")
_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})\b")
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\s+(\d{1,2}):(\d{2})\b")  # "Sun 2026-12-21 10:32" (seen live)
_PANE_LABELS = ("reading pane", "message body", "閱讀窗格", "邮件正文", "郵件內文")


def owa_read_post(method: str, url: str, headers: dict) -> bool:
    """True only for a POST to Outlook's own service that names one read action (in the URL or the Action
    header, and the same in both when both are given). Pure, so it is tested without a browser."""
    if (method or "").upper() != "POST":
        return False
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not any(host == h or host_matches(host, h) for h in OUTLOOK_HOSTS):
        return False
    if _STARTUP_PATH.match(parts.path or ""):
        return True
    if not _SERVICE_PATH.match(parts.path or ""):
        return False
    named = set(parse_qs(parts.query).get("action", []))
    header = next((str(v) for k, v in (headers or {}).items() if str(k).lower() == "action"), "")
    if header:
        named.add(header)
    return len(named) == 1 and named <= READ_ACTIONS


# ---------------------------------------------------------------- page parsing (pure)

class _RowParser(HTMLParser):
    """Message rows: elements with role=option and a conversation id, with their label (aria-label or text)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict] = []
        self._stack: list[dict | None] = []

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        a = {k: (v or "") for k, v in attrs}
        row = None
        if a.get("role") == "option" and (a.get("data-convid") or a.get("data-item-id")):
            attr = "data-convid" if a.get("data-convid") else "data-item-id"
            row = {"id": a[attr], "attr": attr, "label": a.get("aria-label", ""), "text": []}
        if tag in _PaneParser._VOID:
            if row:
                self.rows.append(row)
            return
        self._stack.append(row)

    def handle_startendtag(self, tag, attrs):  # noqa: ANN001 - <x/>: a start and an end, never two ends
        self.handle_starttag(tag, attrs)
        if tag not in _PaneParser._VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):  # noqa: ANN001
        if self._stack:
            row = self._stack.pop()
            if row is not None:
                self.rows.append(row)

    def handle_data(self, data):  # noqa: ANN001
        for row in self._stack:
            if row is not None:
                row["text"].append(data)


def message_rows(html: str) -> list[dict]:
    """[{"id", "attr", "label"}] for each message row in the list, in page order, duplicates dropped."""
    cleaned, _f, _h = strip_hidden_content(html or "")
    p = _RowParser()
    try:
        p.feed(cleaned)
        p.close()
    except Exception:  # noqa: BLE001 - keep what was parsed
        pass
    p.rows.extend(r for r in p._stack if r is not None)  # rows left open at the end of the page
    out, seen = [], set()
    for r in p.rows:
        label = " ".join((r["label"] or " ".join(r["text"])).split())[:600]
        if r["id"] in seen or not label:
            continue
        seen.add(r["id"])
        out.append({"id": r["id"], "attr": r["attr"], "label": label})
    return out


class _PaneParser(HTMLParser):
    """The reading pane: its text, the first heading inside it (the subject), e-mail addresses in its attributes
    or text (the sender comes first), and its links as (text, href)."""

    _VOID = ("br", "img", "input", "meta", "link", "hr", "wbr", "source", "area", "col")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0  # > 0 while inside the pane
        self.done = False
        self.parts: list[str] = []
        self.heading: list[str] = []
        self._heading_at = 0  # the depth of the heading being read (0 = none)
        self.emails: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._link: dict | None = None
        self._skip = 0

    def handle_startendtag(self, tag, attrs):  # noqa: ANN001 - <x/>: a start and an end, never two ends
        self.handle_starttag(tag, attrs)
        if tag not in self._VOID:
            self.handle_endtag(tag)

    def _is_pane(self, a: dict) -> bool:
        if a.get("id", "").lower() in ("readingpanecontainerid", "readingpane"):
            return True
        label = a.get("aria-label", "").casefold()
        return any(label == x for x in _PANE_LABELS) or a.get("role") == "main"

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        a = {k: (v or "") for k, v in attrs}
        if self.done:
            return
        if self.depth == 0:
            if self._is_pane(a) and tag not in self._VOID:
                self.depth = 1
            return
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
        for key in ("title", "aria-label", "href"):
            for m in _EMAIL.findall(a.get(key, "")):
                self.emails.append(m)
        if tag == "a" and a.get("href"):
            self._link = {"href": a["href"], "text": []}
        if tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")
        if tag not in self._VOID:
            self.depth += 1
            if not self.heading and not self._heading_at and (tag in ("h1", "h2", "h3") or a.get("role") == "heading"):
                self._heading_at = self.depth

    def handle_endtag(self, tag):  # noqa: ANN001
        if self.done or self.depth == 0:
            return
        if tag in ("script", "style", "noscript", "template") and self._skip:
            self._skip -= 1
        if tag == "a" and self._link is not None:
            self.links.append((" ".join("".join(self._link["text"]).split()), self._link["href"]))
            self._link = None
        if self._heading_at and self.depth == self._heading_at:
            self._heading_at = 0
        self.depth -= 1
        if self.depth == 0:
            self.done = True

    def handle_data(self, data):  # noqa: ANN001
        if self.depth == 0 or self.done or self._skip:
            return
        self.parts.append(data)
        if self._heading_at:
            self.heading.append(data)
        if self._link is not None:
            self._link["text"].append(data)
        self.emails.extend(_EMAIL.findall(data))


def reading_pane(html: str) -> dict | None:
    """The open message from the page: {"subject", "sender", "text", "links"}, or None when no pane is found."""
    cleaned, _f, _h = strip_hidden_content(html or "")
    p = _PaneParser()
    try:
        p.feed(cleaned)
        p.close()
    except Exception:  # noqa: BLE001
        pass
    if not p.parts:
        return None
    lines = [" ".join(x.split()) for x in "".join(p.parts).split("\n")]
    text = "\n".join(x for x in lines if x)[:MAX_BODY_CHARS]
    if not text:
        return None
    return {"subject": " ".join("".join(p.heading).split())[:300], "sender": p.emails[0] if p.emails else "",
            "text": text, "links": p.links}


def _received(text: str, now: datetime) -> tuple[datetime, bool]:
    """The first "yyyy-mm-dd hh:mm" or "dd/mm/yyyy hh:mm" (Hong Kong order) in the pane, else the time of the
    read (estimated)."""
    iso, dmy = _ISO_DATE.search(text or ""), _DATE.search(text or "")
    if iso and (not dmy or iso.start() <= dmy.start()):
        y, mo, d, h, mi = (int(x) for x in iso.groups())
    elif dmy:
        d, mo, y, h, mi = (int(x) for x in dmy.groups())
    if iso or dmy:
        try:
            return now.replace(year=y, month=mo, day=d, hour=h, minute=mi, second=0, microsecond=0), False
        except ValueError:
            pass
    return now, True


_UNSUB_WORDS = ("unsubscribe", "opt out", "opt-out", "取消訂閱", "取消订阅", "退訂", "退订")
_MAX_UNSUB_URL = 500


def _unsubscribe_from_links(links: list[tuple[str, str]]) -> dict | None:
    """Extract an unsubscribe link from anchors already read in the reading pane (no extra request)."""
    url = mailto = ""
    for text, href in links:
        low_href = (href or "").strip().lower()
        blob = f"{text} {href}".lower()
        if not any(w in blob for w in _UNSUB_WORDS):
            continue
        if low_href.startswith("https://") and not url and len(href) <= _MAX_UNSUB_URL:
            url = href.strip()
        elif low_href.startswith("mailto:") and not mailto:
            addr = href.strip()[7:].split("?", 1)[0].strip()
            if "@" in addr and len(addr) <= 254:
                mailto = addr
        if url and mailto:
            break
    if not url and not mailto:
        return None
    return {"url": url or None, "mailto": mailto or None, "source": "body"}


def page_from_pane(pane: dict, row: dict, *, now: datetime) -> FetchedPage:
    """One opened message as a FetchedPage of kind "outlook" (the mail pipeline's kind)."""
    sender = pane.get("sender") or ""
    subject = pane.get("subject") or row["label"][:120] or "No Subject"
    received, estimated = _received(pane["text"], now)
    subject, clean_body = hide_codes(subject, pane["text"])
    links: list[dict] = []
    seen: set[tuple[str, str]] = set()
    pane_links = pane.get("links") or []
    for text, href in pane_links:
        rec = phishing.link_record(text, href)
        if rec and (rec["text"], rec["host"]) not in seen and len(links) < phishing.MAX_LINKS:
            seen.add((rec["text"], rec["host"]))
            links.append(rec)
    meta = {"from_domain": phishing.clean_host(sender.rsplit("@", 1)[-1]) if "@" in sender else "",
            "reply_to_domain": None, "links": links, "attachments": [], "read_by": "outlook_web",
            "unsubscribe": _unsubscribe_from_links(pane_links),
            "received_estimated": estimated}
    return FetchedPage(
        kind="outlook",
        source_name=f"outlook:{sender or 'Outlook'}",
        external_id="owa_" + hashlib.sha1(row["id"].encode("utf-8")).hexdigest()[:16],
        title=subject,
        body_text=clean_body,
        url=None,  # a message address is not kept: it would only open in this student's own browser
        received=received,
        meta=meta,
    )


# ---------------------------------------------------------------- the reader

PANE_WAIT_S = 6.0


def _wait_for_pane(page: ReadOnlyPage, previous: str, *, clock, sleep, deadline: float) -> dict | None:
    """The reading pane once it shows a new message with its sender. Outlook fills the pane after the row's
    click returns (seen live, 21 Dec), so the page is read again for a few seconds; the last pane seen is kept."""
    end = min(deadline, clock() + PANE_WAIT_S)
    last = None
    while True:
        pane = reading_pane(page.content())
        if pane is not None and pane["text"] != previous:
            last = pane
            if pane["sender"]:
                return pane
        if clock() >= end:
            return last
        sleep(0.4)

def collect_outlook_web(browser, *, now: datetime, start_url: str = "", base_url: str = "",
                        report: SiteRunReport | None = None, deadline: float | None = None,
                        signin_hosts: Iterable[str] = (), site_hosts: Iterable[str] = (), page_budget: int = 40,
                        time_limit_s: int = 90, site_name: str = "", clock: Callable[[], float] = time.monotonic,
                        sleep: Callable[[float], None] = time.sleep, **_ignored) -> list[FetchedPage]:
    """Read the newest messages of the inbox the student has open in Agent Chrome (read only)."""
    report = report or SiteRunReport(site_name=site_name or "Outlook")
    report.source_prefix = "outlook:"
    start = start_url or base_url or "https://outlook.office.com/mail/"
    allowed = tuple(h for h in site_hosts if h) or ((urlsplit(start).hostname or "").lower(),)
    for h in allowed:
        report.hosts.add(h)
    if deadline is None:
        deadline = clock() + time_limit_s

    def remaining_ms() -> int:
        return max(1_000, int((deadline - clock()) * 1000))

    context = browser.contexts[0] if browser.contexts else browser.new_context()
    page = ReadOnlyPage(quiet_tab(context), allowed_hosts=allowed, signin_hosts=tuple(signin_hosts),
                        timeout_ms=remaining_ms, read_post=owa_read_post, open_rows=True)
    out: list[FetchedPage] = []
    try:
        try:
            page.goto(start)
        except NavigationRefused:
            if page.signin_url():
                raise SessionExpired("Outlook asked for a sign-in", url=page.signin_url()) from None
            raise
        if page.signin_url():
            raise SessionExpired("Outlook asked for a sign-in", url=page.signin_url())
        report.requests += 1
        rows = message_rows(page.content())
        if not rows:
            wait_end = min(deadline, clock() + 8.0)
            while not rows and clock() < wait_end and not page.signin_url():
                sleep(0.5)
                rows = message_rows(page.content())
        report.count("rows_seen", len(rows))
        limit = max(1, min(MAX_MESSAGES, int(page_budget)))
        previous = (reading_pane(page.content()) or {}).get("text", "")
        for row in rows[:limit]:
            if clock() >= deadline:
                report.time_limit_hit = True
                break
            try:
                page.open_row(row["id"], attr=row["attr"])
            except (ElementMissing, NavigationRefused):
                report.count("row_missing")
                continue
            if page.signin_url():
                raise SessionExpired("Outlook asked for a sign-in", url=page.signin_url())
            report.requests += 1
            pane = _wait_for_pane(page, previous, clock=clock, sleep=sleep, deadline=deadline)
            if pane is not None:
                previous = pane["text"]
            else:
                report.count("pane_not_loaded")
            if pane is None:  # the list label (sender, subject, preview) is better than nothing
                report.count("preview_only")
                pane = {"subject": "", "sender": "", "text": row["label"], "links": []}
            out.append(page_from_pane(pane, row, now=now))
        if len(rows) > limit:
            report.budget_reached = True
        report.count("messages", len(out))
        return out
    finally:
        report.count("read_posts", page.read_posts())
        for reason in page.blocked():
            report.count(f"blocked_{reason}")
        page.close()
