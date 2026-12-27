"""Moodle LMS collector and HTML timeline parser (used across HKU, CUHK, CityU, HKBU, Lingnan, EdUHK)."""
from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime, tzinfo
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import urljoin, urlsplit

from secretary.collectors.base import FetchedPage
from secretary.collectors.canvas_api import Fetch, playwright_fetcher
from secretary.collectors.cdp import SessionExpired, is_session_expired, quiet_tab
from secretary.collectors.moodle_api import MoodleApiReader, sesskey_from_html, userid_from_html
from secretary.collectors.sites import SiteRunReport
from secretary.safety.allowlist import is_site_url_allowed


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


class _RunLimit(Exception):
    """The site's page budget or time limit stopped the run; what was read so far is kept."""


def collect_moodle(
    browser,
    *,
    now: datetime,
    dashboard_url: str = "https://moodle.hku.hk/my/",
    base_url: str | None = None,
    signin_hosts=(),
    site_hosts=(),
    report: SiteRunReport | None = None,
    tz: tzinfo | None = None,
    deadline: float | None = None,
    page_budget: int | None = None,
    fetch: Fetch | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> list[FetchedPage]:
    """Collect upcoming deadlines, calendar events and notifications from a signed-in Moodle (read only).

    1. Open the dashboard ({base_url}/my/) in the agent Chrome; a sign-in page raises SessionExpired.
    2. Moodle's own read methods (moodle_api.py, a fixed allowlist, GET only) with the page's sesskey.
    3. If none of them answers: the HTML pages, the dashboard timeline and the upcoming-events calendar page.
    Every request (page or GET) counts against `page_budget` and the `deadline`; the hosts are the site's."""
    if base_url:
        dashboard_url = base_url.rstrip("/") + "/my/"
    site = urlsplit(dashboard_url)
    origin = f"{site.scheme}://{site.netloc}"
    hosts = tuple(site_hosts) or ((site.hostname or "").lower(),)
    report = report or SiteRunReport(site_name="Moodle")

    def charge(url: str) -> None:
        if not is_site_url_allowed(url, hosts):
            raise PermissionError("not an allowed host")
        if deadline is not None and clock() >= deadline:
            report.time_limit_hit = True
            raise _RunLimit("time")
        if page_budget is not None and report.requests >= page_budget:
            report.budget_reached = True
            raise _RunLimit("budget")
        report.requests += 1
        report.hosts.add((urlsplit(url).hostname or "").lower())

    def open_page(page, url: str) -> str:
        charge(url)
        page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        if is_session_expired(page.url, page.title(), signin_hosts=signin_hosts, site_hosts=hosts,
                              html=page.content()):
            raise SessionExpired("Moodle session expired", url=page.url)
        return page.content()

    context = browser.contexts[0] if browser.contexts else browser.new_context()
    page = quiet_tab(context)
    pages: list[FetchedPage] = []
    try:
        try:
            html = open_page(page, dashboard_url)
        except _RunLimit:
            return []
        sesskey = sesskey_from_html(html)
        if fetch is None and getattr(context, "request", None) is not None:
            fetch = playwright_fetcher(context)
        worked = False
        if sesskey and fetch is not None:
            reader = MoodleApiReader(fetch, base_url=origin, sesskey=sesskey, allowed_hosts=hosts, report=report,
                                     charge=charge, now=now, tz=tz, userid=userid_from_html(html))
            try:
                pages, worked = reader.read_all()
            except _RunLimit:
                return pages
        if worked:
            return pages
        report.fallbacks.append("moodle_html")
        pages = parse_moodle_html(html, base_url=page.url, now=now)
        seen = {p.external_id for p in pages}
        try:
            upcoming = open_page(page, origin + "/calendar/view.php?view=upcoming")
        except _RunLimit:
            return pages
        pages += [p for p in parse_moodle_html(upcoming, base_url=page.url, now=now) if p.external_id not in seen]
        return pages
    finally:
        page.close()
