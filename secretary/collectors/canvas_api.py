"""Canvas adapter: read Canvas's own JSON endpoints with the student's signed-in session (spec section 4.1).

Read only. Every request is a GET to the site's own allowed hosts (https only), sent from the agent
Chrome's browser context so it carries the session cookie exactly as Canvas's own pages do: no API key,
no token, no password. Nothing is filled, typed, posted or uploaded, and a redirect to a sign-in page
raises SessionExpired (the existing "please sign in" DM flow).

The HTTP side is one injected function, `fetch(url) -> FetchResponse`, so the whole adapter runs offline
in tests with JSON fixtures. `playwright_fetcher(context)` is the live one (`context.request.get`).

Output: one FetchedPage per assignment, announcement, calendar event, planner item and unread
conversation (deduplicated by external id). Grades and submission states go into the SiteRunReport,
never to triage: collect_all stores the grades and closes the deadlines of submitted assignments.
Modules and files are read (names and dates only) and counted; they are not sent to the model.

Limits per run (the site's settings): `page_budget` requests in all (API and the HTML fallback together),
then the run stops cleanly with report.budget_reached; `deadline` is checked before every request, so a
request already sent can still overrun by up to its own timeout (REQUEST_TIMEOUT_MS, 15 s).
Cookie fallback: if nothing has been answered yet and the first read comes back as a sign-in redirect or
401, the same GETs go through `page_fetcher` (an in-page fetch in an already open tab of the site, same
origin, GET only, redirects not followed). Source names carry the host, so two Canvas sites never mix.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone, tzinfo
from html import unescape
from html.parser import HTMLParser
from typing import Any, Callable, Iterable, Protocol
from urllib.parse import urlencode, urljoin, urlsplit

from secretary.collectors.base import FetchedPage
from secretary.collectors.cdp import SessionExpired, is_session_expired
from secretary.collectors.sites import GradeRecord, SiteRunReport
from secretary.safety.allowlist import is_site_url_allowed
from secretary.safety.untrusted import strip_hidden_content

API = "/api/v1"
PER_PAGE = 100
MAX_PAGES_PER_ENDPOINT = 10
MAX_REDIRECTS = 5
MAX_BODY_CHARS = 20_000
CONTEXT_CODES_PER_CALL = 10  # Canvas caps calendar_events at 10 context codes per request
DENIED = (401, 403)
SUBMITTED_STATES = {"submitted", "graded", "pending_review"}
REQUEST_TIMEOUT_MS = 15_000


@dataclass(frozen=True)
class FetchResponse:
    status: int
    text: str
    headers: dict[str, str]  # lower-case names
    url: str


Fetch = Callable[[str], FetchResponse]


class HtmlFallback(Protocol):
    """The old HTML reader, used for a part whose endpoint answered 401 or 403."""

    def courses(self) -> list[dict]: ...

    def announcements(self, course: dict) -> list[FetchedPage]: ...


class _Denied(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


class RunLimit(Exception):
    """The site's page budget or time limit stopped the run; what was read so far is kept."""


class _TimeUp(RunLimit):
    pass


class _BudgetUp(RunLimit):
    pass


def playwright_fetcher(context: Any) -> Fetch:
    """GET through the CDP browser context (`context.request` shares the signed-in Chrome's cookies).
    Redirects are not followed here (max_redirects=0): the reader checks every hop's host itself."""
    request = context.request

    def fetch(url: str) -> FetchResponse:
        r = request.get(url, headers={"Accept": "application/json"}, max_redirects=0,
                        timeout=REQUEST_TIMEOUT_MS, fail_on_status_code=False)
        try:
            text = r.text()
        except Exception:  # noqa: BLE001 - a body that cannot be decoded reads as empty
            text = ""
        return FetchResponse(status=int(r.status), text=text,
                             headers={str(k).lower(): str(v) for k, v in (r.headers or {}).items()}, url=r.url)

    return fetch


# In-page read: the same GET from inside an open tab of the site, so the tab's own cookies go with it.
# The URL is an argument (never pasted into the script); the method is fixed; redirects are not followed.
_PAGE_FETCH_JS = """async (url) => {
  const r = await fetch(url, {method: 'GET', credentials: 'include', redirect: 'manual',
                              headers: {'Accept': 'application/json'}});
  if (r.type === 'opaqueredirect') { return {status: 302, opaque: true, text: '', headers: {}, url: url}; }
  const headers = {};
  r.headers.forEach((v, k) => { headers[k.toLowerCase()] = v; });
  return {status: r.status, opaque: false, text: await r.text(), headers: headers, url: r.url || url};
}"""


def _origin(url: str) -> tuple[str, str]:
    parts = urlsplit(url or "")
    return (parts.scheme or "").lower(), (parts.hostname or "").lower()


def find_site_tab(context: Any, host: str) -> Any | None:
    """An already open tab of the site (https, same host) in the agent Chrome, or None. Nothing is opened."""
    for page in list(getattr(context, "pages", []) or []):
        try:
            if _origin(page.url) == ("https", host.lower()):
                return page
        except Exception:  # noqa: BLE001 - a closed tab
            continue
    return None


def page_fetcher(page: Any) -> Fetch:
    """Cookie fallback (spec section 4.1): GET with `fetch(url, {credentials:'include', method:'GET'})` run
    by `page.evaluate` in a tab at the site's own origin. Same-origin only: any other host is refused here
    (the reader also checks the allowed hosts first). A redirect is not followed: it means sign-in."""

    def fetch(url: str) -> FetchResponse:
        scheme, host = _origin(url)
        if scheme != "https" or (scheme, host) != _origin(page.url):
            raise PermissionError("in-page read is same-origin only")
        r = page.evaluate(_PAGE_FETCH_JS, url)
        if not isinstance(r, dict):
            raise ValueError("in-page read returned no response")
        if r.get("opaque"):
            raise SessionExpired("Canvas session expired: in-page read was redirected", url=page.url)
        headers = r.get("headers") if isinstance(r.get("headers"), dict) else {}
        return FetchResponse(status=int(r.get("status") or 0), text=str(r.get("text") or ""),
                             headers={str(k).lower(): str(v) for k, v in headers.items()},
                             url=str(r.get("url") or url))

    return fetch


# ---------- small pure helpers ----------

def strip_json_guard(text: str) -> str:
    """Canvas prefixes JSON with `while(1);` on some installs (anti-JSON-hijacking)."""
    t = (text or "").lstrip()
    return t[len("while(1);"):] if t.startswith("while(1);") else t


_NEXT_RE = re.compile(r"<([^>]+)>\s*;\s*rel=\"?next\"?", re.IGNORECASE)


def next_link(link_header: str | None) -> str | None:
    """The rel="next" URL of a Link header, or None."""
    for part in (link_header or "").split(","):
        m = _NEXT_RE.search(part)
        if m:
            return m.group(1).strip()
    return None


class _TextExtractor(HTMLParser):
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "template"):
            self._skip = max(0, self._skip - 1)
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str | None) -> str:
    """Plain text of an HTML fragment. CSS-hidden content is removed first (safety/untrusted.py), so a
    hidden instruction never becomes visible text; a hidden attack leaves its [STRIPPED_HIDDEN_HTML] mark."""
    if not html:
        return ""
    cleaned, _fragments, _hits = strip_hidden_content(str(html))
    p = _TextExtractor()
    try:
        p.feed(cleaned)
        p.close()
        text = "".join(p.parts)
    except Exception:  # noqa: BLE001 - malformed HTML: fall back to tag stripping
        text = unescape(re.sub(r"<[^>]+>", " ", cleaned))
    lines = [re.sub(r"[ \t\r\f\v\xa0]+", " ", ln).strip() for ln in text.splitlines()]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip()


def parse_iso(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _api_time(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(value: Any) -> float | None:
    try:
        return None if value is None or isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        return None


# ---------- the reader ----------

class CanvasApiReader:
    def __init__(self, fetch: Fetch, *, base_url: str, now: datetime, report: SiteRunReport,
                 tz: tzinfo | None = None, allowed_hosts: Iterable[str] = (), signin_hosts: Iterable[str] = (),
                 html_fallback: HtmlFallback | None = None, deadline: float | None = None,
                 clock: Callable[[], float] = time.monotonic, max_courses: int = 20,
                 page_budget: int | None = None, fallback_fetch: Fetch | None = None) -> None:
        parts = urlsplit(base_url)
        self.base = f"{parts.scheme.lower()}://{(parts.hostname or '').lower()}"
        self.host = (parts.hostname or "").lower()
        self.fetch = fetch
        self.now = now
        self.tz = tz or now.tzinfo or timezone.utc
        self.report = report
        self.allowed = tuple(allowed_hosts) or (self.host,)
        self.signin = tuple(signin_hosts)
        self.html = html_fallback
        self.deadline = deadline
        self.clock = clock
        self.max_courses = max_courses
        self.pages: dict[str, FetchedPage] = {}
        self.courses_by_id: dict[str, dict] = {}
        self.page_budget = page_budget  # requests per run, API and HTML fallback together
        self.fallback_fetch = fallback_fetch  # in-page GET (cookie fallback), used only if every read is refused
        self._answered = 0  # requests that came back 200
        self.source_prefix = f"canvas:{self.host}:"  # two Canvas sites never share a source
        report.source_prefix = self.source_prefix

    # --- HTTP (GET only, own hosts only) ---

    def _check_time(self) -> None:
        """Before every request. A request already sent can still overrun by up to its own timeout."""
        if self.deadline is not None and self.clock() >= self.deadline:
            self.report.time_limit_hit = True
            raise _TimeUp()

    def charge(self, url: str, *, timed: bool = True) -> None:
        """Before every request of the run (API or the HTML fallback's page opens): time, then budget."""
        if timed:
            self._check_time()
        if self.page_budget is not None and self.report.requests >= self.page_budget:
            self.report.budget_reached = True
            raise _BudgetUp()
        self.report.requests += 1
        self.report.hosts.add((urlsplit(url).hostname or "").lower())

    def _can_fall_back(self) -> bool:
        return self.fallback_fetch is not None and self.fetch is not self.fallback_fetch and self._answered == 0

    def _fall_back(self) -> None:
        self.fetch = self.fallback_fetch  # type: ignore[assignment]
        self.report.fallbacks.append("in_page_fetch")

    def _request(self, endpoint: str, url: str) -> FetchResponse | None:
        """GET with the browser context; if nothing has been answered yet and the first reads come back as
        sign-in or 401, the same GET once more from inside the open site tab (cookie fallback)."""
        try:
            resp = self._request_once(endpoint, url)
        except SessionExpired:
            if not self._can_fall_back():
                raise
            self._fall_back()
            resp = self._request_once(endpoint, url)
        else:
            if resp is not None and resp.status == 401 and self._can_fall_back():
                self._fall_back()
                resp = self._request_once(endpoint, url)
        if resp is not None and resp.status == 200:
            self._answered += 1
        return resp

    def _request_once(self, endpoint: str, url: str) -> FetchResponse | None:
        for _hop in range(MAX_REDIRECTS + 1):
            self._check_time()
            if not is_site_url_allowed(url, self.allowed):
                self.report.fail(endpoint, "refused_host")
                return None
            self.charge(url, timed=False)  # the time was checked just above
            try:
                resp = self.fetch(url)
            except SessionExpired:
                raise
            except Exception as e:  # noqa: BLE001 - type only: messages may hold page text
                self.report.fail(endpoint, type(e).__name__)
                return None
            if 300 <= resp.status < 400:
                loc = resp.headers.get("location", "")
                if not loc:
                    self.report.fail(endpoint, resp.status)
                    return None
                nxt = urljoin(url, loc)
                if is_session_expired(nxt, signin_hosts=self.signin, site_hosts=self.allowed):
                    raise SessionExpired("Canvas session expired: redirect to sign-in", url=nxt)
                url = nxt
                continue
            final = resp.url or url
            ctype = resp.headers.get("content-type", "")
            html = resp.text if "html" in ctype.lower() else None
            if final != url and not is_site_url_allowed(final, self.allowed):
                if is_session_expired(final, signin_hosts=self.signin, site_hosts=self.allowed, html=html):
                    raise SessionExpired("Canvas session expired: sent to sign-in", url=final)
                self.report.fail(endpoint, "refused_host")
                return None
            if html is not None and is_session_expired(final, signin_hosts=self.signin, site_hosts=self.allowed,
                                                       html=html):
                raise SessionExpired("Canvas session expired: sign-in page", url=final)
            return resp
        self.report.fail(endpoint, "too_many_redirects")
        return None

    def _get_list(self, endpoint: str, path: str, params: list[tuple[str, str]], *,
                  max_pages: int = MAX_PAGES_PER_ENDPOINT) -> list[dict] | None:
        """All pages of a list endpoint (Link rel="next"). Raises _Denied on a 401/403 first page."""
        params = [*params, ("per_page", str(PER_PAGE))]
        url: str | None = f"{self.base}{API}{path}?{urlencode(params)}"
        out: list[dict] = []
        for page_no in range(max_pages):
            if url is None:
                break
            resp = self._request(endpoint, url)
            if resp is None:
                return out if page_no else None
            if resp.status in DENIED:
                self.report.fail(endpoint, resp.status)
                if page_no == 0:
                    raise _Denied(resp.status)
                break
            if resp.status != 200:
                self.report.fail(endpoint, resp.status)
                return out if page_no else None
            try:
                data = json.loads(strip_json_guard(resp.text))
            except ValueError:
                self.report.fail(endpoint, "bad_json")
                return out if page_no else None
            if not isinstance(data, list):
                self.report.fail(endpoint, "not_a_list")
                return out if page_no else None
            out.extend(x for x in data if isinstance(x, dict))
            url = next_link(resp.headers.get("link"))
        self.report.count(endpoint, len(out))
        return out

    # --- page building ---

    def _safe_url(self, url: Any) -> str | None:
        if not url or not isinstance(url, str):
            return None
        full = urljoin(self.base + "/", url.strip())
        return full[:500] if is_site_url_allowed(full, self.allowed) else None

    def _fmt(self, value: Any) -> str | None:
        dt = parse_iso(value)
        if dt is None:
            return None
        local = dt.astimezone(self.tz)
        return f"{local:%a %d %b %Y %H:%M} ({getattr(self.tz, 'key', None) or local.tzname()})"

    def _course_name(self, course_id: Any, fallback: str | None = None) -> str:
        c = self.courses_by_id.get(str(course_id)) if course_id is not None else None
        name = (c or {}).get("name") or fallback or "Canvas"
        return " ".join(str(name).split())[:120]

    def _add(self, ext: str, *, course: str, title: str, lines: list[str], description: Any,
             url: Any, received: Any) -> None:
        if ext in self.pages:  # first reader wins (assignments before planner): no flip-flopping versions
            return
        title = " ".join(str(title or "").split())[:300] or "Untitled"
        body = "\n".join(ln for ln in lines if ln)
        text = html_to_text(description)
        if text:
            body += "\n\n" + text
        self.pages[ext] = FetchedPage(
            kind="canvas", source_name=self.source_name(course), external_id=ext, title=title,
            body_text=body[:MAX_BODY_CHARS], url=self._safe_url(url),
            received=parse_iso(received) or self.now,
        )

    def source_name(self, course: str) -> str:
        return f"{self.source_prefix}{course}"[:120]

    # --- endpoints ---

    def _courses(self) -> list[dict]:
        try:
            rows = self._get_list("courses", "/users/self/courses",
                                  [("enrollment_state", "active"), ("include[]", "term")]) or []
            courses = [{"id": str(c["id"]), "name": c.get("name") or c.get("course_code") or str(c["id"]),
                        "code": c.get("course_code") or ""} for c in rows if c.get("id") is not None]
        except _Denied:
            courses = []
            if self.html is not None:
                self.report.fallbacks.append("courses")
                courses = [{"id": str(c["id"]), "name": c.get("name") or str(c["id"]), "code": ""}
                           for c in self.html.courses()]
        for c in courses:
            self.courses_by_id[c["id"]] = c
        return courses[: self.max_courses]

    def _assignments(self, course: dict) -> None:
        for bucket in ("upcoming", "overdue"):
            try:
                rows = self._get_list("assignments", f"/courses/{course['id']}/assignments",
                                      [("include[]", "submission"), ("bucket", bucket)]) or []
            except _Denied:
                return  # no HTML reader for assignments; the failure is in the report
            for a in rows:
                self._assignment(course, a)

    def _assignment(self, course: dict, a: dict) -> None:
        if a.get("id") is None:
            return
        aid = str(a["id"])
        ext = f"canvas_assignment_{aid}"
        name = a.get("name") or "Assignment"
        lines = [f"Course: {course['name']}" + (f" ({course['code']})" if course.get("code") else ""),
                 f"Assignment: {name}", f"Due: {self._fmt(a.get('due_at')) or 'no due date'}"]
        if a.get("lock_at"):
            lines.append(f"Closes: {self._fmt(a.get('lock_at'))}")
        pts = _num(a.get("points_possible"))
        if pts is not None:
            lines.append(f"Points: {pts:g}")
        self._add(ext, course=course["name"], title=name, lines=lines, description=a.get("description"),
                  url=a.get("html_url"), received=a.get("updated_at") or a.get("created_at"))
        sub = a.get("submission") if isinstance(a.get("submission"), dict) else {}
        if (sub.get("workflow_state") in SUBMITTED_STATES or sub.get("submitted_at") or sub.get("excused")):
            self.report.closed_external_ids.add(ext)
        if _num(sub.get("score")) is not None or sub.get("grade"):
            self.report.grades.append(GradeRecord(
                course_id=course["id"], course_name=course["name"], title=str(name)[:300], assignment_id=aid,
                score=_num(sub.get("score")), points_possible=pts,
                grade=str(sub["grade"]) if sub.get("grade") is not None else None,
                graded_at=sub.get("graded_at"), url=self._safe_url(a.get("html_url"))))

    def _announcements(self, courses: list[dict]) -> None:
        start, end = _api_time(self.now - timedelta(days=30)), _api_time(self.now + timedelta(days=1))
        for i in range(0, len(courses), CONTEXT_CODES_PER_CALL):
            chunk = courses[i:i + CONTEXT_CODES_PER_CALL]
            params = [("context_codes[]", f"course_{c['id']}") for c in chunk]
            try:
                rows = self._get_list("announcements", "/announcements",
                                      [*params, ("start_date", start), ("end_date", end)]) or []
            except _Denied:
                self._announcements_from_html(chunk)
                continue
            for a in rows:
                if a.get("id") is None:
                    continue
                cid = str(a.get("context_code", "")).removeprefix("course_")
                course = self._course_name(cid)
                posted = a.get("posted_at") or a.get("created_at")
                self._add(f"canvas_topic_{a['id']}", course=course, title=a.get("title") or "Announcement",
                          lines=[f"Course: {course}", f"Announcement posted: {self._fmt(posted) or 'unknown'}"],
                          description=a.get("message"), url=a.get("html_url"), received=posted)

    def _announcements_from_html(self, courses: list[dict]) -> None:
        if self.html is None:
            return
        self.report.fallbacks.append("announcements")
        for c in courses:
            self._check_time()
            for page in self.html.announcements(c):
                course = page.source_name.removeprefix("canvas:")
                self.pages.setdefault(page.external_id, replace(page, source_name=self.source_name(course)))

    def _calendar(self, courses: list[dict]) -> None:
        start, end = _api_time(self.now - timedelta(days=1)), _api_time(self.now + timedelta(days=120))
        for i in range(0, len(courses), CONTEXT_CODES_PER_CALL):
            params = [("context_codes[]", f"course_{c['id']}") for c in courses[i:i + CONTEXT_CODES_PER_CALL]]
            try:
                rows = self._get_list("calendar_events", "/calendar_events",
                                      [("type", "event"), *params, ("start_date", start), ("end_date", end)]) or []
            except _Denied:
                continue
            for e in rows:
                if e.get("id") is None:
                    continue
                cid = str(e.get("context_code", "")).removeprefix("course_")
                course = self._course_name(cid, e.get("context_name"))
                lines = [f"Course: {course}", f"Event: {e.get('title') or 'Event'}",
                         f"Starts: {self._fmt(e.get('start_at')) or 'unknown'}"]
                if e.get("end_at") and e.get("end_at") != e.get("start_at"):
                    lines.append(f"Ends: {self._fmt(e.get('end_at'))}")
                if e.get("location_name"):
                    lines.append(f"Location: {' '.join(str(e['location_name']).split())[:200]}")
                self._add(f"canvas_event_{e['id']}", course=course, title=e.get("title") or "Event", lines=lines,
                          description=e.get("description"), url=e.get("html_url"),
                          received=e.get("updated_at") or e.get("created_at"))

    _PLANNER_TYPES = {"assignment": "Assignment", "quiz": "Quiz", "discussion_topic": "Discussion",
                      "announcement": "Announcement", "calendar_event": "Event", "planner_note": "To-do note",
                      "wiki_page": "Page", "assessment_request": "Peer review"}

    def _planner(self) -> None:
        start, end = _api_time(self.now - timedelta(days=14)), _api_time(self.now + timedelta(days=120))
        try:
            rows = self._get_list("planner", "/planner/items", [("start_date", start), ("end_date", end)]) or []
        except _Denied:
            return
        for it in rows:
            ptype = str(it.get("plannable_type") or "")
            pid = it.get("plannable_id")
            plannable = it.get("plannable") if isinstance(it.get("plannable"), dict) else {}
            if pid is None:
                continue
            if plannable.get("assignment_id") is not None or ptype == "assignment":
                ext = f"canvas_assignment_{plannable.get('assignment_id') or pid}"
            elif ptype in ("announcement", "discussion_topic"):
                ext = f"canvas_topic_{pid}"
            elif ptype == "calendar_event":
                ext = f"canvas_event_{pid}"
            else:
                ext = f"canvas_{re.sub(r'[^a-z_]', '', ptype) or 'item'}_{pid}"
            subs = it.get("submissions")
            if isinstance(subs, dict) and (subs.get("submitted") or subs.get("graded") or subs.get("excused")):
                self.report.closed_external_ids.add(ext)
            course = self._course_name(it.get("course_id"), it.get("context_name"))
            title = plannable.get("title") or plannable.get("name") or self._PLANNER_TYPES.get(ptype, "Item")
            when = it.get("plannable_date") or plannable.get("due_at") or plannable.get("todo_date")
            lines = [f"Course: {course}", f"{self._PLANNER_TYPES.get(ptype, 'Item')}: {title}",
                     f"Date: {self._fmt(when) or 'no date'}"]
            self._add(ext, course=course, title=title, lines=lines, description=plannable.get("details"),
                      url=it.get("html_url"), received=plannable.get("updated_at") or plannable.get("created_at"))

    def _conversations(self) -> None:
        try:
            rows = self._get_list("conversations", "/conversations", [("scope", "unread")], max_pages=2) or []
        except _Denied:
            return
        for c in rows:
            if c.get("id") is None:
                continue
            course = " ".join(str(c.get("context_name") or "Inbox").split())[:120]
            lines = [f"Course: {course}", f"Message received: {self._fmt(c.get('last_message_at')) or 'unknown'}"]
            text = " ".join(str(c.get("last_message") or "").split())
            self._add(f"canvas_conversation_{c['id']}", course=course, title=c.get("subject") or "(no subject)",
                      lines=lines + ([text] if text else []), description=None, url=f"{self.base}/conversations",
                      received=c.get("last_message_at"))

    def _enrollments(self) -> None:
        try:
            rows = self._get_list("enrollments", "/users/self/enrollments",
                                  [("include[]", "current_grade"), ("state[]", "active")]) or []
        except _Denied:
            return
        for e in rows:
            grades = e.get("grades") if isinstance(e.get("grades"), dict) else {}
            score, letter = _num(grades.get("current_score")), grades.get("current_grade")
            if e.get("course_id") is None or (score is None and not letter):
                continue
            cid = str(e["course_id"])
            self.report.grades.append(GradeRecord(
                course_id=cid, course_name=self._course_name(cid), title="Current total", assignment_id="",
                score=score, grade=str(letter) if letter is not None else None,
                url=self._safe_url(grades.get("html_url"))))

    def _course_content(self, course: dict) -> None:
        """Modules and files: names and dates are read and counted, not sent to the model (yet)."""
        for endpoint, path, params, pages in (
            ("modules", f"/courses/{course['id']}/modules", [("include[]", "items")], MAX_PAGES_PER_ENDPOINT),
            ("files", f"/courses/{course['id']}/files", [("sort", "updated_at"), ("order", "desc")], 1),
        ):
            try:
                rows = self._get_list(endpoint, path, params, max_pages=pages) or []
            except _Denied:
                continue
            if endpoint == "modules":
                self.report.count("module_items", sum(len(m.get("items") or []) for m in rows))

    def read(self) -> list[FetchedPage]:
        """Every part, most useful first; a time limit stops it and keeps what was read."""
        try:
            courses = self._courses()
            for c in courses:
                self._assignments(c)
            self._announcements(courses)
            self._calendar(courses)
            self._planner()
            self._conversations()
            self._enrollments()
            for c in courses:
                self._course_content(c)
        except RunLimit:
            pass  # budget or time limit: keep what was read (the report says which)
        self.report.count("pages", len(self.pages))
        return list(self.pages.values())
