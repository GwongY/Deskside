"""Canvas LMS collector and HTML parser."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin

from secretary.collectors.base import FetchedPage
from secretary.collectors.cdp import SessionExpired, is_session_expired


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


def collect_canvas(browser, *, now: datetime, base_url: str = "https://canvas.polyu.edu.hk") -> list[FetchedPage]:
    """Collect announcements across all active Canvas courses using a Playwright browser."""
    context = browser.contexts[0] if browser.contexts else browser.new_context()
    page = context.new_page()
    try:
        page.goto(f"{base_url}/courses", wait_until="networkidle", timeout=20000)
        if is_session_expired(page.url, page.title()):
            raise SessionExpired("Canvas session expired: login redirect detected")

        courses = parse_canvas_courses_html(page.content(), base_url=base_url)
        all_pages: list[FetchedPage] = []

        for course in courses[:8]:  # Limit to active courses to stay fast
            course_id = course["id"]
            course_name = course["name"]
            announcements_url = f"{base_url}/courses/{course_id}/announcements"
            try:
                page.goto(announcements_url, wait_until="networkidle", timeout=15000)
                if is_session_expired(page.url, page.title()):
                    raise SessionExpired("Canvas session expired while browsing courses")
                pages = parse_canvas_announcements_html(
                    page.content(), course_name=course_name, base_url=base_url, now=now
                )
                all_pages.extend(pages)
            except PermissionError:
                raise
            except Exception:
                continue

        return all_pages
    finally:
        page.close()
