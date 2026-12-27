"""Blackboard Learn Ultra collector and HTML parser."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urljoin

from secretary.collectors.base import FetchedPage
from secretary.collectors.cdp import SessionExpired, is_session_expired, quiet_tab


class BlackboardStreamParser(HTMLParser):
    def __init__(self, base_url: str, now: datetime) -> None:
        super().__init__()
        self.base_url = base_url
        self.now = now
        self.pages: list[FetchedPage] = []

        self._in_item = False
        self._in_course_link = False
        self._in_title_link = False

        self._course_name = ""
        self._title = ""
        self._item_url: str | None = None
        self._body_lines: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = dict(attrs)
        classes = (attr_dict.get("class") or "").split()

        if any("stream-item" in c or "stream-panel-activity-card" in c for c in classes):
            if not self._in_item:
                self.close_pending()
                self._in_item = True
                self._course_name = ""
                self._title = ""
                self._item_url = None
                self._body_lines = []

        if tag == "a" and self._in_item:
            sref = attr_dict.get("bb-peek-sref") or ""
            href = attr_dict.get("href") or ""
            if "course" in sref or "course" in href:
                self._in_course_link = True
            if "js-title-link" in classes or "title" in classes or not self._item_url:
                if href and not href.startswith("#"):
                    self._item_url = urljoin(self.base_url, href)
                    self._in_title_link = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._in_course_link = False
            self._in_title_link = False
        elif tag == "li" and self._in_item:
            self.close_pending()
            self._in_item = False

    def handle_data(self, data: str) -> None:
        stripped = data.strip()
        if not stripped:
            return

        if self._in_course_link and not self._course_name:
            self._course_name = stripped
        elif self._in_title_link and not self._title:
            self._title = stripped
            self._body_lines.append(stripped)
        elif self._in_item:
            if stripped not in self._body_lines and stripped != self._course_name:
                self._body_lines.append(stripped)

    def close_pending(self) -> None:
        if self._title or self._body_lines:
            course = self._course_name or "General"
            title = self._title or self._body_lines[0]
            body_text = "\n".join(self._body_lines)
            url_hash = hashlib.sha256((self._item_url or title).encode("utf-8")).hexdigest()[:12]
            ext_id = f"bb_stream_{url_hash}"

            self.pages.append(
                FetchedPage(
                    kind="blackboard",
                    source_name=f"blackboard:{course}",
                    external_id=ext_id,
                    title=title,
                    body_text=body_text,
                    url=self._item_url,
                    received=self.now,
                )
            )
            self._title = ""
            self._course_name = ""
            self._item_url = None
            self._body_lines = []


def parse_blackboard_stream_html(
    html: str, base_url: str = "https://learn.polyu.edu.hk", *, now: datetime
) -> list[FetchedPage]:
    parser = BlackboardStreamParser(base_url, now)
    parser.feed(html)
    parser.close_pending()
    return parser.pages


def collect_blackboard(
    browser, *, now: datetime, base_url: str = "https://learn.polyu.edu.hk", signin_hosts=(), site_hosts=()
) -> list[FetchedPage]:
    """Collect recent updates from Blackboard Learn Ultra activity stream (read only)."""
    context = browser.contexts[0] if browser.contexts else browser.new_context()
    page = quiet_tab(context)
    try:
        page.goto(f"{base_url}/ultra/stream", wait_until="networkidle", timeout=20000)
        if is_session_expired(page.url, page.title(), signin_hosts=signin_hosts, site_hosts=site_hosts,
                              html=page.content()):
            raise SessionExpired("Blackboard session expired: login redirect detected", url=page.url)

        html = page.content()
        return parse_blackboard_stream_html(html, base_url=base_url, now=now)
    finally:
        page.close()
