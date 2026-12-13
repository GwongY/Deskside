"""Moodle LMS collector and HTML timeline parser (used across HKU, CUHK, CityU, HKBU, Lingnan, EdUHK)."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urljoin

from secretary.collectors.base import FetchedPage
from secretary.collectors.cdp import SessionExpired, is_session_expired


class MoodleTimelineParser(HTMLParser):
    """Parse Moodle dashboard timeline / upcoming events blocks into FetchedPages."""

    def __init__(self, base_url: str, now: datetime) -> None:
        super().__init__()
        self.base_url = base_url
        self.now = now
        self.pages: list[FetchedPage] = []

        self._in_event = False
        self._capture_title = False
        self._capture_course = False
        self._capture_date = False

        self._title = ""
        self._course = ""
        self._due_text = ""
        self._url: str | None = None
        self._body_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        cls = (attr.get("class") or "").lower()
        region = (attr.get("data-region") or "").lower()

        if (
            "event-list-item" in cls
            or "timeline-event" in cls
            or region == "event-list-item"
            or attr.get("data-type") == "event"
        ):
            self._flush()
            self._in_event = True
            self._title = ""
            self._course = ""
            self._due_text = ""
            self._url = None
            self._body_parts = []
            return

        if not self._in_event:
            return

        if tag == "a":
            href = attr.get("href") or ""
            if href and not href.startswith("#") and self._url is None:
                self._url = urljoin(self.base_url, href)
            if "event-name" in cls or "name" in cls or not self._title:
                self._capture_title = True
        elif any(k in cls for k in ("event-name", "title")):
            self._capture_title = True
        elif any(k in cls for k in ("course-name", "coursename")):
            self._capture_course = True
        elif any(k in cls for k in ("date", "time", "due")):
            self._capture_date = True

    def handle_endtag(self, tag: str) -> None:
        if not self._in_event:
            return
        if tag == "a":
            self._capture_title = False
        elif tag in ("span", "div", "small", "time"):
            self._capture_title = False
            self._capture_course = False
            self._capture_date = False
        elif tag in ("li", "article") and self._in_event:
            self._flush()
            self._in_event = False

    def handle_data(self, data: str) -> None:
        if not self._in_event:
            return
        txt = re.sub(r"\s+", " ", data).strip()
        if not txt:
            return
        if self._capture_title:
            self._title = (self._title + " " + txt).strip()
        elif self._capture_course:
            self._course = (self._course + " " + txt).strip()
        elif self._capture_date:
            self._due_text = (self._due_text + " " + txt).strip()
        else:
            self._body_parts.append(txt)

    def _flush(self) -> None:
        if not self._title:
            return
        title = self._title
        self._title = ""
        course_prefix = f"[{self._course}] " if self._course else ""
        due_line = f"\nDue: {self._due_text}" if self._due_text else ""
        extra = ("\n" + " ".join(self._body_parts)) if self._body_parts else ""
        body = f"{course_prefix}{title}{due_line}{extra}".strip()
        ext_seed = self._url or f"{self._course}:{title}:{self._due_text}"
        ext_id = "moodle_" + hashlib.sha1(ext_seed.encode("utf-8")).hexdigest()[:16]
        source_name = f"moodle:{self._course}" if self._course else "moodle:dashboard"
        self.pages.append(
            FetchedPage(
                kind="moodle",
                source_name=source_name[:120],
                external_id=ext_id,
                title=f"{course_prefix}{title}"[:200],
                body_text=body,
                url=self._url,
                received=self.now,
            )
        )

    def close(self) -> None:
        super().close()
        self._flush()


def parse_moodle_html(html: str, *, base_url: str, now: datetime) -> list[FetchedPage]:
    parser = MoodleTimelineParser(base_url=base_url, now=now)
    parser.feed(html or "")
    parser.close()
    return parser.pages


def collect_moodle(
    browser,
    *,
    now: datetime,
    dashboard_url: str = "https://moodle.hku.hk/my/",
    base_url: str | None = None,
    signin_hosts=(),
    site_hosts=(),
) -> list[FetchedPage]:
    """Collect upcoming assignments/events from an authenticated Moodle dashboard via CDP (read only).
    base_url (a site profile's scheme://host) reads {base_url}/my/ instead of dashboard_url."""
    if base_url:
        dashboard_url = base_url.rstrip("/") + "/my/"
    context = browser.contexts[0] if browser.contexts else browser.new_context()
    page = context.new_page()
    try:
        page.goto(dashboard_url, wait_until="domcontentloaded", timeout=30_000)
        if is_session_expired(page.url, page.title(), signin_hosts=signin_hosts, site_hosts=site_hosts,
                              html=page.content()):
            raise SessionExpired("Moodle session expired", url=page.url)
        return parse_moodle_html(page.content(), base_url=page.url, now=now)
    finally:
        page.close()
