"""Read a lecture recording's transcript or captions from its web page (Part 4).

Safety rules enforced in code:
- Opens the recording in a new Agent Chrome tab, muted.
- Never downloads video files and never bypasses a download block.
- Pressing Play, Captions, Transcript, or scrolling is allowed; Edit, Delete, Share, Comment,
  and Download video are never pressed.
- Recording password is filled ONLY when ALL conditions in `password_gate.py` pass, at most ONCE.
  The model, logs, audit, database, and Discord never see the password.
- Sign-in / SSO pages return `needs_signin` so the existing sign-in card flow takes over.
- If the page has no transcript/captions, returns `no_transcript` with guidance to put the file
  in the notes folder if the lecturer allows downloading.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from secretary.agent_loop.runner import OWNER_STOP
from secretary.chat.portal_answers import PendingSignIn, signin_card
from secretary.lectures.hosts import (
    check_recording_link,
    is_known_recording_host,
    load_approved_hosts,
    student_site_hosts,
    url_host_and_path,
)
from secretary.lectures.password_gate import (
    RecordingPassword,
    check_recording_password_allowed,
    inspect_password_form,
    is_password_refused,
    is_signin_or_login_page,
    redact_secret,
)
from secretary.lectures.players import (
    NO_TRANSCRIPT_MESSAGE,
    PlayerKind,
    check_coverage,
    is_allowed_player_control,
    parse_player_page,
)
from secretary.lectures.store import (
    record_discovery,
    recording_key_from_url,
    update_recording_result,
)
from secretary.lectures.tips import (
    ExtractedTipsResult,
    extract_tips_resumable,
    state_path_for,
)
from secretary.lectures.transcript import (
    LectureSegment,
    lectures_dir,
    merge_repeated_segments,
    parse_vtt,
    save_transcript,
)
from secretary.store import repo

log = logging.getLogger("secretary.lectures.reader")

MAX_VTT_BYTES = 5 * 1024 * 1024  # 5 MB cap for caption tracks the page itself loads
MAX_SCROLL_STEPS = 40

# Video / streaming download URL patterns that MUST never be fetched/downloaded by the reader.
_VIDEO_EXT_RE = re.compile(
    r"\.(?:mp4|m4v|mov|mkv|avi|wmv|flv|webm|ogv|ts|m3u8|mpd)(?:[?#]|$)",
    re.IGNORECASE,
)
_DOWNLOAD_QUERY_RE = re.compile(r"[?&](?:download|dl|attachment)=(?:1|true|yes)\b", re.IGNORECASE)

# Injected before page scripts run in Agent Chrome so the new tab starts and stays muted.
MUTE_INIT_SCRIPT = """() => {
  const muteAll = () => {
    for (const el of document.querySelectorAll('video, audio')) {
      el.muted = true;
      el.defaultMuted = true;
      el.volume = 0;
    }
  };
  muteAll();
  const obs = new MutationObserver(muteAll);
  obs.observe(document.documentElement || document, { childList: true, subtree: true });
}"""

ReadStatus = Literal[
    "ok",
    "partial",
    "no_transcript",
    "needs_signin",
    "password_required",
    "password_refused",
    "refused",
    "stopped",
    "failed",
]


@dataclass(frozen=True)
class PageReadResult:
    """Result of reading a recording page. Never carries a password or secret URL query."""

    status: ReadStatus
    player: PlayerKind = "generic"
    segments: tuple[LectureSegment, ...] = ()
    duration_s: float | None = None
    last_timestamp_s: float | None = None
    missing_range: tuple[float, float] | None = None
    missing_note: str | None = None
    message: str = ""
    host: str = ""
    password_used: bool = False
    password_refused_reason: str | None = None
    pressed_controls: tuple[str, ...] = ()
    blocked_controls: tuple[str, ...] = ()
    signin_url: str | None = None
    extra_warnings: tuple[str, ...] = field(default_factory=tuple)


def is_video_download_url(url: str) -> bool:
    """True for direct video/stream download URLs so the reader never downloads a video."""
    raw = (url or "").strip()
    if not raw:
        return False
    return bool(_VIDEO_EXT_RE.search(raw) or _DOWNLOAD_QUERY_RE.search(raw))


def _default_stop_check() -> bool:
    token = OWNER_STOP.get()
    return bool(token is not None and token.is_cancelled())


def _safe_url(page: Any, fallback: str) -> str:
    val = getattr(page, "url", fallback)
    if callable(val):
        try:
            return str(val() or fallback)
        except Exception:  # noqa: BLE001
            return fallback
    return str(val or fallback)


def _read_html(page: Any) -> str:
    content = getattr(page, "content", None)
    if callable(content):
        return str(content() or "")
    return str(content or "")


def _mute_page(page: Any) -> None:
    add_init = getattr(page, "add_init_script", None)
    if callable(add_init):
        try:
            add_init(MUTE_INIT_SCRIPT)
        except Exception:  # noqa: BLE001
            pass
    evaluate = getattr(page, "evaluate", None)
    if callable(evaluate):
        try:
            evaluate(
                "() => { for (const el of document.querySelectorAll('video, audio')) "
                "{ el.muted = true; el.defaultMuted = true; el.volume = 0; } }"
            )
        except Exception:  # noqa: BLE001
            pass


def _allow_one_password_post(page: Any) -> None:
    """Enable a single same-host POST on a guarded tab created by `open_muted_recording_tab`."""
    flag = getattr(page, "_lecture_allow_pw_post", None)
    if isinstance(flag, list) and flag:
        flag[0] = True


def _close_password_post(page: Any) -> None:
    flag = getattr(page, "_lecture_allow_pw_post", None)
    if isinstance(flag, list) and flag:
        flag[0] = False


def open_muted_recording_tab(context: Any, url: str) -> Any:
    """Open `url` in a new Agent Chrome tab, muted, with video-download route guard installed."""
    from secretary.collectors.cdp import quiet_tab  # noqa: PLC0415

    page = quiet_tab(context)
    _mute_page(page)
    allowed_host, _ = url_host_and_path(url)
    allow_pw_post = [False]
    try:
        setattr(page, "_lecture_allow_pw_post", allow_pw_post)
    except Exception:  # noqa: BLE001
        pass
    route = getattr(page, "route", None)
    if callable(route):
        def _guard(r: Any, req: Any) -> None:
            method = (getattr(req, "method", "GET") or "GET").upper()
            req_url = str(getattr(req, "url", "") or "")
            if is_video_download_url(req_url):
                r.abort()
                return
            if method not in ("GET", "HEAD"):
                req_host, _ = url_host_and_path(req_url)
                if method == "POST" and allow_pw_post[0] and req_host == allowed_host and is_known_recording_host(req_url):
                    allow_pw_post[0] = False
                    r.continue_()
                    return
                r.abort()
                return
            r.continue_()

        route("**/*", _guard)
    return page


def _resolve_relative_url(base_url: str, ref: str) -> str:
    raw = (ref or "").strip()
    if not raw:
        return ""
    if raw.startswith("https://"):
        return raw
    if raw.startswith("http://"):
        return ""
    host, path = url_host_and_path(base_url)
    if not host:
        return ""
    if raw.startswith("//"):
        return f"https:{raw}"
    if raw.startswith("/"):
        return f"https://{host}{raw}"
    base_dir = path.rsplit("/", 1)[0] if "/" in path else ""
    return f"https://{host}{base_dir}/{raw}"


def _click_allowed_button(page: Any, label: str, selector: str) -> bool:
    """Click a player control ONLY if `is_allowed_player_control(label)` is True."""
    if not is_allowed_player_control(label):
        return False
    click_control = getattr(page, "click_control", None)
    if callable(click_control):
        return bool(click_control(label))
    locator = getattr(page, "locator", None)
    if callable(locator) and selector:
        try:
            locator(selector).first.click(timeout=3000)
            return True
        except Exception:  # noqa: BLE001
            return False
    return False


def _scroll_transcript(page: Any, selector: str | None) -> bool:
    """Scroll the transcript panel to load more rows. Returns True if scrolling occurred."""
    scroll_fn = getattr(page, "scroll_transcript", None)
    if callable(scroll_fn):
        return bool(scroll_fn(selector))
    evaluate = getattr(page, "evaluate", None)
    if callable(evaluate):
        try:
            if selector:
                return bool(
                    evaluate(
                        "(sel) => { const el = document.querySelector(sel); "
                        "if (!el) return false; const prev = el.scrollTop; "
                        "el.scrollTop = el.scrollHeight; return el.scrollTop > prev; }",
                        selector,
                    )
                )
            return bool(
                evaluate(
                    "() => { const prev = window.scrollY; "
                    "window.scrollTo(0, document.body.scrollHeight); return window.scrollY > prev; }"
                )
            )
        except Exception:  # noqa: BLE001
            return False
    return False


def _submit_recording_password_once(
    page: Any,
    selector: str,
    grant: RecordingPassword,
) -> tuple[bool, str]:
    """Fill the single recording password field once and submit. Never logs or leaks the password."""
    secret = grant.secret_value()
    grant.used = True
    _allow_one_password_post(page)
    try:
        fill_fn = getattr(page, "fill_password", None)
        if callable(fill_fn):
            fill_fn(selector, secret)
            submit_fn = getattr(page, "submit_password", None)
            if callable(submit_fn):
                submit_fn()
            return True, ""

        locator = getattr(page, "locator", None)
        if callable(locator):
            field_loc = locator(selector).first
            field_loc.fill(secret, timeout=5000)
            submit_btn = locator("button[type='submit'], input[type='submit']").first
            try:
                submit_btn.click(timeout=5000)
            except Exception:  # noqa: BLE001
                field_loc.press("Enter")
            return True, ""
        return False, "page_cannot_fill_password"
    except Exception as exc:  # noqa: BLE001
        safe_err = redact_secret(f"{type(exc).__name__}", secret)
        return False, safe_err
    finally:
        _close_password_post(page)
        grant.clear()


def _segments_signature(segments: tuple[LectureSegment, ...]) -> tuple[int, float | None, str]:
    if not segments:
        return (0, None, "")
    last = segments[-1]
    return (len(segments), last.start, last.text[:80])


def read_recording_page(
    page: Any,
    url: str,
    *,
    password_grant: RecordingPassword | None = None,
    site_hosts: tuple[str, ...] = (),
    approved_hosts: tuple[str, ...] = (),
    stop_check: Callable[[], bool] | None = None,
    fetch_vtt: Callable[[str], str | None] | None = None,
    max_scrolls: int = MAX_SCROLL_STEPS,
    navigate: bool = True,
) -> PageReadResult:
    """Read transcript/captions from a recording page under all Part 4 safety rules."""
    stop_fn = stop_check if stop_check is not None else _default_stop_check
    secret_for_scrub = password_grant.secret_value() if password_grant is not None else None

    if stop_fn():
        return PageReadResult(status="stopped", message="Stopped before opening the recording.")

    decision = check_recording_link(url, site_hosts=site_hosts, approved_hosts=approved_hosts)
    if decision.verdict != "allowed":
        return PageReadResult(
            status="refused",
            host=decision.host,
            message=f"Refused recording link on {decision.host or 'invalid address'} ({decision.reason.replace('_', ' ')}).",
        )

    _mute_page(page)
    if navigate:
        goto = getattr(page, "goto", None)
        if callable(goto):
            try:
                goto(url, wait_until="domcontentloaded", timeout=20_000)
            except TypeError:
                goto(url)
            except Exception as exc:  # noqa: BLE001
                msg = redact_secret(f"Could not open recording page ({type(exc).__name__}).", secret_for_scrub)
                return PageReadResult(status="failed", host=decision.host, message=msg)

    if stop_fn():
        return PageReadResult(status="stopped", host=decision.host, message="Stopped.")

    current_url = _safe_url(page, url)
    cur_host, _ = url_host_and_path(current_url)
    html = _read_html(page)

    # 1. Check sign-in / SSO page BEFORE ever touching a password grant.
    if is_signin_or_login_page(current_url, html):
        return PageReadResult(
            status="needs_signin",
            host=cur_host or decision.host,
            signin_url=f"https://{cur_host}/" if cur_host else None,
            message="This recording page asks you to sign in yourself. Open the sign-in page in Agent Chrome.",
        )

    # 2. Check password field (strict single-try recording password gate).
    password_used = False
    form_info = inspect_password_form(html)
    if form_info.password_count > 0:
        if password_grant is None:
            return PageReadResult(
                status="password_required",
                host=cur_host or decision.host,
                password_refused_reason="password_missing",
                message="This recording needs a passcode. Paste the passcode with the link in chat or in the same mail.",
            )
        check = check_recording_password_allowed(
            current_url,
            html,
            password_grant,
            already_attempted=password_used,
        )
        if not check.allowed:
            password_grant.clear()
            return PageReadResult(
                status="password_refused",
                host=cur_host or decision.host,
                password_refused_reason=check.reason,
                message=f"Did not fill recording password ({check.reason.replace('_', ' ')}).",
            )
        password_used = True
        ok, err_reason = _submit_recording_password_once(page, form_info.password_selector, password_grant)
        if not ok:
            return PageReadResult(
                status="password_refused",
                host=cur_host or decision.host,
                password_used=True,
                password_refused_reason=err_reason or "fill_failed",
                message="Could not fill the recording password; stopped without retrying.",
            )
        # Re-read after single attempt — if still refused, STOP immediately.
        current_url = _safe_url(page, current_url)
        html = _read_html(page)
        if is_signin_or_login_page(current_url, html):
            return PageReadResult(
                status="needs_signin",
                host=cur_host or decision.host,
                password_used=True,
                signin_url=f"https://{cur_host}/" if cur_host else None,
                message="The site redirected to a sign-in page after the passcode step.",
            )
        if is_password_refused(html):
            return PageReadResult(
                status="password_refused",
                host=cur_host or decision.host,
                password_used=True,
                password_refused_reason="rejected_by_page",
                message="The recording password was refused. Stopped immediately without retrying.",
            )

    if stop_fn():
        return PageReadResult(
            status="stopped",
            host=cur_host or decision.host,
            password_used=password_used,
            message="Stopped.",
        )

    # 3. Parse player page & press only explicitly allowed controls (Play, Captions, Transcript).
    parsed = parse_player_page(current_url, html)
    pressed: list[str] = []
    blocked: list[str] = []

    for btn in parsed.buttons:
        if btn.kind in ("transcript", "captions", "play"):
            if is_allowed_player_control(btn.label):
                if _click_allowed_button(page, btn.label, btn.selector):
                    pressed.append(btn.label)
            else:
                blocked.append(btn.label)

    if pressed:
        html = _read_html(page)
        parsed = parse_player_page(current_url, html)

    all_segments: list[LectureSegment] = list(parsed.segments)

    # 4. Read `<track>` / `.vtt` caption files that the page itself declares (never video downloads).
    for track in parsed.tracks:
        if stop_fn():
            return PageReadResult(
                status="stopped",
                player=parsed.player,
                segments=tuple(merge_repeated_segments(all_segments)),
                host=cur_host or decision.host,
                password_used=password_used,
                pressed_controls=tuple(pressed),
                blocked_controls=tuple(blocked),
                message="Stopped while reading captions.",
            )
        track_url = _resolve_relative_url(current_url, track.src)
        if not track_url or is_video_download_url(track_url):
            continue
        if fetch_vtt is not None:
            vtt_text = fetch_vtt(track_url)
            if vtt_text and len(vtt_text.encode("utf-8", errors="ignore")) <= MAX_VTT_BYTES:
                all_segments.extend(parse_vtt(vtt_text))

    # 5. Scroll transcript list if needed to capture lazy-loaded lines.
    prev_sig = _segments_signature(tuple(all_segments))
    scroll_steps = 0
    stalled_steps = 0
    while scroll_steps < max_scrolls and (parsed.has_more or parsed.scroll_selector):
        if stop_fn():
            merged = tuple(merge_repeated_segments(all_segments))
            return PageReadResult(
                status="stopped",
                player=parsed.player,
                segments=merged,
                duration_s=parsed.duration_s,
                host=cur_host or decision.host,
                password_used=password_used,
                pressed_controls=tuple(pressed),
                blocked_controls=tuple(blocked),
                message="Stopped while scrolling transcript.",
            )
        moved = _scroll_transcript(page, parsed.scroll_selector)
        if not moved:
            break
        scroll_steps += 1
        new_html = _read_html(page)
        new_parsed = parse_player_page(current_url, new_html)
        parsed = new_parsed
        all_segments.extend(new_parsed.segments)
        merged_now = tuple(merge_repeated_segments(all_segments))
        new_sig = _segments_signature(merged_now)
        if new_sig == prev_sig:
            stalled_steps += 1
            if not new_parsed.has_more or stalled_steps >= 2:
                break
        else:
            stalled_steps = 0
        prev_sig = new_sig

    final_segments = tuple(merge_repeated_segments(all_segments))

    # 6. Check coverage against video duration (if available) and return result.
    if not final_segments:
        return PageReadResult(
            status="no_transcript",
            player=parsed.player,
            duration_s=parsed.duration_s,
            host=cur_host or decision.host,
            password_used=password_used,
            pressed_controls=tuple(pressed),
            blocked_controls=tuple(blocked),
            message=NO_TRANSCRIPT_MESSAGE,
        )

    is_complete, last_ts, missing_range, missing_note = check_coverage(final_segments, parsed.duration_s)
    if not is_complete:
        return PageReadResult(
            status="partial",
            player=parsed.player,
            segments=final_segments,
            duration_s=parsed.duration_s,
            last_timestamp_s=last_ts,
            missing_range=missing_range,
            missing_note=missing_note,
            host=cur_host or decision.host,
            password_used=password_used,
            pressed_controls=tuple(pressed),
            blocked_controls=tuple(blocked),
            message=missing_note or "Transcript is incomplete.",
        )

    return PageReadResult(
        status="ok",
        player=parsed.player,
        segments=final_segments,
        duration_s=parsed.duration_s,
        last_timestamp_s=last_ts,
        host=cur_host or decision.host,
        password_used=password_used,
        pressed_controls=tuple(pressed),
        blocked_controls=tuple(blocked),
        message=f"Read {len(final_segments)} transcript lines from {parsed.player} player.",
    )


def build_recording_signin_card(url: str, *, course: str, zh: bool = False) -> dict[str, Any]:
    """Build the existing sign-in card when a recording page asks the student to sign in."""
    host, _ = url_host_and_path(url)
    pending = PendingSignIn(
        id=uuid4().hex[:12],
        site_name=f"{course} recording ({host})" if host else f"{course} recording",
        start_url=f"https://{host}/" if host else "",
        signin_url=f"https://{host}/" if host else None,
        site_hosts=(host,) if host else (),
        signin_hosts=(host,) if host else (),
        goal=f"read lecture transcript for {course}",
        target_url=None,
        zh=zh,
        created=datetime.now(timezone.utc),
        kind="sign_in",
    )
    return signin_card(pending)


def process_recording_page(
    conn: sqlite3.Connection,
    settings: Any,
    page: Any,
    url: str,
    *,
    course: str,
    title: str,
    recorded_at: str | None = None,
    recording_id: int | None = None,
    llm: Any = None,
    password_grant: RecordingPassword | None = None,
    stop_check: Callable[[], bool] | None = None,
    fetch_vtt: Callable[[str], str | None] | None = None,
    max_scrolls: int = MAX_SCROLL_STEPS,
    navigate: bool = True,
    now: datetime,
) -> tuple[PageReadResult, Path | None, ExtractedTipsResult | None]:
    """Read a recording page, save the transcript, extract grounded tips, and update SQLite.

    Never stores the recording password or secret query string anywhere in SQLite, audit, or files.
    """
    site_hosts = student_site_hosts(conn)
    approved_hosts = load_approved_hosts(conn)
    result = read_recording_page(
        page,
        url,
        password_grant=password_grant,
        site_hosts=site_hosts,
        approved_hosts=approved_hosts,
        stop_check=stop_check,
        fetch_vtt=fetch_vtt,
        max_scrolls=max_scrolls,
        navigate=navigate,
    )

    # Ensure a recording row exists (key hashed without secrets).
    rec_id = recording_id
    if rec_id is None and result.status not in ("refused",):
        rec_row, _ = record_discovery(
            conn,
            recording_key=recording_key_from_url(url),
            course=course,
            title=title,
            recorded_at=recorded_at,
            host=result.host or None,
            source_kind="page_reader",
            status="pending",
            now=now,
        )
        rec_id = rec_row.id

    if result.status in ("ok", "partial") and result.segments:
        out_file = save_transcript(
            lectures_dir(settings),
            course=course,
            date=(recorded_at or now.date().isoformat())[:10],
            title=title,
            source=f"player:{result.player} ({result.host})",
            segments=result.segments,
        )
        tips_result = extract_tips_resumable(
            result.segments,
            llm,
            course=course,
            state_path=state_path_for(out_file),
            stop_check=stop_check,
        )
        db_status = "partial" if (result.status == "partial" or tips_result.status != "done") else "done"
        if rec_id is not None:
            update_recording_result(
                conn,
                rec_id,
                status=db_status,
                file_name=out_file.name,
                tips_file=state_path_for(out_file).name,
                tip_count=len(tips_result.tips),
                coverage_note=result.missing_note,
                error=None,
                now=now,
            )
            repo.audit(
                conn,
                "agent",
                "lecture_transcript_read",
                {
                    "recording_id": rec_id,
                    "course": course,
                    "player": result.player,
                    "status": db_status,
                    "lines": len(result.segments),
                    "tips": len(tips_result.tips),
                    "password_used": result.password_used,
                },
                now=now,
            )
        return result, out_file, tips_result

    if rec_id is not None:
        if result.status == "no_transcript":
            update_recording_result(
                conn, rec_id, status="no_transcript", error=None, coverage_note=NO_TRANSCRIPT_MESSAGE, now=now
            )
        elif result.status in ("password_refused", "failed"):
            update_recording_result(
                conn,
                rec_id,
                status="failed",
                error=result.password_refused_reason or result.status,
                now=now,
            )
        elif result.status == "stopped":
            update_recording_result(conn, rec_id, status="partial", error="stopped", now=now)
        repo.audit(
            conn,
            "agent",
            "lecture_transcript_read",
            {
                "recording_id": rec_id,
                "course": course,
                "player": result.player,
                "status": result.status,
                "password_used": result.password_used,
                "reason": result.password_refused_reason or "",
            },
            now=now,
        )
    return result, None, None
