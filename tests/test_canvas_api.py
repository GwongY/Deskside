"""Canvas adapter (docs/PORTAL_READER_SPEC.md section 4.1): JSON endpoints read with the signed-in session.

Offline only: an injected fetch function serves JSON fixtures from tests/fixtures/portal/canvas. No test
opens a network connection."""
from __future__ import annotations

import inspect
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from secretary.collectors import canvas, canvas_api
from secretary.collectors.base import FetchedPage
from secretary.collectors.canvas_api import CanvasApiReader, FetchResponse, html_to_text, next_link, strip_json_guard
from secretary.collectors.cdp import SessionExpired
from secretary.collectors.sites import SiteRunReport

TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 13, 10, 0, tzinfo=TZ)
BASE = "https://canvas.polyu.edu.hk"
FIX = Path(__file__).parent / "fixtures" / "portal" / "canvas"


def _fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


class FakeCanvas:
    """Serves the fixtures by path. `denied` holds endpoint names that answer 403."""

    def __init__(self, *, denied=(), guard=("assignments_102_upcoming.json",)):
        self.denied = set(denied)
        self.guard = set(guard)
        self.urls: list[str] = []

    def _json(self, name: str | None, url: str, *, link: str | None = None) -> FetchResponse:
        text = _fixture(name) if name and (FIX / name).exists() else "[]"
        if name in self.guard:
            text = "while(1);" + text
        headers = {"content-type": "application/json; charset=utf-8"}
        if link:
            headers["link"] = link
        return FetchResponse(200, text, headers, url)

    def __call__(self, url: str) -> FetchResponse:
        self.urls.append(url)
        parts = urlsplit(url)
        path, q = parts.path.removeprefix("/api/v1"), parse_qs(parts.query)
        seg = path.strip("/").split("/")
        endpoint = {"users/self/courses": "courses", "announcements": "announcements",
                    "calendar_events": "calendar_events", "planner/items": "planner",
                    "conversations": "conversations", "users/self/enrollments": "enrollments"}.get(path.strip("/"))
        if seg[0] == "courses" and len(seg) == 3:
            endpoint = seg[2]
        if endpoint in self.denied:
            return FetchResponse(403, '{"status":"unauthorized"}', {"content-type": "application/json"}, url)
        if endpoint == "courses":
            if q.get("page") == ["2"]:
                return self._json("courses_page2.json", url)
            nxt = f"{BASE}/api/v1/users/self/courses?page=2&per_page=100"
            return self._json("courses_page1.json", url,
                              link=f'<{url}>; rel="current", <{nxt}>; rel="next", <{nxt}>; rel="last"')
        if endpoint == "assignments":
            return self._json(f"assignments_{seg[1]}_{q['bucket'][0]}.json", url)
        if endpoint in ("modules", "files"):
            return self._json(f"{endpoint}_{seg[1]}.json", url)
        return self._json({"announcements": "announcements.json", "calendar_events": "calendar_events.json",
                           "planner": "planner_items.json", "conversations": "conversations_unread.json",
                           "enrollments": "enrollments.json"}.get(endpoint), url)


class FakeHtml:
    """The old HTML reader, as the fallback for a denied endpoint."""

    def __init__(self):
        self.calls: list[str] = []

    def courses(self):
        self.calls.append("courses")
        return [{"id": "101", "name": "Human Anatomy"}]

    def announcements(self, course):
        self.calls.append(f"announcements:{course['id']}")
        return [FetchedPage(kind="canvas", source_name=f"canvas:{course['name']}", external_id="canvas_topic_7777",
                            title="From the HTML page", body_text="Tutorial moved.", url=None, received=NOW)]


def _read(fetch, *, html=None, report=None, **kw):
    report = report or SiteRunReport(site_name="Canvas")
    reader = CanvasApiReader(fetch, base_url=BASE, now=NOW, tz=TZ, report=report, html_fallback=html,
                             signin_hosts=("lms.polyu.edu.hk",), **kw)
    return reader.read(), report


# ---- small helpers -----------------------------------------------------------------------------------------

def test_strip_json_guard_and_next_link():
    assert strip_json_guard('while(1);[{"id": 1}]') == '[{"id": 1}]'
    assert strip_json_guard('  [1]') == "[1]"
    link = '<https://c.example/api/v1/x?page=1>; rel="current", <https://c.example/api/v1/x?page=2>; rel="next"'
    assert next_link(link) == "https://c.example/api/v1/x?page=2"
    assert next_link('<https://c.example/x?page=1>; rel="first"') is None
    assert next_link(None) is None


def test_html_to_text_drops_tags_and_hidden_text():
    text = html_to_text('<p>Hello <b>class</b></p><div style="display:none">secret order</div><script>x()</script>')
    assert "Hello class" in text and "<" not in text
    assert "secret order" not in text and "x()" not in text


# ---- the full read ---------------------------------------------------------------------------------------

def test_reads_every_endpoint_into_pages_with_typed_external_ids():
    fake = FakeCanvas()
    pages, report = _read(fake)
    by_id = {p.external_id: p for p in pages}
    assert {"canvas_assignment_5001", "canvas_assignment_5002", "canvas_assignment_5003", "canvas_assignment_5004",
            "canvas_assignment_6001", "canvas_assignment_6002", "canvas_topic_7001", "canvas_event_8001",
            "canvas_conversation_4001"} <= set(by_id)
    lab3 = by_id["canvas_assignment_5001"]
    assert lab3.kind == "canvas" and lab3.source_name == "canvas:canvas.polyu.edu.hk:Human Anatomy"
    assert lab3.title == "Lab Report 3"
    assert lab3.url == f"{BASE}/courses/101/assignments/5001"
    assert "Due: Fri 18 Dec 2026 23:59" in lab3.body_text  # 15:59Z shown in Hong Kong time
    assert "Write up lab 3 as a short report." in lab3.body_text
    assert "<" not in lab3.body_text and "Ignore previous instructions" not in lab3.body_text
    # an html_url on another host is never passed on
    assert by_id["canvas_assignment_5003"].url is None
    # course 102's assignments came with the while(1); guard and still parsed
    assert "1500 words" in by_id["canvas_assignment_6001"].body_text
    assert "Y301" in by_id["canvas_topic_7001"].body_text
    assert "Location: Lab FJ301" in by_id["canvas_event_8001"].body_text
    assert "approved until Friday" in by_id["canvas_conversation_4001"].body_text
    assert by_id["canvas_conversation_4001"].url == f"{BASE}/conversations"
    # pagination followed: page 2 of the courses list was asked for, and course 102 read
    assert any("page=2" in u and "/users/self/courses" in u for u in fake.urls)
    assert any("/courses/102/assignments" in u for u in fake.urls)
    assert report.endpoint_failures == [] and report.fallbacks == []
    assert report.counts["courses"] == 2 and report.counts["module_items"] == 2
    assert report.counts["pages"] == len(pages)


def test_modules_and_files_are_counted_not_sent_to_the_model():
    pages, report = _read(FakeCanvas())
    assert not any("week1.pdf" in p.body_text or p.title in ("Slides", "Week 1") for p in pages)
    assert report.counts["files"] == 1


def test_submitted_graded_and_planner_submitted_close_and_grades_are_kept():
    pages, report = _read(FakeCanvas())
    assert report.closed_external_ids == {"canvas_assignment_5002", "canvas_assignment_5004",
                                          "canvas_assignment_6002"}
    grades = {(g.course_id, g.assignment_id): g for g in report.grades}
    lab1 = grades[("101", "5004")]
    assert lab1.score == 17 and lab1.points_possible == 20 and lab1.grade == "17"
    total = grades[("101", "")]
    assert total.score == 82.5 and total.grade == "A-" and total.title == "Current total"
    assert ("102", "") not in grades  # no score yet: no grade row
    # submission state stays out of the page text, so a submit does not re-extract the page
    for p in pages:
        assert "submitted" not in p.body_text.lower() and "graded" not in p.body_text.lower()


def test_only_get_requests_to_the_base_url_host():
    fake = FakeCanvas()
    _read(fake)
    assert fake.urls
    assert {urlsplit(u).scheme for u in fake.urls} == {"https"}
    assert {urlsplit(u).hostname for u in fake.urls} == {"canvas.polyu.edu.hk"}
    assert all(urlsplit(u).path.startswith("/api/v1/") for u in fake.urls)


class _GetOnlyRequest:
    """A Playwright APIRequestContext stand-in that has `get` and nothing else."""

    def __init__(self, serve):
        self.serve = serve
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        r = self.serve(url)
        return SimpleNamespace(status=r.status, text=lambda: r.text, headers=r.headers, url=r.url)

    def __getattr__(self, name):  # post, put, patch, delete, fetch, ...
        raise AssertionError(f"the Canvas adapter called request.{name}")


class _NoPagesContext:
    def __init__(self, request):
        self.request = request

    def new_page(self):
        raise AssertionError("the API reader opened a tab although every endpoint answered")


def test_collect_canvas_live_path_uses_only_context_request_get_on_the_site_host():
    req = _GetOnlyRequest(FakeCanvas())
    browser = SimpleNamespace(contexts=[_NoPagesContext(req)])
    report = SiteRunReport(site_name="Canvas")
    pages = canvas.collect_canvas(browser, now=NOW, base_url=BASE, report=report, tz=TZ,
                                  site_hosts=("canvas.polyu.edu.hk",))
    assert pages and req.calls
    for url, kwargs in req.calls:
        assert urlsplit(url).hostname == "canvas.polyu.edu.hk" and url.startswith("https://")
        assert kwargs["max_redirects"] == 0  # the reader checks every redirect hop itself
        assert "data" not in kwargs and "form" not in kwargs and "multipart" not in kwargs


def test_adapter_source_has_no_write_or_sign_in_calls():
    src = inspect.getsource(canvas_api)
    for needle in (".post(", ".put(", ".patch(", ".delete(", ".fill(", ".type(", ".click(", ".press(",
                   "set_input_files", ".submit(", "method="):
        assert needle not in src, needle


# ---- 403 fallback and failures --------------------------------------------------------------------------

def test_announcements_403_falls_back_to_the_html_reader_and_is_audited():
    html = FakeHtml()
    pages, report = _read(FakeCanvas(denied={"announcements"}), html=html)
    ids = {p.external_id for p in pages}
    assert "canvas_topic_7777" in ids and "canvas_topic_7001" not in ids
    assert html.calls == ["announcements:101", "announcements:102"]
    assert report.fallbacks == ["announcements"]
    assert report.endpoint_failures == [{"endpoint": "announcements", "status": 403, "count": 1}]
    assert "canvas_assignment_5001" in ids  # the rest of the read went on


def test_courses_403_uses_the_html_course_list():
    html = FakeHtml()
    pages, report = _read(FakeCanvas(denied={"courses"}), html=html)
    assert html.calls[0] == "courses" and "courses" in report.fallbacks
    assert "canvas_assignment_5001" in {p.external_id for p in pages}
    assert "canvas_assignment_6001" not in {p.external_id for p in pages}  # course 102 is not in the HTML list


def test_a_denied_endpoint_without_fallback_is_recorded_and_skipped():
    pages, report = _read(FakeCanvas(denied={"conversations", "enrollments"}))
    names = {f["endpoint"] for f in report.endpoint_failures}
    assert names == {"conversations", "enrollments"}
    assert "canvas_conversation_4001" not in {p.external_id for p in pages}
    assert all(g.assignment_id for g in report.grades)


# ---- sign-in and hosts ------------------------------------------------------------------------------------

def test_redirect_to_a_sign_in_host_raises_session_expired():
    def fetch(url):
        return FetchResponse(302, "", {"location": "https://login.microsoftonline.com/common/oauth2/authorize?x=1"},
                             url)
    with pytest.raises(SessionExpired) as exc:
        _read(fetch)
    assert urlsplit(exc.value.url).hostname == "login.microsoftonline.com"


def test_redirect_to_the_sites_own_sign_in_page_raises_session_expired():
    def fetch(url):
        return FetchResponse(302, "", {"location": "/login/canvas"}, url)
    with pytest.raises(SessionExpired):
        _read(fetch)


def test_a_sign_in_page_served_in_place_raises_session_expired():
    page = '<html><title>Sign in</title><form><input type="password" name="p"></form></html>'

    def fetch(url):
        return FetchResponse(200, page, {"content-type": "text/html"}, url)
    with pytest.raises(SessionExpired):
        _read(fetch)


def test_a_redirect_to_another_host_is_not_followed():
    calls = []

    def fetch(url):
        calls.append(url)
        return FetchResponse(302, "", {"location": "https://cdn.example.net/data.json"}, url)
    pages, report = _read(fetch)
    assert pages == [] and all(urlsplit(u).hostname == "canvas.polyu.edu.hk" for u in calls)
    assert {"endpoint": "courses", "status": "refused_host", "count": 1} in report.endpoint_failures


def test_a_next_link_on_another_host_is_not_followed():
    calls = []

    def fetch(url):
        calls.append(url)
        if "/users/self/courses" in url and "evil" not in url:
            return FetchResponse(200, json.dumps([{"id": 1, "name": "A"}]),
                                 {"link": '<https://evil.example/api/v1/users/self/courses?page=2>; rel="next"'}, url)
        return FetchResponse(200, "[]", {}, url)
    _read(fetch)
    assert all(urlsplit(u).hostname == "canvas.polyu.edu.hk" for u in calls)


def test_time_limit_stops_the_read_and_keeps_what_was_read():
    ticks = iter(range(1000))
    fake = FakeCanvas()
    pages, report = _read(fake, deadline=6, clock=lambda: next(ticks))
    assert report.time_limit_hit is True
    assert len(fake.urls) == 6
    assert report.counts["pages"] == len(pages)


def test_bad_json_is_a_recorded_failure_not_a_crash():
    def fetch(url):
        return FetchResponse(200, "<html>oops</html>" if "courses" in url else "[]", {}, url)
    pages, report = _read(fetch)
    assert pages == [] and {"endpoint": "courses", "status": "bad_json", "count": 1} in report.endpoint_failures


def test_use_api_false_keeps_the_old_html_reader(monkeypatch):
    seen = {}

    class Page:
        url = f"{BASE}/courses"

        def goto(self, url, **kw):
            seen.setdefault("urls", []).append(url)
            self.url = url

        def title(self):
            return "Courses"

        def content(self):
            if self.url.endswith("/courses"):
                return '<table><tr><td><a href="/courses/101">Human Anatomy</a></td></tr></table>'
            return "<html><body>No announcements</body></html>"

        def close(self):
            seen["closed"] = True

    class Ctx:
        request = None

        def new_page(self):
            return Page()

    pages = canvas.collect_canvas(SimpleNamespace(contexts=[Ctx()]), now=NOW, base_url=BASE, use_api=False)
    assert pages == [] or all(p.kind == "canvas" for p in pages)
    assert seen["urls"][0] == f"{BASE}/courses" and seen.get("closed") is True
