"""Moodle's own read endpoints (docs/PORTAL_READER_SPEC.md section 4.2), GET only.

A signed-in Moodle page holds `M.cfg.sesskey`. Moodle's pages ask `/lib/ajax/service.php?sesskey=...` for
their data with JSON method calls; this reader sends the same calls as GET requests, with the call list in
the `args` query parameter (the form Moodle's own `core/ajax` uses for its cached GET requests), through the
agent Chrome's context so the owner's session cookies go with them.

Hard rules, checked in code:
- Only the four read methods in ALLOWED_METHODS can be named. Any other method raises MethodRefused before a
  URL is even built. Nothing is ever POSTed: the fetcher only GETs.
- Every URL is on the site's allowed hosts and charged to the page budget and the time limit first.
- A redirect, or Moodle's "require login" error, is a sign-in: SessionExpired, reported to the owner.
- Text from Moodle (event names, descriptions, notifications) is site data: html_to_text drops hidden content,
  and the pipeline wraps it as untrusted like every other page.

Untested on a live Moodle: whether a site's service.php answers GET (stock Moodle reads the call list from
the request body). When it does not, collect_moodle falls back to the HTML pages (dashboard timeline and the
upcoming-events calendar page).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone, tzinfo
from typing import Any, Callable
from urllib.parse import urlencode

from secretary.collectors.base import FetchedPage
from secretary.collectors.canvas_api import Fetch, FetchResponse, html_to_text, strip_json_guard
from secretary.collectors.cdp import SessionExpired
from secretary.collectors.sites import SiteRunReport
from secretary.safety.allowlist import is_site_url_allowed

SERVICE_PATH = "/lib/ajax/service.php"
ACTION_EVENTS = "core_calendar_get_action_events_by_timesort"
COURSES = "core_course_get_enrolled_courses_by_timeline_classification"
UPCOMING = "core_calendar_get_calendar_upcoming_view"
NOTIFICATIONS = "message_popup_get_popup_notifications"
# The hard-coded allowlist: read-only methods. No other method name can be sent.
ALLOWED_METHODS: frozenset[str] = frozenset({ACTION_EVENTS, COURSES, UPCOMING, NOTIFICATIONS})

MAX_EVENTS = 100
MAX_NOTIFICATIONS = 20
MAX_BODY_CHARS = 4000
_LOGIN_ERRORS = {"servicerequireslogin", "requireloginerror", "sitepolicynotagreed"}
_SESSKEY_RE = re.compile(r'"sesskey"\s*:\s*"([A-Za-z0-9]{6,32})"')
_USERID_RE = re.compile(r'data-userid="(\d{1,10})"|"userId"\s*:\s*(\d{1,10})')


class MethodRefused(ValueError):
    """A Moodle method name that is not on the read-only allowlist."""


def sesskey_from_html(html: str | None) -> str | None:
    """The page's `M.cfg.sesskey` (letters and digits only), or None."""
    m = _SESSKEY_RE.search(html or "")
    return m.group(1) if m else None


def userid_from_html(html: str | None) -> int:
    m = _USERID_RE.search(html or "")
    return int(m.group(1) or m.group(2)) if m else 0


def call_url(base_url: str, sesskey: str, method: str, args: dict[str, Any]) -> str:
    """The GET URL for one allowed method. Raises MethodRefused for anything else."""
    if method not in ALLOWED_METHODS:
        raise MethodRefused(method)
    if not re.fullmatch(r"[A-Za-z0-9]{6,32}", sesskey or ""):
        raise ValueError("bad sesskey")
    calls = json.dumps([{"index": 0, "methodname": method, "args": args}], separators=(",", ":"))
    return base_url.rstrip("/") + SERVICE_PATH + "?" + urlencode({"sesskey": sesskey, "info": method,
                                                                    "args": calls})


def default_args(method: str, *, now: datetime, userid: int = 0) -> dict[str, Any]:
    ts = int(now.timestamp())
    return {
        ACTION_EVENTS: {"limitnum": 50, "timesortfrom": ts - 14 * 86400, "timesortto": ts + 120 * 86400,
                        "limittononsuspendedevents": True},
        COURSES: {"offset": 0, "limit": 0, "classification": "inprogress", "sort": "fullname"},
        UPCOMING: {"courseid": 1, "categoryid": 0},
        NOTIFICATIONS: {"useridto": userid, "newestfirst": 1, "limit": MAX_NOTIFICATIONS, "offset": 0},
    }[method]


def _when(ts: Any, tz: tzinfo) -> str:
    try:
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(tz)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return f"{dt.isoformat()} ({dt.strftime('%a %d %b %Y, %H:%M')})"


class MoodleApiReader:
    """Calls the allowed methods for one site run. `charge(url)` is the run's budget and time check: it raises
    the reader's RunLimit when either is used up (what was read so far is kept by the caller)."""

    def __init__(self, fetch: Fetch, *, base_url: str, sesskey: str, allowed_hosts: tuple[str, ...],
                 report: SiteRunReport, charge: Callable[[str], None], now: datetime, tz: tzinfo | None = None,
                 userid: int = 0) -> None:
        self.fetch, self.base_url, self.sesskey = fetch, base_url.rstrip("/"), sesskey
        self.allowed, self.report, self.charge = allowed_hosts, report, charge
        self.now, self.tz, self.userid = now, tz or now.tzinfo or timezone.utc, userid
        self.courses: dict[int, dict[str, str]] = {}

    def call(self, method: str, args: dict[str, Any] | None = None) -> Any | None:
        """The method's data, or None when it failed (recorded on the report)."""
        url = call_url(self.base_url, self.sesskey, method,
                       args if args is not None else default_args(method, now=self.now, userid=self.userid))
        if not is_site_url_allowed(url, self.allowed):
            raise PermissionError("Moodle service host is not an allowed host")
        self.charge(url)
        r: FetchResponse = self.fetch(url)
        if 300 <= r.status < 400:
            raise SessionExpired("Moodle session expired: the service redirected", url=self.base_url)
        if r.status >= 400:
            self.report.fail(method, r.status)
            return None
        try:
            body = json.loads(strip_json_guard(r.text))
        except ValueError:
            self.report.fail(method, "not_json")
            return None
        if isinstance(body, dict):  # a service-level error, e.g. {"error": "...", "errorcode": "..."}
            code = str(body.get("errorcode") or "")
            if code in _LOGIN_ERRORS:
                raise SessionExpired("Moodle session expired", url=self.base_url)
            self.report.fail(method, code or "error")
            return None
        first = body[0] if isinstance(body, list) and body and isinstance(body[0], dict) else None
        if first is None:
            self.report.fail(method, "bad_shape")
            return None
        if first.get("error"):
            exc = first.get("exception") if isinstance(first.get("exception"), dict) else {}
            code = str(exc.get("errorcode") or "error")
            if code in _LOGIN_ERRORS:
                raise SessionExpired("Moodle session expired", url=self.base_url)
            self.report.fail(method, code[:40])
            return None
        self.report.count(f"moodle_{method.split('_', 1)[0]}_ok")
        return first.get("data")

    # ---- parsing (pure) ----

    def _url(self, value: Any) -> str | None:
        url = str(value or "")
        return url if url and is_site_url_allowed(url, self.allowed) else None

    def remember_courses(self, data: Any) -> None:
        courses = data.get("courses") if isinstance(data, dict) else None
        for c in courses or []:
            if isinstance(c, dict) and isinstance(c.get("id"), int):
                self.courses[c["id"]] = {"short": str(c.get("shortname") or "")[:60],
                                         "full": str(c.get("fullname") or "")[:200]}
        self.report.count("courses", len(self.courses))

    def event_pages(self, data: Any, seen: set[str]) -> list[FetchedPage]:
        out: list[FetchedPage] = []
        events = data.get("events") if isinstance(data, dict) else None
        for ev in (events or [])[:MAX_EVENTS]:
            if not isinstance(ev, dict) or ev.get("id") is None:
                continue
            ext = f"moodle_event_{ev['id']}"
            if ext in seen:
                continue
            seen.add(ext)
            course = ev.get("course") if isinstance(ev.get("course"), dict) else {}
            action = ev.get("action") if isinstance(ev.get("action"), dict) else {}
            known = self.courses.get(course.get("id")) if isinstance(course.get("id"), int) else None
            short = str(course.get("shortname") or (known or {}).get("short") or "")[:60]
            full = str(course.get("fullname") or (known or {}).get("full") or "")[:200]
            name = " ".join(str(ev.get("name") or ev.get("activityname") or "").split())[:200]
            if not name:
                continue
            prefix = f"[{short}] " if short else ""
            when = _when(ev.get("timesort") or ev.get("timestart"), self.tz)
            lines = [f"{prefix}{name}"]
            if full:
                lines.append(f"Course: {full}")
            if when:
                due = ev.get("eventtype") in ("due", "close", "expectcompletionon")
                lines.append(("Due: " if due else "When: ") + when)
            desc = html_to_text(str(ev.get("description") or ""))
            if desc:
                lines.append(desc)
            out.append(FetchedPage(kind="moodle", source_name=(f"moodle:{short}" if short else "moodle:calendar")[:120],
                                   external_id=ext, title=f"{prefix}{name}"[:200],
                                   body_text="\n".join(lines)[:MAX_BODY_CHARS],
                                   url=self._url(ev.get("url") or action.get("url")),
                                   received=self.now))
        return out

    def notification_pages(self, data: Any) -> list[FetchedPage]:
        out: list[FetchedPage] = []
        notes = data.get("notifications") if isinstance(data, dict) else None
        for n in (notes or [])[:MAX_NOTIFICATIONS]:
            if not isinstance(n, dict) or n.get("id") is None:
                continue
            subject = " ".join(str(n.get("subject") or "").split())[:200]
            text = html_to_text(str(n.get("fullmessagehtml") or n.get("fullmessage") or n.get("smallmessage") or ""))
            if not subject and not text:
                continue
            when = _when(n.get("timecreated"), self.tz)
            body = "\n".join(x for x in (subject, f"Sent: {when}" if when else "", text) if x)
            out.append(FetchedPage(kind="moodle", source_name="moodle:notifications",
                                   external_id=f"moodle_notification_{n['id']}", title=subject or "Moodle notification",
                                   body_text=body[:MAX_BODY_CHARS], url=self._url(n.get("contexturl")),
                                   received=self.now))
        return out

    def read_all(self) -> tuple[list[FetchedPage], bool]:
        """(pages, worked): worked is False when no method answered (the caller then reads the HTML pages)."""
        answered = 0
        courses = self.call(COURSES)
        if courses is not None:
            answered += 1
            self.remember_courses(courses)
        seen: set[str] = set()
        pages: list[FetchedPage] = []
        for method in (ACTION_EVENTS, UPCOMING):
            data = self.call(method)
            if data is not None:
                answered += 1
                pages += self.event_pages(data, seen)
        notes = self.call(NOTIFICATIONS)
        if notes is not None:
            answered += 1
            pages += self.notification_pages(notes)
        self.report.count("moodle_events", sum(1 for p in pages if p.external_id.startswith("moodle_event_")))
        return pages, answered > 0

