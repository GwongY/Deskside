"""SQLite storage for followed lecture courses and recording metadata (Part 2).

Privacy rules:
- Never store a recording password anywhere.
- Never store a link's secret query parameters or fragment: `recording_key` is a SHA-256 hash of
  the host, path, and safe resource-id query params only; `host` stores the public hostname only.
- File names stored here are basenames inside `data/lectures/`, never absolute paths.
- Audit rows hold course code, recording id, host, status, and counts — never transcript text or secrets.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from secretary.bot import messages
from secretary.lectures.transcript import lectures_dir
from secretary.store import repo

DISCORD_MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024  # 8 MB limit for Discord transcript attachments

# Only keep query parameters known to identify a recording resource; everything else is stripped.
_SAFE_ID_PARAMS = frozenset({"id", "sourcedoc", "v", "recording_id", "lecture_id", "media_id", "clip", "item"})
_COURSE_NORM_RE = re.compile(r"[^A-Z0-9]+")
_TITLE_NORM_RE = re.compile(r"[^a-z0-9\u3400-\u9fff]+")

RECORDING_STATUSES = ("discovered", "awaiting_host", "pending", "partial", "done", "no_transcript", "failed")


@dataclass(frozen=True)
class FollowedCourse:
    id: int
    course: str
    page_url: str | None
    site_name: str | None
    recipe: dict[str, Any] | None
    enabled: bool
    last_checked_at: str | None
    created_at: str


@dataclass(frozen=True)
class RecordingRow:
    id: int
    recording_key: str
    course: str
    title: str
    recorded_at: str | None
    host: str | None
    source_kind: str
    status: str
    file_name: str | None
    tips_file: str | None
    tip_count: int
    error: str | None
    created_at: str
    updated_at: str
    coverage_note: str | None = None
    notified_at: str | None = None


@dataclass(frozen=True)
class TranscriptDelivery:
    found: bool
    course: str
    message: str
    file_name: str | None = None
    file_path: Path | None = None
    size_bytes: int = 0
    attach_discord: bool = False
    recording_id: int | None = None


def normalize_course(course: str) -> str:
    """Canonical uppercase course code without spaces/hyphens (e.g. 'bio 101' -> 'BIO101')."""
    cleaned = _COURSE_NORM_RE.sub("", (course or "").upper()).strip()
    if not cleaned or len(cleaned) > 24:
        raise ValueError("Give a valid course code (letters and numbers, e.g. BIO101).")
    return cleaned


def _norm_title(title: str) -> str:
    return _TITLE_NORM_RE.sub(" ", (title or "").casefold()).strip()


def sanitize_url_without_secrets(url: str | None) -> str | None:
    """Keep scheme/host/path and safe resource-id query params only; strip fragments and all other params."""
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower().rstrip(".")
    if scheme != "https" or not host:
        return None
    safe_qs = sorted(
        (k.lower(), v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() in _SAFE_ID_PARAMS
    )
    query = urlencode(safe_qs)
    path = parts.path or "/"
    return urlunsplit((scheme, host, path, query, ""))


def recording_key_from_url(url: str) -> str:
    """Deterministic dedupe key from a recording URL without storing any query secret or fragment."""
    sanitized = sanitize_url_without_secrets(url)
    if not sanitized:
        digest = hashlib.sha256((url or "").strip().encode("utf-8")).hexdigest()[:24]
        return f"rec:{digest}"
    digest = hashlib.sha256(sanitized.encode("utf-8")).hexdigest()[:24]
    return f"rec:{digest}"


def recording_key_from_meta(course: str, recorded_at: str | None, title: str) -> str:
    """Deterministic dedupe key when no URL is available (e.g. dropped file or text-only notice)."""
    norm_c = normalize_course(course)
    norm_d = (recorded_at or "").strip()[:10]
    norm_t = _norm_title(title)
    payload = f"{norm_c}|{norm_d}|{norm_t}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
    return f"meta:{digest}"


def _course_from_row(row: sqlite3.Row) -> FollowedCourse:
    recipe = None
    raw_recipe = row["recipe_json"]
    if raw_recipe:
        try:
            parsed = json.loads(raw_recipe)
            if isinstance(parsed, dict):
                recipe = parsed
        except ValueError:
            recipe = None
    return FollowedCourse(
        id=int(row["id"]),
        course=row["course"],
        page_url=row["page_url"],
        site_name=row["site_name"],
        recipe=recipe,
        enabled=bool(row["enabled"]),
        last_checked_at=row["last_checked_at"],
        created_at=row["created_at"],
    )


def _recording_from_row(row: sqlite3.Row) -> RecordingRow:
    keys = row.keys()
    return RecordingRow(
        id=int(row["id"]),
        recording_key=row["recording_key"],
        course=row["course"],
        title=row["title"],
        recorded_at=row["recorded_at"],
        host=row["host"],
        source_kind=row["source_kind"],
        status=row["status"],
        file_name=row["file_name"],
        tips_file=row["tips_file"],
        tip_count=int(row["tip_count"] or 0),
        error=row["error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        coverage_note=row["coverage_note"] if "coverage_note" in keys else None,
        notified_at=row["notified_at"] if "notified_at" in keys else None,
    )


# ---------- followed courses ----------

def follow_course(
    conn: sqlite3.Connection,
    course: str,
    *,
    page_url: str | None = None,
    site_name: str | None = None,
    recipe: dict[str, Any] | None = None,
    now: datetime,
) -> FollowedCourse:
    """Start (or re-enable) following lecture recordings for `course`."""
    code = normalize_course(course)
    safe_page = sanitize_url_without_secrets(page_url) if page_url else None
    recipe_json = json.dumps(recipe, ensure_ascii=False) if recipe is not None else None
    ts = repo.utc_iso(now)

    existing = conn.execute("SELECT * FROM lecture_course WHERE course = ? COLLATE NOCASE", (code,)).fetchone()
    if existing:
        conn.execute(
            """UPDATE lecture_course
               SET enabled = 1,
                   page_url = COALESCE(?, page_url),
                   site_name = COALESCE(?, site_name),
                   recipe_json = COALESCE(?, recipe_json)
               WHERE id = ?""",
            (safe_page, site_name, recipe_json, existing["id"]),
        )
    else:
        conn.execute(
            """INSERT INTO lecture_course(course, page_url, site_name, recipe_json, enabled, created_at)
               VALUES (?, ?, ?, ?, 1, ?)""",
            (code, safe_page, site_name, recipe_json, ts),
        )
    conn.commit()
    repo.audit(conn, "owner", "lecture_course_follow", {"course": code}, now=now)
    row = conn.execute("SELECT * FROM lecture_course WHERE course = ? COLLATE NOCASE", (code,)).fetchone()
    return _course_from_row(row)


def unfollow_course(conn: sqlite3.Connection, course: str, *, now: datetime) -> bool:
    """Stop following lecture recordings for `course`. Returns True if a followed course was disabled."""
    code = normalize_course(course)
    cur = conn.execute(
        "UPDATE lecture_course SET enabled = 0 WHERE course = ? COLLATE NOCASE AND enabled = 1",
        (code,),
    )
    conn.commit()
    if cur.rowcount:
        repo.audit(conn, "owner", "lecture_course_unfollow", {"course": code}, now=now)
        return True
    return False


def list_followed_courses(conn: sqlite3.Connection, *, only_enabled: bool = True) -> list[FollowedCourse]:
    sql = "SELECT * FROM lecture_course" + (" WHERE enabled = 1" if only_enabled else "") + " ORDER BY course"
    return [_course_from_row(r) for r in conn.execute(sql).fetchall()]


def is_following_course(conn: sqlite3.Connection, course: str) -> bool:
    code = normalize_course(course)
    row = conn.execute(
        "SELECT 1 FROM lecture_course WHERE course = ? COLLATE NOCASE AND enabled = 1",
        (code,),
    ).fetchone()
    return row is not None


def set_course_checked(conn: sqlite3.Connection, course: str, *, now: datetime) -> None:
    code = normalize_course(course)
    conn.execute(
        "UPDATE lecture_course SET last_checked_at = ? WHERE course = ? COLLATE NOCASE",
        (repo.utc_iso(now), code),
    )
    conn.commit()


def set_course_page(
    conn: sqlite3.Connection,
    course: str,
    *,
    page_url: str | None = None,
    site_name: str | None = None,
    recipe: dict[str, Any] | None = None,
    now: datetime,
) -> FollowedCourse:
    return follow_course(conn, course, page_url=page_url, site_name=site_name, recipe=recipe, now=now)


# ---------- recordings ----------

def find_existing_recording(
    conn: sqlite3.Connection,
    *,
    recording_key: str,
    course: str,
    recorded_at: str | None,
    title: str,
) -> RecordingRow | None:
    """Match by `recording_key` OR by `(course, recorded_at date, normalized title)` so duplicates are avoided."""
    row = conn.execute(
        "SELECT * FROM lecture_recording WHERE recording_key = ?",
        (recording_key,),
    ).fetchone()
    if row is not None:
        return _recording_from_row(row)

    code = normalize_course(course)
    date_prefix = (recorded_at or "").strip()[:10]
    norm_t = _norm_title(title)
    if not date_prefix or not norm_t:
        return None
    candidates = conn.execute(
        "SELECT * FROM lecture_recording WHERE course = ? COLLATE NOCASE AND substr(COALESCE(recorded_at, ''), 1, 10) = ?",
        (code, date_prefix),
    ).fetchall()
    for cand in candidates:
        if _norm_title(cand["title"]) == norm_t:
            return _recording_from_row(cand)
    return None


def record_discovery(
    conn: sqlite3.Connection,
    *,
    recording_key: str,
    course: str,
    title: str,
    recorded_at: str | None,
    host: str | None,
    source_kind: str,
    status: str = "pending",
    now: datetime,
) -> tuple[RecordingRow, bool]:
    """Insert a discovered recording if new. Returns `(row, created)` — False if already recorded."""
    code = normalize_course(course)
    clean_title = " ".join((title or "Untitled lecture").split())[:200]
    existing = find_existing_recording(
        conn,
        recording_key=recording_key,
        course=code,
        recorded_at=recorded_at,
        title=clean_title,
    )
    if existing is not None:
        return existing, False

    if status not in RECORDING_STATUSES:
        status = "pending"
    ts = repo.utc_iso(now)
    safe_host = (host or "").strip().lower()[:120] or None
    cur = conn.execute(
        """INSERT INTO lecture_recording(
               recording_key, course, title, recorded_at, host, source_kind, status,
               file_name, tips_file, tip_count, error, created_at, updated_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, 0, NULL, ?, ?)""",
        (recording_key, code, clean_title, (recorded_at or "")[:32] or None, safe_host, source_kind, status, ts, ts),
    )
    conn.commit()
    repo.audit(
        conn,
        "agent",
        "lecture_discovered",
        {"recording_id": int(cur.lastrowid), "course": code, "host": safe_host, "source": source_kind, "status": status},
        now=now,
    )
    row = conn.execute("SELECT * FROM lecture_recording WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _recording_from_row(row), True


def update_recording_result(
    conn: sqlite3.Connection,
    recording_id: int,
    *,
    status: str,
    file_name: str | None = None,
    tips_file: str | None = None,
    tip_count: int | None = None,
    coverage_note: str | None = None,
    error: str | None = None,
    now: datetime,
) -> RecordingRow | None:
    if status not in RECORDING_STATUSES:
        raise ValueError(f"Unknown recording status: {status}")
    # Store basenames only, never absolute paths
    safe_file = Path(file_name).name if file_name else None
    safe_tips = Path(tips_file).name if tips_file else None
    ts = repo.utc_iso(now)
    conn.execute(
        """UPDATE lecture_recording
           SET status = ?,
               file_name = COALESCE(?, file_name),
               tips_file = COALESCE(?, tips_file),
               tip_count = COALESCE(?, tip_count),
               coverage_note = COALESCE(?, coverage_note),
               error = ?,
               updated_at = ?
           WHERE id = ?""",
        (
            status,
            safe_file,
            safe_tips,
            tip_count,
            (coverage_note or "")[:300] or None,
            (error or "")[:200] or None,
            ts,
            recording_id,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM lecture_recording WHERE id = ?", (recording_id,)).fetchone()
    return _recording_from_row(row) if row else None


def unnotified_recordings(conn: sqlite3.Connection, *, limit: int = 20) -> list[RecordingRow]:
    """Completed/partial recordings with a saved transcript that have not yet been sent to Discord."""
    rows = conn.execute(
        """SELECT * FROM lecture_recording
           WHERE status IN ('done', 'partial')
             AND file_name IS NOT NULL AND file_name != ''
             AND notified_at IS NULL
           ORDER BY updated_at ASC, id ASC
           LIMIT ?""",
        (max(1, min(int(limit), 100)),),
    ).fetchall()
    return [_recording_from_row(r) for r in rows]


def mark_recording_notified(conn: sqlite3.Connection, recording_id: int, *, now: datetime) -> bool:
    """Atomically mark a recording notified once Discord accepts the message. Returns True if newly marked."""
    ts = repo.utc_iso(now)
    cur = conn.execute(
        "UPDATE lecture_recording SET notified_at = ? WHERE id = ? AND notified_at IS NULL",
        (ts, recording_id),
    )
    conn.commit()
    return bool(cur.rowcount)


def get_recording(conn: sqlite3.Connection, recording_id: int) -> RecordingRow | None:
    row = conn.execute("SELECT * FROM lecture_recording WHERE id = ?", (recording_id,)).fetchone()
    return _recording_from_row(row) if row else None


def list_recordings(
    conn: sqlite3.Connection,
    *,
    course: str | None = None,
    status: str | None = None,
    limit: int = 50,
) -> list[RecordingRow]:
    clauses: list[str] = []
    params: list[Any] = []
    if course:
        clauses.append("course = ? COLLATE NOCASE")
        params.append(normalize_course(course))
    if status:
        clauses.append("status = ?")
        params.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(int(limit), 200)))
    rows = conn.execute(
        f"SELECT * FROM lecture_recording{where} ORDER BY COALESCE(recorded_at, created_at) DESC, id DESC LIMIT ?",
        params,
    ).fetchall()
    return [_recording_from_row(r) for r in rows]


def _week_bounds(week_hint: str | None, *, now: datetime) -> tuple[str | None, str | None]:
    """Return inclusive `(start_date, end_date)` as YYYY-MM-DD for 'last_week', 'this_week', or ISO date."""
    if not week_hint:
        return None, None
    hint = week_hint.strip().lower()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", hint):
        return hint, hint
    today = now.date()
    monday_this_week = today - timedelta(days=today.weekday())
    if hint == "this_week":
        return monday_this_week.isoformat(), (monday_this_week + timedelta(days=6)).isoformat()
    if hint == "last_week":
        last_mon = monday_this_week - timedelta(days=7)
        last_sun = last_mon + timedelta(days=6)
        return last_mon.isoformat(), last_sun.isoformat()
    return None, None


def find_transcript_for_course(
    conn: sqlite3.Connection,
    course: str,
    *,
    week_hint: str | None = None,
    now: datetime,
) -> RecordingRow | None:
    """Return the latest recording with a saved transcript matching `course` and optional week/date hint."""
    code = normalize_course(course)
    start_d, end_d = _week_bounds(week_hint, now=now)
    rows = conn.execute(
        """SELECT * FROM lecture_recording
           WHERE course = ? COLLATE NOCASE AND file_name IS NOT NULL AND file_name != ''
           ORDER BY COALESCE(recorded_at, created_at) DESC, id DESC""",
        (code,),
    ).fetchall()
    for row in rows:
        rec = _recording_from_row(row)
        if start_d and end_d:
            rec_date = (rec.recorded_at or rec.created_at or "")[:10]
            if not (start_d <= rec_date <= end_d):
                continue
        return rec
    return None


def deliver_transcript(
    conn: sqlite3.Connection,
    settings: Any,
    course: str,
    *,
    week_hint: str | None = None,
    via: str = "chat",
    now: datetime,
    discord_max_bytes: int = DISCORD_MAX_ATTACHMENT_BYTES,
) -> TranscriptDelivery:
    """Locate a course's saved transcript and decide whether to attach it on Discord or point to the app."""
    code = normalize_course(course)
    rec = find_transcript_for_course(conn, code, week_hint=week_hint, now=now)
    if rec is None or not rec.file_name:
        when = ""
        if week_hint == "last_week":
            when = " from last week"
        elif week_hint == "this_week":
            when = " from this week"
        elif week_hint:
            when = f" on {week_hint}"
        return TranscriptDelivery(
            found=False,
            course=code,
            message=f"I don't have a saved transcript for {code}{when} yet.",
        )

    root = lectures_dir(settings).resolve()
    path = (root / Path(rec.file_name).name).resolve()
    if path.parent != root or not path.is_file():
        return TranscriptDelivery(
            found=False,
            course=code,
            message=f"The saved transcript file for {code} ({rec.title}) could not be found on this PC.",
            recording_id=rec.id,
        )

    size = path.stat().st_size
    if via == "discord":
        detail = messages.detail_level(conn, settings)
        if detail != "full":
            return TranscriptDelivery(
                found=True,
                course=code,
                file_name=path.name,
                file_path=path,
                size_bytes=size,
                attach_discord=False,
                recording_id=rec.id,
                message=(
                    f"A transcript for {code} is ready on this PC. "
                    "Discord is on minimal detail, so open the desktop app to read or download it."
                ),
            )
        if size > discord_max_bytes:
            mb = size / (1024 * 1024)
            return TranscriptDelivery(
                found=True,
                course=code,
                file_name=path.name,
                file_path=path,
                size_bytes=size,
                attach_discord=False,
                recording_id=rec.id,
                message=(
                    f"The transcript for {code} ({rec.title}) is {mb:.1f} MB, which is over Discord's file limit. "
                    f"Open the desktop app to get {path.name}."
                ),
            )
        return TranscriptDelivery(
            found=True,
            course=code,
            file_name=path.name,
            file_path=path,
            size_bytes=size,
            attach_discord=True,
            recording_id=rec.id,
            message=f"Here is the transcript for {code}: {rec.title} ({rec.recorded_at or 'undated'}).",
        )

    tips_note = f" ({rec.tip_count} exam tips)" if rec.tip_count else ""
    return TranscriptDelivery(
        found=True,
        course=code,
        file_name=path.name,
        file_path=path,
        size_bytes=size,
        attach_discord=False,
        recording_id=rec.id,
        message=f"Transcript ready for {code}: {rec.title} ({rec.recorded_at or 'undated'}){tips_note} — {path.name}.",
    )


def describe_followed_courses(conn: sqlite3.Connection) -> str:
    """Plain-language summary of courses whose lecture recordings are followed."""
    courses = list_followed_courses(conn, only_enabled=True)
    if not courses:
        return (
            "I'm not following any lecture recordings yet. "
            "Say \"get transcripts for BIO101\" to start."
        )
    lines = ["Lecture recordings I follow:"]
    for c in courses:
        extra = "daily page check set" if c.page_url else "mail & announcements (no page set yet — use Teach to add one)"
        lines.append(f"- {c.course} ({extra})")
    return "\n".join(lines)
