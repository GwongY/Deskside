"""Find and download a course file by week and kind from Canvas (GET only, read only).

Used for requests such as "get the week 3 slides for BIO101". Never guesses a course, never picks
the nearest week, never treats module order as the week number, and never fetches a file the
lecturer locked or hid.

All existing download guards stay in place: only the student's own enabled sites and allowed hosts,
`ALLOWED_DOWNLOAD_EXTS`, the 20 MB cap (`MAX_DOWNLOAD_BYTES`), safe file names inside `notes_dir`,
and the file is never opened or executed.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Literal
from urllib.parse import unquote, urljoin, urlsplit

from secretary.agent_loop.gate import ALLOWED_DOWNLOAD_EXTS
from secretary.agent_loop.tools import MAX_DOWNLOAD_BYTES, ToolExecutionError, _safe_path_under, _safe_segment
from secretary.collectors import notes_cortex
from secretary.collectors.canvas_api import (
    DENIED,
    MAX_PAGES_PER_ENDPOINT,
    MAX_REDIRECTS,
    CanvasApiReader,
    Fetch,
    FetchResponse,
    RunLimit,
    _Denied,
    strip_json_guard,
)
from secretary.collectors.cdp import SessionExpired, is_session_expired
from secretary.collectors.sites import SiteRunReport
from secretary.safety.allowlist import is_site_url_allowed
from secretary.store import repo

FileKind = Literal["", "slides", "notes", "tutorial", "lab"]

_COURSE_CODE_RE = re.compile(r"\b([A-Za-z]{2,5})\s*-?\s*(\d{3,4}[A-Za-z]?)\b")
_NON_COURSE_PREFIXES = frozenset({
    "WEEK", "WK", "LEC", "LECTURE", "TUT", "TUTORIAL", "LAB", "MOD", "MODULE",
    "UNIT", "CHAP", "CHAPTER", "SEC", "PART", "PAGE", "ITEM", "FILE", "PDF",
    "PPT", "PPTX", "DOC", "DOCX", "HTTP", "HTTPS", "YEAR", "TERM", "SEM",
    "NOTE", "NOTES", "SLIDE", "SLIDES", "QUIZ", "EXAM", "TEST", "TASK", "ROOM",
    "HALL", "DATE", "TIME", "CODE", "LINK", "COPY", "FALL", "TEMP", "HOME",
})

# Week patterns:
# - Long words ("week", "wk", "lecture", "lec") allow trailing letters (e.g. "week03slides.pdf")
#   but NOT trailing digits (so "week13" yields 13, never 3).
# - Short "w" requires neither a digit nor a letter after the number (so "W3C" and "w3schools" do
#   not match, while "W3", "W03", "BIO101_W3_slides.pdf", "W3-notes.pdf" do).
_WEEK_LONG_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:week|wk|lecture|lec)\s*[-_.]?\s*0*(\d{1,2})(?![0-9])",
    re.IGNORECASE,
)
_WEEK_SHORT_RE = re.compile(
    r"(?<![A-Za-z0-9])w\s*[-_.]?\s*0*(\d{1,2})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_WEEK_ZH_RE = re.compile(r"第\s*([0-9]{1,2}|[零〇一二三四五六七八九十兩两]{1,3})\s*[週周講讲]")

_ZH_DIGITS = {
    "零": 0, "〇": 0,
    "一": 1, "二": 2, "兩": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}

_KIND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("slides", re.compile(r"(?<![A-Za-z])(?:slides?|pptx?|deck)(?![A-Za-z])|投影片|簡報", re.IGNORECASE)),
    ("notes", re.compile(r"(?<![A-Za-z])(?:notes?|handouts?)(?![A-Za-z])|筆記|講義", re.IGNORECASE)),
    ("tutorial", re.compile(r"(?<![A-Za-z])(?:tutorials?|tutes?|tut)(?![A-Za-z])|導修", re.IGNORECASE)),
    ("lab", re.compile(r"(?<![A-Za-z])(?:labs?|laboratory)(?![A-Za-z])|實驗", re.IGNORECASE)),
)

_FETCH_VERB_RE = re.compile(
    r"(?<![A-Za-z])(?:get|download|fetch|grab|save|pull)(?![A-Za-z])|下載|搵|攞|拎",
    re.IGNORECASE,
)
_DUE_OR_QUESTION_RE = re.compile(
    r"(?<![A-Za-z])(?:when\s+is|due|deadline|submit|upload|why|how\s+many|what\s+does|summarise|summarize)(?![A-Za-z])"
    r"|幾時|截止|點解",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_FILENAME_HEADER_RE = re.compile(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", re.IGNORECASE)


def parse_chinese_number(raw: str) -> int | None:
    """Convert an Arabic or Chinese numeral (0..52) such as '三', '十', '十三', '二十三' to int."""
    s = (raw or "").strip()
    if not s:
        return None
    if s.isdigit():
        n = int(s)
        return n if 0 <= n <= 52 else None
    if len(s) == 1 and s in _ZH_DIGITS:
        return _ZH_DIGITS[s]
    if s == "十":
        return 10
    if "十" in s:
        left, right = s.split("十", 1)
        if not left:
            tens = 1
        elif left in _ZH_DIGITS:
            tens = _ZH_DIGITS[left]
        else:
            return None
        if not right:
            ones = 0
        elif right in _ZH_DIGITS:
            ones = _ZH_DIGITS[right]
        else:
            return None
        val = tens * 10 + ones
        return val if 0 <= val <= 52 else None
    return None


def normalize_course_code(raw: str) -> str:
    return re.sub(r"[\s-]+", "", raw or "").upper()


def extract_course_code(text: str) -> str:
    """First plausible course code (e.g. 'BIO101', 'CS 1010') or ''."""
    for m in _COURSE_CODE_RE.finditer(text or ""):
        prefix = m.group(1).upper()
        if prefix in _NON_COURSE_PREFIXES:
            continue
        return f"{prefix}{m.group(2).upper()}"
    return ""


def extract_weeks(text: str) -> set[int]:
    """All week/lecture numbers explicitly named in text. Never guesses from position."""
    out: set[int] = set()
    s = text or ""
    for rx in (_WEEK_LONG_RE, _WEEK_SHORT_RE):
        for m in rx.finditer(s):
            n = int(m.group(1))
            if 0 <= n <= 52:
                out.add(n)
    for m in _WEEK_ZH_RE.finditer(s):
        n = parse_chinese_number(m.group(1))
        if n is not None:
            out.add(n)
    return out


def extract_kinds(text: str) -> set[str]:
    """Material kinds explicitly named in text: slides, notes, tutorial, lab."""
    out: set[str] = set()
    s = text or ""
    for kind, rx in _KIND_PATTERNS:
        if rx.search(s):
            out.add(kind)
    return out


@dataclass(frozen=True)
class CourseFileQuery:
    course: str
    week: int | None = None
    kind: FileKind = ""
    raw_query: str = ""


def parse_request(text: str) -> CourseFileQuery | None:
    """Parse a natural-language course file request, or None when it is not one.

    Requests that paste a URL are left to the existing link-download flow.
    """
    s = (text or "").strip()
    if not s or _URL_RE.search(s):
        return None
    if not _FETCH_VERB_RE.search(s):
        return None
    if _DUE_OR_QUESTION_RE.search(s):
        return None
    course = extract_course_code(s)
    if not course:
        return None
    weeks = extract_weeks(s)
    kinds = extract_kinds(s)
    if not weeks and not kinds:
        return None
    week = next(iter(weeks)) if len(weeks) == 1 else None
    kind: FileKind = ""
    for candidate in ("slides", "tutorial", "lab", "notes"):
        if candidate in kinds:
            kind = candidate  # type: ignore[assignment]
            break
    return CourseFileQuery(course=course, week=week, kind=kind, raw_query=s[:200])


@dataclass(frozen=True)
class CourseFileEntry:
    file_id: str
    name: str
    course_id: str = ""
    course_name: str = ""
    course_code: str = ""
    module: str = ""
    folder: str = ""
    url: str | None = None
    size: int | None = None
    locked: bool = False
    lock_reason: str = ""
    ext: str = ""
    api_url: str | None = None  # Canvas JSON metadata URL when item came only from modules

    def normalized_ext(self) -> str:
        return (self.ext or Path(self.name).suffix).lower()


@dataclass(frozen=True)
class MatchResult:
    status: Literal["one", "many", "none", "locked"]
    matches: list[CourseFileEntry] = field(default_factory=list)
    locked_matches: list[CourseFileEntry] = field(default_factory=list)
    available: list[CourseFileEntry] = field(default_factory=list)


def _entry_weeks(entry: CourseFileEntry) -> set[int]:
    name_weeks = extract_weeks(entry.name)
    if name_weeks:
        return name_weeks
    return extract_weeks(f"{entry.module} {entry.folder}")


def _entry_kinds(entry: CourseFileEntry) -> set[str]:
    name_kinds = extract_kinds(entry.name)
    ext = entry.normalized_ext()
    if ext in (".ppt", ".pptx"):
        name_kinds.add("slides")
    if name_kinds:
        return name_kinds
    return extract_kinds(f"{entry.module} {entry.folder}")


def match_course_files(entries: Iterable[CourseFileEntry], query: CourseFileQuery) -> MatchResult:
    """Match files deterministically by week number and material kind.

    - Never uses list order or module position as a week number.
    - 'Week 13' never matches week 3.
    - Never picks the nearest week or nearest kind.
    - Locked or hidden files are separated and never returned as downloadable matches.
    """
    all_entries = list(entries)
    if query.week is not None:
        week_hits = [e for e in all_entries if query.week in _entry_weeks(e)]
    else:
        week_hits = list(all_entries)

    if not week_hits:
        return MatchResult(status="none", available=all_entries)

    if query.kind:
        kind_hits = [e for e in week_hits if query.kind in _entry_kinds(e)]
        if not kind_hits:
            return MatchResult(status="none", available=week_hits)
        candidates = kind_hits
    else:
        candidates = week_hits

    locked = [e for e in candidates if e.locked]
    unlocked = [e for e in candidates if not e.locked]
    if not unlocked:
        return MatchResult(status="locked", locked_matches=locked, available=all_entries)
    if len(unlocked) == 1:
        return MatchResult(status="one", matches=unlocked, locked_matches=locked, available=all_entries)
    return MatchResult(status="many", matches=unlocked, locked_matches=locked, available=all_entries)


# ---------------------------------------------------------------------------
# Canvas GET-only course file reader (built on CanvasApiReader)
# ---------------------------------------------------------------------------

def _is_flagged_locked(obj: dict[str, Any] | None) -> tuple[bool, str]:
    if not isinstance(obj, dict):
        return False, ""
    if obj.get("locked_for_user"):
        return True, "locked"
    if obj.get("hidden_for_user"):
        return True, "hidden"
    if obj.get("hidden"):
        return True, "hidden"
    if obj.get("locked"):
        return True, "locked"
    if obj.get("published") is False:
        return True, "hidden"
    if str(obj.get("state") or "").lower() == "locked":
        return True, "locked"
    cd = obj.get("content_details")
    if isinstance(cd, dict):
        if cd.get("locked_for_user"):
            return True, "locked"
        if cd.get("hidden_for_user") or cd.get("hidden"):
            return True, "hidden"
    return False, ""


def _int_or_none(value: Any) -> int | None:
    try:
        if value is None or isinstance(value, bool):
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _course_matches(course: dict[str, Any], wanted_code: str) -> bool:
    wanted = normalize_course_code(wanted_code)
    if not wanted:
        return False
    code = normalize_course_code(str(course.get("code") or ""))
    if code and (code == wanted or wanted in code.split("/")):
        return True
    name_code = extract_course_code(str(course.get("name") or ""))
    if name_code and name_code == wanted:
        return True
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(wanted)}(?![A-Za-z0-9])",
                     normalize_course_code(str(course.get("name") or ""))) is not None


def _merge_entry(existing: CourseFileEntry | None, incoming: CourseFileEntry) -> CourseFileEntry:
    if existing is None:
        return incoming
    locked = existing.locked or incoming.locked
    lock_reason = existing.lock_reason or incoming.lock_reason
    return CourseFileEntry(
        file_id=incoming.file_id,
        name=existing.name or incoming.name,
        course_id=existing.course_id or incoming.course_id,
        course_name=existing.course_name or incoming.course_name,
        course_code=existing.course_code or incoming.course_code,
        module=existing.module or incoming.module,
        folder=existing.folder or incoming.folder,
        url=None if locked else (incoming.url or existing.url),
        size=incoming.size if incoming.size is not None else existing.size,
        locked=locked,
        lock_reason=lock_reason,
        ext=(existing.ext or incoming.ext or Path(existing.name or incoming.name).suffix).lower(),
        api_url=None if locked else (existing.api_url or incoming.api_url),
    )


def parse_canvas_entries(
    course: dict[str, Any],
    modules: list[dict[str, Any]] | None,
    files: list[dict[str, Any]] | None,
    folders: list[dict[str, Any]] | None = None,
) -> list[CourseFileEntry]:
    """Turn Canvas modules, folders and files JSON into deduplicated `CourseFileEntry` rows.

    Locked or hidden state is monotonic: if any module, folder, module item, or file record says
    locked/hidden, the entry stays locked and its download URL is cleared.
    """
    cid = str(course.get("id") or "")
    cname = str(course.get("name") or cid)
    ccode = str(course.get("code") or "")

    folder_info: dict[str, tuple[str, bool, str]] = {}
    for fd in folders or []:
        fid = fd.get("id")
        if fid is None:
            continue
        f_locked, f_reason = _is_flagged_locked(fd)
        fname = str(fd.get("full_name") or fd.get("name") or "").strip()
        folder_info[str(fid)] = (fname, f_locked, f_reason)

    merged: dict[str, CourseFileEntry] = {}

    for f in files or []:
        fid = f.get("id")
        if fid is None:
            continue
        key = str(fid)
        name = str(f.get("display_name") or f.get("filename") or f"file_{key}").strip()
        locked, reason = _is_flagged_locked(f)
        fd_id = str(f.get("folder_id")) if f.get("folder_id") is not None else ""
        folder_name, f_locked, f_reason = folder_info.get(fd_id, ("", False, ""))
        if f_locked:
            locked, reason = True, reason or f_reason
        entry = CourseFileEntry(
            file_id=key,
            name=name,
            course_id=cid,
            course_name=cname,
            course_code=ccode,
            folder=folder_name,
            url=None if locked else (str(f.get("url") or "").strip() or None),
            size=_int_or_none(f.get("size")),
            locked=locked,
            lock_reason=reason,
            ext=Path(name).suffix.lower(),
        )
        merged[key] = _merge_entry(merged.get(key), entry)

    for m in modules or []:
        m_name = str(m.get("name") or "").strip()
        m_locked, m_reason = _is_flagged_locked(m)
        for it in (m.get("items") or []):
            if not isinstance(it, dict):
                continue
            item_type = str(it.get("type") or "")
            if item_type and item_type != "File":
                continue
            content_id = it.get("content_id")
            if content_id is None and item_type != "File":
                continue
            key = str(content_id if content_id is not None else f"moditem_{it.get('id')}")
            title = str(it.get("title") or "").strip()
            it_locked, it_reason = _is_flagged_locked(it)
            locked = m_locked or it_locked
            reason = m_reason or it_reason
            api_url = str(it.get("url") or "").strip() or None
            entry = CourseFileEntry(
                file_id=key,
                name=title or f"file_{key}",
                course_id=cid,
                course_name=cname,
                course_code=ccode,
                module=m_name,
                url=None,  # module item `url` is a JSON metadata endpoint, never a direct file URL
                locked=locked,
                lock_reason=reason,
                ext=Path(title).suffix.lower(),
                api_url=None if locked else api_url,
            )
            # Prefer real display_name from /files if it already exists, while adding module name & lock state.
            prev = merged.get(key)
            if prev is not None:
                merged[key] = _merge_entry(prev, entry)
            else:
                merged[key] = entry

    return list(merged.values())


@dataclass
class CanvasCourseFilesResult:
    status: Literal["ok", "course_not_found", "denied", "error"]
    course: dict[str, Any] | None = None
    entries: list[CourseFileEntry] = field(default_factory=list)
    error: str = ""


class _CanvasCourseFileReader(CanvasApiReader):
    """Read-only Canvas helper reusing CanvasApiReader's GET, redirect, host and budget guards."""

    def get_course_files(self, course_code: str) -> CanvasCourseFilesResult:
        try:
            courses = self._courses()
        except SessionExpired:
            raise
        except RunLimit:
            return CanvasCourseFilesResult(status="error", error="time_or_budget_limit")
        if not courses:
            if any(str(f.get("status") or f.get("reason") or "") in ("401", "403") for f in _report_errors(self.report)):
                return CanvasCourseFilesResult(status="denied")
            return CanvasCourseFilesResult(status="course_not_found")
        matched = [c for c in courses if _course_matches(c, course_code)]
        if not matched:
            return CanvasCourseFilesResult(status="course_not_found")
        course = matched[0]
        cid = str(course["id"])
        modules: list[dict[str, Any]] | None = None
        folders: list[dict[str, Any]] | None = None
        files: list[dict[str, Any]] | None = None
        denied_count = 0
        try:
            try:
                modules = self._get_list(
                    "modules",
                    f"/courses/{cid}/modules",
                    [("include[]", "items"), ("include[]", "content_details")],
                    max_pages=MAX_PAGES_PER_ENDPOINT,
                )
            except _Denied:
                denied_count += 1
            try:
                folders = self._get_list(
                    "folders",
                    f"/courses/{cid}/folders",
                    [],
                    max_pages=MAX_PAGES_PER_ENDPOINT,
                )
            except _Denied:
                folders = None
            try:
                files = self._get_list(
                    "files",
                    f"/courses/{cid}/files",
                    [("sort", "updated_at"), ("order", "desc")],
                    max_pages=MAX_PAGES_PER_ENDPOINT,
                )
            except _Denied:
                denied_count += 1
        except SessionExpired:
            raise
        except RunLimit:
            pass
        if modules is None and files is None and denied_count >= 2:
            return CanvasCourseFilesResult(status="denied", course=course)
        entries = parse_canvas_entries(course, modules, files, folders)
        return CanvasCourseFilesResult(status="ok", course=course, entries=entries)

    def resolve_file_url(self, entry: CourseFileEntry) -> CourseFileEntry:
        """If an unlocked module item has no direct download URL yet, GET its Canvas file JSON."""
        if entry.locked or entry.url or not entry.file_id.isdigit():
            return entry
        url = f"{self.base}/api/v1/courses/{entry.course_id}/files/{entry.file_id}"
        resp = self._request("file_meta", url)
        if resp is None or resp.status in DENIED or resp.status != 200:
            return entry
        try:
            data = json.loads(strip_json_guard(resp.text))
        except ValueError:
            return entry
        if not isinstance(data, dict):
            return entry
        locked, reason = _is_flagged_locked(data)
        if locked:
            return CourseFileEntry(
                file_id=entry.file_id,
                name=str(data.get("display_name") or entry.name).strip(),
                course_id=entry.course_id,
                course_name=entry.course_name,
                course_code=entry.course_code,
                module=entry.module,
                folder=entry.folder,
                url=None,
                size=_int_or_none(data.get("size")),
                locked=True,
                lock_reason=reason,
                ext=Path(str(data.get("display_name") or entry.name)).suffix.lower(),
            )
        dl_url = str(data.get("url") or "").strip() or None
        name = str(data.get("display_name") or entry.name).strip()
        return CourseFileEntry(
            file_id=entry.file_id,
            name=name,
            course_id=entry.course_id,
            course_name=entry.course_name,
            course_code=entry.course_code,
            module=entry.module,
            folder=entry.folder,
            url=dl_url if dl_url and is_site_url_allowed(dl_url, self.allowed) else None,
            size=_int_or_none(data.get("size")) if data.get("size") is not None else entry.size,
            locked=False,
            lock_reason="",
            ext=Path(name).suffix.lower(),
        )


def _report_errors(report: SiteRunReport) -> list[dict[str, Any]]:
    raw = getattr(report, "endpoint_failures", None) or []
    return list(raw) if isinstance(raw, (list, tuple)) else []


def read_canvas_course_files(
    fetch: Fetch,
    *,
    base_url: str,
    course_code: str,
    now: datetime,
    allowed_hosts: Iterable[str] = (),
    signin_hosts: Iterable[str] = (),
    page_budget: int | None = 40,
    deadline: float | None = None,
    fallback_fetch: Fetch | None = None,
) -> tuple[CanvasCourseFilesResult, _CanvasCourseFileReader]:
    report = SiteRunReport(site_name=course_code)
    reader = _CanvasCourseFileReader(
        fetch,
        base_url=base_url,
        now=now,
        report=report,
        allowed_hosts=allowed_hosts,
        signin_hosts=signin_hosts,
        page_budget=page_budget,
        deadline=deadline,
        fallback_fetch=fallback_fetch,
    )
    return reader.get_course_files(course_code), reader


# ---------------------------------------------------------------------------
# Download & save (same guards as agent_loop/tools.py run_download)
# ---------------------------------------------------------------------------

def _safe_download_bytes(
    request_get: Callable[[str], Any],
    url: str,
    allowed_hosts: Iterable[str],
    *,
    signin_hosts: Iterable[str] = (),
    max_bytes: int = MAX_DOWNLOAD_BYTES,
) -> tuple[str, bytes]:
    """GET a file URL checking every redirect hop against `allowed_hosts` and the 20 MB cap."""
    allowed = tuple(allowed_hosts)
    current = url
    resp = None
    for _hop in range(MAX_REDIRECTS + 1):
        if not is_site_url_allowed(current, allowed):
            raise ToolExecutionError("That download link moved outside the site's allowed hosts, so I stopped.")
        resp = request_get(current)
        status = int(getattr(resp, "status", 0))
        headers = {str(k).lower(): str(v) for k, v in (getattr(resp, "headers", None) or {}).items()}
        if status in (301, 302, 303, 307, 308):
            loc = headers.get("location") or ""
            if not loc:
                raise ToolExecutionError("The site redirected without a destination.")
            nxt = urljoin(current, loc)
            if is_session_expired(nxt, signin_hosts=signin_hosts, site_hosts=allowed):
                raise SessionExpired("Session expired during file download", url=nxt)
            current = nxt
            continue
        break
    else:
        raise ToolExecutionError("The download redirected too many times.")
    assert resp is not None
    status = int(getattr(resp, "status", 0))
    headers = {str(k).lower(): str(v) for k, v in (getattr(resp, "headers", None) or {}).items()}
    if status != 200:
        raise ToolExecutionError(f"The site answered {status} for that file.")
    ctype = headers.get("content-type", "").lower()
    if "text/html" in ctype:
        raise ToolExecutionError("That link returned a web page, not a file (it may need sign-in).")
    try:
        declared = int(headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > max_bytes:
        raise ToolExecutionError("File exceeds the 20 MB download cap.")
    body_fn = getattr(resp, "body", None)
    data = bytes(body_fn() if callable(body_fn) else getattr(resp, "data", b""))
    if len(data) > max_bytes:
        raise ToolExecutionError("File exceeds the 20 MB download cap.")
    m = _FILENAME_HEADER_RE.search(headers.get("content-disposition") or "")
    name = unquote(m.group(1)).strip() if m else unquote(urlsplit(current).path.rsplit("/", 1)[-1]).strip()
    return name, data


def save_course_file(
    conn: sqlite3.Connection,
    *,
    notes_dir: Path | str,
    site_name: str,
    course: str,
    week: int | None,
    raw_name: str,
    data: bytes,
    now: datetime,
) -> tuple[Path, str]:
    """Validate extension, size and path; save bytes under `notes_dir` without opening or running."""
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise ToolExecutionError("File exceeds the 20 MB download cap.")
    safe_name = _safe_segment(raw_name, "download.pdf")
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_DOWNLOAD_EXTS:
        raise ToolExecutionError(f"File extension {ext or '(none)'} is not allowed.")
    parts = [_safe_segment(course, "course")]
    if week is not None:
        parts.append(_safe_segment(f"week{week}", "week"))
    parts.append(safe_name)
    root = Path(notes_dir)
    dest = _safe_path_under(root, "/".join(parts))
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest = dest.with_name(f"{dest.stem}_{hashlib.sha256(data).hexdigest()[:6]}{dest.suffix}")
    dest.write_bytes(data)
    try:
        notes_cortex.index_notes(conn, root)
    except Exception:  # noqa: BLE001 - indexing best-effort after save
        pass
    rel_label = str(dest.relative_to(root.resolve())).replace("\\", "/")
    repo.audit(
        conn,
        "agent",
        "file_downloaded",
        {"site": site_name, "course": course, "file": rel_label, "bytes": len(data)},
        now=now,
    )
    return dest, rel_label


# ---------------------------------------------------------------------------
# High-level orchestration & owner replies (desktop vs Discord)
# ---------------------------------------------------------------------------

@dataclass
class CourseFileOutcome:
    status: Literal[
        "downloaded", "many", "none", "locked", "refused",
        "course_not_found", "no_canvas", "signed_out", "error",
    ]
    message: str
    discord_message: str
    course: str
    file_name: str = ""
    saved_rel: str = ""
    matches: list[CourseFileEntry] = field(default_factory=list)
    fallback_to_agent_loop: bool = False


def _format_available(entries: list[CourseFileEntry], *, limit: int = 8) -> str:
    if not entries:
        return "No files were found for that course."
    shown = entries[:limit]
    lines = ["Files found for this course:"]
    for e in shown:
        label = e.name
        if e.module and e.module not in e.name:
            label = f"{e.name} ({e.module})"
        if e.locked:
            label += " [locked]"
        lines.append(f"- {label}")
    if len(entries) > limit:
        lines.append(f"- …and {len(entries) - limit} more.")
    return "\n".join(lines)


def resolve_and_download_canvas(
    conn: sqlite3.Connection,
    *,
    notes_dir: Path | str | None,
    site_name: str,
    base_url: str,
    allowed_hosts: Iterable[str],
    signin_hosts: Iterable[str],
    fetch: Fetch,
    file_get: Callable[[str], Any],
    query: CourseFileQuery,
    now: datetime,
    page_budget: int | None = 40,
    time_limit_s: float = 90.0,
    fallback_fetch: Fetch | None = None,
) -> CourseFileOutcome:
    """Find and download one matching file from a Canvas site.

    Purely injectable (`fetch` for JSON API GETs, `file_get` for the file GET) so tests run offline.
    """
    if not notes_dir:
        msg = "No notes folder is configured in Settings, so I have nowhere safe to save files."
        return CourseFileOutcome(status="refused", message=msg, discord_message=msg, course=query.course)
    deadline = time.monotonic() + max(1.0, float(time_limit_s))
    try:
        res, reader = read_canvas_course_files(
            fetch,
            base_url=base_url,
            course_code=query.course,
            now=now,
            allowed_hosts=allowed_hosts,
            signin_hosts=signin_hosts,
            page_budget=page_budget,
            deadline=deadline,
            fallback_fetch=fallback_fetch,
        )
    except SessionExpired:
        msg = f"Your session on {site_name} has expired. Sign in in Agent Chrome first, then ask again."
        return CourseFileOutcome(status="signed_out", message=msg, discord_message=msg, course=query.course)

    if res.status == "course_not_found":
        msg = f"I couldn't find {query.course} in your active courses on {site_name}."
        return CourseFileOutcome(
            status="course_not_found",
            message=msg,
            discord_message=msg,
            course=query.course,
            fallback_to_agent_loop=True,
        )
    if res.status == "denied":
        msg = f"{site_name} denied access to course modules and files (401/403)."
        return CourseFileOutcome(
            status="error",
            message=msg,
            discord_message=msg,
            course=query.course,
            fallback_to_agent_loop=True,
        )
    if res.status != "ok":
        msg = f"Couldn't read files for {query.course} from {site_name} ({res.error or 'error'})."
        return CourseFileOutcome(status="error", message=msg, discord_message=msg, course=query.course)

    match = match_course_files(res.entries, query)
    course_label = query.course
    if match.status == "locked":
        names = ", ".join(e.name for e in match.locked_matches[:5])
        msg = (
            f"The matching file(s) for {course_label} ({names}) are locked or hidden by the lecturer. "
            "I won't try to fetch them another way."
        )
        return CourseFileOutcome(status="locked", message=msg, discord_message=msg, course=course_label)

    if match.status == "none":
        what = _format_available(match.available)
        msg = f"No matching file found for {course_label}. {what}"
        discord_msg = f"No matching file found for {course_label}."
        return CourseFileOutcome(status="none", message=msg, discord_message=discord_msg, course=course_label)

    if match.status == "many":
        top = match.matches[:5]
        lines = [f"I found {len(match.matches)} matching files for {course_label}. Which one would you like?"]
        for i, e in enumerate(top, 1):
            extra = f" ({e.module})" if e.module and e.module not in e.name else ""
            lines.append(f"{i}. {e.name}{extra}")
        if len(match.matches) > 5:
            lines.append(f"…and {len(match.matches) - 5} more.")
        msg = "\n".join(lines)
        return CourseFileOutcome(
            status="many",
            message=msg,
            discord_message=msg,
            course=course_label,
            matches=top,
        )

    chosen = match.matches[0]
    if chosen.locked:
        msg = f"{chosen.name} for {course_label} is locked or hidden by the lecturer. I won't fetch it another way."
        return CourseFileOutcome(status="locked", message=msg, discord_message=msg, course=course_label)

    ext = chosen.normalized_ext()
    if ext and ext not in ALLOWED_DOWNLOAD_EXTS:
        msg = f"Refused to download {chosen.name}: file type {ext} is not allowed."
        return CourseFileOutcome(status="refused", message=msg, discord_message=msg, course=course_label)
    if chosen.size is not None and chosen.size > MAX_DOWNLOAD_BYTES:
        msg = f"Refused to download {chosen.name}: file exceeds the 20 MB download cap."
        return CourseFileOutcome(status="refused", message=msg, discord_message=msg, course=course_label)

    if not chosen.url:
        chosen = reader.resolve_file_url(chosen)
        if chosen.locked:
            msg = f"{chosen.name} for {course_label} is locked or hidden by the lecturer. I won't fetch it another way."
            return CourseFileOutcome(status="locked", message=msg, discord_message=msg, course=course_label)
    if not chosen.url:
        msg = f"Found {chosen.name} for {course_label}, but no download link is available for it."
        return CourseFileOutcome(status="refused", message=msg, discord_message=msg, course=course_label)

    if not is_site_url_allowed(chosen.url, allowed_hosts):
        msg = f"Refused to download {chosen.name}: its link is outside {site_name}'s allowed hosts."
        return CourseFileOutcome(status="refused", message=msg, discord_message=msg, course=course_label)

    try:
        header_name, data = _safe_download_bytes(
            file_get,
            chosen.url,
            allowed_hosts,
            signin_hosts=signin_hosts,
            max_bytes=MAX_DOWNLOAD_BYTES,
        )
        raw_name = chosen.name or header_name or "download.pdf"
        if not Path(raw_name).suffix and header_name:
            raw_name = header_name
        _dest, rel_label = save_course_file(
            conn,
            notes_dir=notes_dir,
            site_name=site_name,
            course=course_label,
            week=query.week,
            raw_name=raw_name,
            data=data,
            now=now,
        )
    except SessionExpired:
        msg = f"Your session on {site_name} has expired. Sign in in Agent Chrome first, then ask again."
        return CourseFileOutcome(status="signed_out", message=msg, discord_message=msg, course=course_label)
    except ToolExecutionError as exc:
        msg = str(exc)
        return CourseFileOutcome(status="refused", message=msg, discord_message=msg, course=course_label)

    saved_name = Path(rel_label).name
    desktop_msg = f"Saved {saved_name} for {course_label} to {rel_label} (inside your notes folder)."
    # On Discord, give only the file name and say it is on the PC.
    discord_msg = f"Saved {saved_name} on your PC."
    return CourseFileOutcome(
        status="downloaded",
        message=desktop_msg,
        discord_message=discord_msg,
        course=course_label,
        file_name=saved_name,
        saved_rel=rel_label,
        matches=[chosen],
    )


def format_not_found_other_site(course: str) -> CourseFileOutcome:
    msg = f"I couldn't find that file for {course} on your other school sites either."
    return CourseFileOutcome(status="none", message=msg, discord_message=msg, course=course)
