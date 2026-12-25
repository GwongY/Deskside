"""Finding lecture recordings three ways (Part 3):

1. Mail and announcements: recognises "recording is available / uploaded" in English and Chinese
   for followed courses.
2. Daily look: checks each followed course's recording page once a day via the existing site reader
   (`ReadOnlyPage` + optional Teach mode recipe).
3. On request: the student pastes a link or asks for a course.

Every URL goes through `hosts.check_recording_link` first:
- Known recording hosts (Panopto, Zoom, Microsoft Stream/SharePoint) and the student's own sites -> allowed.
- Unknown safe https host -> ask the student once with a card (`status='awaiting_host'`).
- Look-alike, non-https, IP/local, or malformed host -> refused, never stored or opened.
Nothing here extracts, logs, or stores any recording password (out of scope for Part 3).
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import urlsplit

from secretary.lectures.hosts import (
    LinkDecision,
    check_recording_link,
    load_approved_hosts,
    student_site_hosts,
)
from secretary.lectures.store import (
    FollowedCourse,
    RecordingRow,
    list_followed_courses,
    normalize_course,
    record_discovery,
    recording_key_from_meta,
    recording_key_from_url,
    set_course_checked,
)
from secretary.safety.phishing import unwrap_url

DAILY_LOOK_INTERVAL = timedelta(hours=24)

_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")
_DATE_RE = re.compile(r"\b(20\d{2}[-/](?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01]))\b")

# Recognise "recording is available / uploaded" in English and Chinese (Traditional & Simplified).
_RECORDING_EN_RE = re.compile(
    r"\b(?:"
    r"(?:lecture|class|session|course|video|panopto|zoom|stream)\s+(?:recording|video|replay)s?\s+"
    r"(?:is|are|has\s+been|was|were|now)?\s*(?:now\s+)?(?:available|uploaded|posted|ready|online|published|released)"
    r"|recordings?\s+(?:is|are|has\s+been|was|were|now)?\s*(?:now\s+)?(?:available|uploaded|posted|ready|online|published|released)"
    r"|recorded\s+lecture\s+(?:is|are|now)?\s*(?:available|uploaded|posted|ready|online)"
    r"|new\s+(?:lecture\s+)?recording\s+(?:available|uploaded|posted|ready)"
    r"|watch\s+the\s+(?:lecture\s+|class\s+)?recording"
    r"|recording\s+(?:link|now\s+live)"
    r")\b",
    re.IGNORECASE,
)
_RECORDING_ZH_RE = re.compile(
    r"(?:錄影|錄像|录像|回放|重溫|重温).{0,16}(?:已上載|已上傳|已上传|已發佈|已發布|已发布|已準備|已准备|上載咗|上傳了|上传了|可以睇|可觀看|可观看|可重溫|可重温|上线|上線|ready|available)"
    r"|(?:已上載|已上傳|已上传|已發佈|已發布|已发布).{0,12}(?:課堂|課程|讲座|講座|lecture)?(?:錄影|錄像|录像|回放)"
    r"|(?:課堂錄影|課程錄影|课堂录像|课程录像)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FoundLink:
    url: str
    title: str
    recorded_at: str | None = None


@dataclass(frozen=True)
class DiscoveryOutcome:
    action: Literal["discovered", "duplicate", "awaiting_host", "refused", "ignored"]
    course: str | None = None
    title: str = ""
    host: str = ""
    reason: str = ""
    recording_id: int | None = None
    needs_host_approval: bool = False
    message: str = ""


def is_recording_announcement(text: str) -> bool:
    """True when text announces a lecture recording is available/uploaded (EN or ZH)."""
    sample = text or ""
    return bool(_RECORDING_EN_RE.search(sample) or _RECORDING_ZH_RE.search(sample))


def extract_urls(text: str) -> list[str]:
    """Extract URLs from text without fetching them, unwrapping SafeLinks/Proofpoint wrappers."""
    out: list[str] = []
    seen: set[str] = set()
    for m in _URL_RE.finditer(text or ""):
        raw = m.group(0).rstrip(".,;:!?。，；：！？")
        unwrapped = unwrap_url(raw)
        if unwrapped and unwrapped not in seen:
            seen.add(unwrapped)
            out.append(unwrapped)
    return out


def _extract_date(text: str, fallback: str | None = None) -> str | None:
    m = _DATE_RE.search(text or "")
    if m:
        parts = m.group(1).replace("/", "-").split("-")
        return f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    if fallback:
        return fallback[:10]
    return None


def match_followed_courses(text: str, followed: Iterable[FollowedCourse]) -> list[str]:
    """Return followed course codes mentioned in `text` (boundary-aware so BIO101 != BIO1010)."""
    hay = (text or "").upper()
    hits: list[str] = []
    for fc in followed:
        code = fc.course.upper()
        # Allow optional space/hyphen between letters and digits, e.g. BIO101 or BIO 101 or BIO-101
        m = re.match(r"^([A-Z]+)(\d+[A-Z]?)$", code)
        if m:
            pat = rf"(?<![A-Z0-9]){re.escape(m.group(1))}[\s\-]?{re.escape(m.group(2))}(?![A-Z0-9])"
        else:
            pat = rf"(?<![A-Z0-9]){re.escape(code)}(?![A-Z0-9])"
        if re.search(pat, hay):
            hits.append(fc.course)
    return hits


def _evaluate_candidate_url(
    conn: sqlite3.Connection,
    url: str,
    *,
    course: str,
    title: str,
    recorded_at: str | None,
    source_kind: str,
    now: datetime,
    site_hosts: tuple[str, ...] | None = None,
    approved_hosts: tuple[str, ...] | None = None,
) -> DiscoveryOutcome:
    s_hosts = site_hosts if site_hosts is not None else student_site_hosts(conn)
    a_hosts = approved_hosts if approved_hosts is not None else load_approved_hosts(conn)
    decision: LinkDecision = check_recording_link(url, site_hosts=s_hosts, approved_hosts=a_hosts)
    if decision.verdict == "refused":
        msg = (
            f"Refused recording link on {decision.host or 'invalid address'} ({decision.reason.replace('_', ' ')})."
        )
        return DiscoveryOutcome(
            action="refused",
            course=course,
            title=title,
            host=decision.host,
            reason=decision.reason,
            message=msg,
        )

    key = recording_key_from_url(url)
    if decision.verdict == "ask":
        rec, created = record_discovery(
            conn,
            recording_key=key,
            course=course,
            title=title,
            recorded_at=recorded_at,
            host=decision.host,
            source_kind=source_kind,
            status="awaiting_host",
            now=now,
        )
        return DiscoveryOutcome(
            action="awaiting_host" if created or rec.status == "awaiting_host" else "duplicate",
            course=course,
            title=rec.title,
            host=decision.host,
            reason=decision.reason,
            recording_id=rec.id,
            needs_host_approval=(created or rec.status == "awaiting_host"),
            message=(
                f"Found a {course} recording on {decision.host}, which is not on your approved recording hosts yet. "
                f"Approve {decision.host} once?"
                if (created or rec.status == "awaiting_host")
                else f"Already tracked {course}: {rec.title}."
            ),
        )

    rec, created = record_discovery(
        conn,
        recording_key=key,
        course=course,
        title=title,
        recorded_at=recorded_at,
        host=decision.host,
        source_kind=source_kind,
        status="pending",
        now=now,
    )
    if not created:
        return DiscoveryOutcome(
            action="duplicate",
            course=course,
            title=rec.title,
            host=decision.host,
            recording_id=rec.id,
            message=f"Already tracked {course}: {rec.title}.",
        )
    return DiscoveryOutcome(
        action="discovered",
        course=course,
        title=rec.title,
        host=decision.host,
        recording_id=rec.id,
        message=f"Found new {course} recording on {decision.host}: {rec.title}.",
    )


# ---------- 1. Mail and announcements ----------

def discover_from_text(
    conn: sqlite3.Connection,
    *,
    title: str,
    body: str,
    url: str | None = None,
    source_kind: str = "mail",
    course_hint: str | None = None,
    received_at: str | None = None,
    now: datetime,
) -> list[DiscoveryOutcome]:
    """Recognise recording announcements in English/Chinese mail or announcements for followed courses."""
    followed = list_followed_courses(conn, only_enabled=True)
    if not followed:
        return []
    combined = f"{title or ''}\n{body or ''}"
    if not is_recording_announcement(combined):
        return []

    courses = match_followed_courses(combined, followed)
    if not courses and course_hint:
        try:
            code = normalize_course(course_hint)
            if any(fc.course.upper() == code for fc in followed):
                courses = [code]
        except ValueError:
            pass
    if not courses:
        return []

    urls: list[str] = []
    if url:
        urls.append(unwrap_url(url))
    for u in extract_urls(body):
        if u not in urls:
            urls.append(u)

    rec_date = _extract_date(combined, fallback=received_at)
    clean_title = " ".join((title or "Lecture recording").split())[:200]
    s_hosts = student_site_hosts(conn)
    a_hosts = load_approved_hosts(conn)
    outcomes: list[DiscoveryOutcome] = []

    for course in courses:
        if urls:
            for u in urls:
                outcomes.append(
                    _evaluate_candidate_url(
                        conn,
                        u,
                        course=course,
                        title=clean_title,
                        recorded_at=rec_date,
                        source_kind=source_kind,
                        now=now,
                        site_hosts=s_hosts,
                        approved_hosts=a_hosts,
                    )
                )
        else:
            key = recording_key_from_meta(course, rec_date, clean_title)
            rec, created = record_discovery(
                conn,
                recording_key=key,
                course=course,
                title=clean_title,
                recorded_at=rec_date,
                host=None,
                source_kind=source_kind,
                status="discovered",
                now=now,
            )
            outcomes.append(
                DiscoveryOutcome(
                    action="discovered" if created else "duplicate",
                    course=course,
                    title=rec.title,
                    recording_id=rec.id,
                    message=(
                        f"Noted {course} recording announcement: {rec.title} (no direct link in message)."
                        if created
                        else f"Already tracked {course}: {rec.title}."
                    ),
                )
            )
    return outcomes


# ---------- 2. Daily look ----------

def courses_due_for_daily_look(conn: sqlite3.Connection, *, now: datetime) -> list[FollowedCourse]:
    """Followed courses with a configured recording page not checked in the last 24 hours."""
    utc_now = now.astimezone(timezone.utc)
    due: list[FollowedCourse] = []
    for fc in list_followed_courses(conn, only_enabled=True):
        if not fc.page_url:
            continue
        if not fc.last_checked_at:
            due.append(fc)
            continue
        try:
            last = datetime.fromisoformat(fc.last_checked_at).astimezone(timezone.utc)
        except ValueError:
            due.append(fc)
            continue
        if utc_now - last >= DAILY_LOOK_INTERVAL:
            due.append(fc)
    return due


def teach_setup_message(course: str) -> str:
    """Prompt shown the first time a followed course has no recording page set."""
    return (
        f"I don't have a recording page for {course} yet. "
        "Paste the link once or use Teach mode to show me where the recordings are."
    )


def run_daily_look(
    conn: sqlite3.Connection,
    reader: Callable[[FollowedCourse], Iterable[FoundLink]],
    *,
    now: datetime,
) -> list[DiscoveryOutcome]:
    """Check every due followed course's recording page once using `reader` (existing site reader)."""
    s_hosts = student_site_hosts(conn)
    a_hosts = load_approved_hosts(conn)
    outcomes: list[DiscoveryOutcome] = []
    for fc in courses_due_for_daily_look(conn, now=now):
        links = list(reader(fc))
        for item in links:
            outcomes.append(
                _evaluate_candidate_url(
                    conn,
                    item.url,
                    course=fc.course,
                    title=item.title or f"{fc.course} recording",
                    recorded_at=item.recorded_at or _extract_date(item.title, fallback=now.date().isoformat()),
                    source_kind="daily_look",
                    now=now,
                    site_hosts=s_hosts,
                    approved_hosts=a_hosts,
                )
            )
        set_course_checked(conn, fc.course, now=now)
    return outcomes


def make_portal_reader(
    conn: sqlite3.Connection,
    session_factory: Callable[[FollowedCourse], Any],
    *,
    llm: Any = None,
) -> Callable[[FollowedCourse], list[FoundLink]]:
    """Wrap the existing `collectors.portal.reader.read_portal` for daily recording-page checks."""
    from secretary.collectors.portal.reader import read_portal

    def _read(fc: FollowedCourse) -> list[FoundLink]:
        if not fc.page_url:
            return []
        session = session_factory(fc)
        pages = read_portal(session, start_url=fc.page_url, llm=llm, recipe=fc.recipe)
        found: list[FoundLink] = []
        seen: set[str] = set()
        for page in pages:
            page_url = getattr(page, "url", "") or ""
            page_title = getattr(page, "title", "") or f"{fc.course} recording"
            page_text = getattr(page, "text", "") or ""
            candidates = [page_url, *extract_urls(page_text)]
            for u in candidates:
                if not u or u in seen:
                    continue
                if u == page_url and not is_recording_announcement(page_title + "\n" + page_text):
                    # Skip the listing page itself unless it looks like a recording page
                    host = (urlsplit(u).hostname or "").lower()
                    if check_recording_link(u, site_hosts=(), approved_hosts=()).verdict != "allowed":
                        continue
                    if host == (urlsplit(fc.page_url).hostname or "").lower():
                        continue
                seen.add(u)
                found.append(
                    FoundLink(
                        url=u,
                        title=page_title[:200],
                        recorded_at=_extract_date(page_title + "\n" + page_text),
                    )
                )
        return found

    return _read


# ---------- 3. On request ----------

def discover_from_request(
    conn: sqlite3.Connection,
    *,
    text: str = "",
    url: str | None = None,
    course: str | None = None,
    title: str | None = None,
    now: datetime,
) -> DiscoveryOutcome:
    """Handle a student's pasted recording link or request to check a course."""
    target_url = unwrap_url(url) if url else None
    if not target_url:
        urls = extract_urls(text)
        target_url = urls[0] if urls else None

    code: str | None = None
    if course:
        code = normalize_course(course)
    else:
        followed = list_followed_courses(conn, only_enabled=True)
        matched = match_followed_courses(text, followed)
        if matched:
            code = matched[0]
        else:
            cm = re.search(r"\b([A-Za-z]{2,6})\s?(\d{3,4}[A-Za-z]?)\b", text or "")
            if cm:
                code = normalize_course(cm.group(1) + cm.group(2))

    if target_url:
        chosen_course = code or "GENERAL"
        rec_date = _extract_date(text, fallback=now.date().isoformat())
        rec_title = (title or f"{chosen_course} recording").strip()[:200]
        return _evaluate_candidate_url(
            conn,
            target_url,
            course=chosen_course,
            title=rec_title,
            recorded_at=rec_date,
            source_kind="request",
            now=now,
        )

    if code:
        fc = next((c for c in list_followed_courses(conn, only_enabled=True) if c.course.upper() == code), None)
        if fc is None or not fc.page_url:
            return DiscoveryOutcome(
                action="ignored",
                course=code,
                message=teach_setup_message(code),
            )
        return DiscoveryOutcome(
            action="ignored",
            course=code,
            message=f"Ready to check {code}'s recording page ({urlsplit(fc.page_url).hostname or ''}).",
        )

    return DiscoveryOutcome(
        action="ignored",
        message="Paste a recording link or name a course (for example, \"BIO101\").",
    )
