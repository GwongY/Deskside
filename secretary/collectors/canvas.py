"""Canvas LMS collector: the JSON adapter (canvas_api.py) with the HTML reader and parsers as fallback."""
from __future__ import annotations

import re
import time
from dataclasses import replace
from datetime import datetime, timezone, tzinfo
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from secretary.collectors.base import FetchedPage
from secretary.collectors.canvas_api import (
    CanvasApiReader,
    RunLimit,
    find_site_tab,
    page_fetcher,
    playwright_fetcher,
)
from secretary.collectors.cdp import SessionExpired, is_session_expired, quiet_tab
from secretary.collectors.sites import SiteRunReport


class CanvasCoursesParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self.courses: list[dict] = []
        self._seen_ids: set[str] = set()
        self._current_course: dict | None = None
        self._current_text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            attr_dict = dict(attrs)
            href = attr_dict.get("href") or ""
            m = re.search(r"/courses/(\d+)(?:/|$)", href)
            if m:
                course_id = m.group(1)
                title = attr_dict.get("title") or ""
                self._current_course = {
                    "id": course_id,
                    "title": title,
                    "url": urljoin(self.base_url, href.split("?")[0]),
                }
                self._current_text = ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._current_course:
            course_id = self._current_course["id"]
            name = (self._current_course["title"] or self._current_text).strip()
            if course_id not in self._seen_ids and name and not name.lower().startswith("view all"):
                self._seen_ids.add(course_id)
                self.courses.append({
                    "id": course_id,
                    "name": name,
                    "url": self._current_course["url"],
                })
            self._current_course = None
            self._current_text = ""

    def handle_data(self, data: str) -> None:
        if self._current_course is not None:
            self._current_text += data


class CanvasAnnouncementsParser(HTMLParser):
    def __init__(self, course_name: str, base_url: str, now: datetime) -> None:
        super().__init__()
        self.course_name = course_name
        self.base_url = base_url
        self.now = now
        self.pages: list[FetchedPage] = []

        self._in_row = False
        self._in_content_link = False
        self._in_time = False

        self._topic_id: str | None = None
        self._topic_url: str | None = None
        self._title = ""
        self._body_lines: list[str] = []
        self._received_iso: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = dict(attrs)
        classes = (attr_dict.get("class") or "").split()

        # New announcement row
        is_row_container = any(
            c in ("ic-item-row", "discussion-topic", "announcement-item")
            for c in classes
        )
        if is_row_container:
            self.close_pending()
            self._in_row = True
            self._topic_id = None
            self._topic_url = None
            self._title = ""
            self._body_lines = []
            self._received_iso = None

        if tag == "a" and self._in_row:
            href = attr_dict.get("href") or ""
            m = re.search(r"/discussion_topics/(\d+)", href)
            if m:
                self._topic_id = m.group(1)
                self._topic_url = urljoin(self.base_url, href)
                self._in_content_link = True

        if tag == "time":
            self._in_time = True
            if "datetime" in attr_dict and attr_dict["datetime"]:
                self._received_iso = attr_dict["datetime"]

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._in_content_link = False
        elif tag == "time":
            self._in_time = False

        # End of an item row
        if tag in ("div", "li", "article") and self._in_row and self._topic_id:
            # We flush if title and body are populated
            pass

    def handle_data(self, data: str) -> None:
        stripped = data.strip()
        if not stripped:
            return

        if self._in_content_link and not self._title:
            if stripped.lower() not in ("unread,", "read,", "announcement"):
                self._title = stripped
        elif self._in_time and not self._received_iso:
            self._received_iso = stripped
        elif self._in_row and stripped != self._title:
            self._body_lines.append(stripped)

    def close_pending(self) -> None:
        if self._topic_id and self._title:
            received = self.now
            if self._received_iso:
                try:
                    dt = datetime.fromisoformat(self._received_iso.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    received = dt
                except Exception:
                    received = self.now

            body_text = "\n".join(self._body_lines)
            self.pages.append(
                FetchedPage(
                    kind="canvas",
                    source_name=f"canvas:{self.course_name}",
                    external_id=f"canvas_topic_{self._topic_id}",
                    title=self._title,
                    body_text=body_text,
                    url=self._topic_url,
                    received=received,
                )
            )
            self._topic_id = None
            self._title = ""


def parse_canvas_courses_html(html: str, base_url: str = "https://canvas.polyu.edu.hk") -> list[dict]:
    parser = CanvasCoursesParser(base_url)
    parser.feed(html)
    return parser.courses


def parse_canvas_announcements_html(
    html: str, *, course_name: str, base_url: str = "https://canvas.polyu.edu.hk", now: datetime
) -> list[FetchedPage]:
    parser = CanvasAnnouncementsParser(course_name, base_url, now)
    parser.feed(html)
    parser.close_pending()
    return parser.pages


class CanvasHtmlReader:
    """The HTML reader: the /courses page and each course's announcements page in one tab of the agent
    Chrome. Used when an API endpoint answers 401/403 (spec section 4.1), or alone with use_api=False."""

    def __init__(self, context, *, base_url: str, now: datetime, signin_hosts=(), site_hosts=(),
                 deadline: float | None = None, max_courses: int = 8) -> None:
        self.context = context
        self.base_url = base_url
        self.now = now
        self.signin_hosts = tuple(signin_hosts)
        self.site_hosts = tuple(site_hosts)
        self.deadline = deadline
        self.max_courses = max_courses
        self._page = None
        self.before_open = None  # the API reader's charge(url): page budget, time limit, hosts opened

    def _open(self, url: str, timeout: int):
        if self.before_open is not None:
            self.before_open(url)  # raises RunLimit when the budget or the time is used up
        if self._page is None:
            self._page = quiet_tab(self.context)
        page = self._page
        page.goto(url, wait_until="networkidle", timeout=timeout)
        if is_session_expired(page.url, page.title(), signin_hosts=self.signin_hosts,
                              site_hosts=self.site_hosts, html=page.content()):
            raise SessionExpired("Canvas session expired: login redirect detected", url=page.url)
        return page

    def _time_left(self) -> bool:
        return self.deadline is None or time.monotonic() < self.deadline

    def courses(self) -> list[dict]:
        page = self._open(f"{self.base_url}/courses", 20000)
        return parse_canvas_courses_html(page.content(), base_url=self.base_url)[: self.max_courses]

    def announcements(self, course: dict) -> list[FetchedPage]:
        if not self._time_left():
            return []
        try:
            page = self._open(f"{self.base_url}/courses/{course['id']}/announcements", 15000)
            return parse_canvas_announcements_html(
                page.content(), course_name=course["name"], base_url=self.base_url, now=self.now)
        except (PermissionError, RunLimit):  # SessionExpired is a PermissionError
            raise
        except Exception:
            return []

    def collect(self) -> list[FetchedPage]:
        all_pages: list[FetchedPage] = []
        for course in self.courses():  # limited to max_courses to stay fast
            if not self._time_left():
                break
            all_pages.extend(self.announcements(course))
        return all_pages

    def close(self) -> None:
        if self._page is not None:
            self._page.close()
            self._page = None


def collect_canvas(browser, *, now: datetime, base_url: str = "https://canvas.polyu.edu.hk",
                   report: SiteRunReport | None = None, tz: tzinfo | None = None, deadline: float | None = None,
                   signin_hosts=(), site_hosts=(), use_api: bool = True,
                   page_budget: int | None = None) -> list[FetchedPage]:
    """Read one Canvas site through the agent Chrome (read only).

    use_api: Canvas's JSON endpoints in the signed-in browser context (collectors/canvas_api.py), with the
    HTML reader for any part whose endpoint answers 401/403; False: the HTML announcements reader only.
    page_budget: requests per run (API and HTML together); reaching it stops the run cleanly.
    Cookie fallback: when every context.request read comes back as sign-in or 401 and a tab of the site is
    open, the same GETs run inside that tab (canvas_api.page_fetcher); nothing new is opened for it."""
    context = browser.contexts[0] if browser.contexts else browser.new_context()
    hosts = tuple(site_hosts) or ((urlsplit(base_url).hostname or "").lower(),)
    html = CanvasHtmlReader(context, base_url=base_url, now=now, signin_hosts=signin_hosts, site_hosts=hosts,
                            deadline=deadline)
    try:
        host = (urlsplit(base_url).hostname or "").lower()
        if not use_api:
            return [replace(p, source_name=f"canvas:{host}:{p.source_name.removeprefix('canvas:')}"[:120])
                    for p in html.collect()]
        tab = find_site_tab(context, host)
        reader = CanvasApiReader(playwright_fetcher(context), base_url=base_url, now=now, tz=tz,
                                 report=report or SiteRunReport(site_name="canvas"), allowed_hosts=hosts,
                                 signin_hosts=signin_hosts, html_fallback=html, deadline=deadline,
                                 page_budget=page_budget, fallback_fetch=page_fetcher(tab) if tab else None)
        html.before_open = reader.charge
        return reader.read()
    finally:
        html.close()
