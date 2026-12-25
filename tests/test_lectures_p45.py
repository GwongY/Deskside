"""Tests for Lecture Recordings Parts 4 & 5 (Test 4: password gate, Test 6: players, Part 5: notify & API).

All pages are synthetic/saved HTML; no real sites, browsers, models, databases, or Discord.
No school name, course code from a real school, or real person name appears here.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from secretary.agent_loop.gate import GateContext, evaluate_call
from secretary.collectors.portal.agent_actions import observe_parts
from secretary.agent_loop.runner import OWNER_STOP, CancellationToken
from secretary.agent_loop.schemas import TypeArgs
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.lectures import (
    NO_TRANSCRIPT_MESSAGE,
    RawTip,
    RecordingPassword,
    TipList,
    build_lecture_ready_message,
    build_recording_signin_card,
    check_coverage,
    check_recording_password_allowed,
    collect_pending_notifications,
    detect_player,
    extract_recording_password,
    is_allowed_player_control,
    is_video_download_url,
    open_muted_recording_tab,
    parse_player_page,
    process_recording_page,
    read_recording_page,
    send_ready_notifications,
)
from secretary.lectures.store import (
    get_recording,
    record_discovery,
    recording_key_from_url,
    update_recording_result,
)
from secretary.lectures.transcript import lectures_dir
from secretary.store import repo
from secretary.store.db import connect

HK_TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 25, 14, 0, tzinfo=HK_TZ)  # daytime (outside default quiet hours 22:00-08:00)
QUIET_NOW = datetime(2026, 12, 25, 23, 30, tzinfo=HK_TZ)

SECRET_PW = "Sup3r-R3c-Pass!942"
SECRET_QUERY_TOKEN = "secretTok_XYZ987654"
ZOOM_URL = f"https://example.zoom.us/rec/share/abc123?pwd={SECRET_QUERY_TOKEN}"
PANOPTO_URL = "https://example.panopto.com/Panopto/Pages/Viewer.aspx?id=11111111-2222-3333-4444-555555555555"
STREAM_URL = "https://example.sharepoint.com/sites/course/_layouts/15/stream.aspx?id=lecture1"
GENERIC_URL = "https://example.panopto.eu/Panopto/Pages/Viewer.aspx?id=generic-01"


# ---------------------------------------------------------------------------
# Synthetic player HTML pages
# ---------------------------------------------------------------------------

GENERIC_HTML = """<!doctype html>
<html><body>
  <video data-duration="00:02:00">
    <track kind="captions" srclang="en" label="English" src="/captions/lec1.vtt">
  </video>
  <button>Play</button>
  <button>Captions</button>
  <button>Transcript</button>
  <button>Edit</button>
  <button>Delete</button>
  <button>Share</button>
  <button>Comment</button>
  <button>Download video</button>
  <div id="transcript-box" class="transcript-panel">
    <div class="transcript-line" data-timestamp="00:00:05">Welcome to lecture one on algorithms.</div>
    <div class="transcript-line" data-timestamp="00:00:45">The midterm exam will cover graph traversal.</div>
    <div class="transcript-line" data-timestamp="00:01:55">That concludes today's lecture.</div>
  </div>
</body></html>"""

PANOPTO_HTML = """<!doctype html>
<html><body>
  <video data-duration="00:03:00"></video>
  <button id="transcriptTabBtn">Transcript</button>
  <button>Edit</button>
  <button>Share</button>
  <button>Download video</button>
  <div id="transcriptTabPane" class="event-tab-scroll-pane">
    <div class="index-event-row">
      <span class="event-time">0:10</span>
      <span class="event-speaker">Lecturer</span>
      <span class="event-text">Today we review sorting algorithms.</span>
    </div>
    <div class="index-event-row">
      <span class="event-time">1:20</span>
      <span class="event-text">Quicksort complexity will be in the exam.</span>
    </div>
    <div class="index-event-row">
      <span class="event-time">2:55</span>
      <span class="event-text">See you next week.</span>
    </div>
  </div>
</body></html>"""

STREAM_HTML = """<!doctype html>
<html><body>
  <video data-duration="00:04:00"></video>
  <button>Show transcript</button>
  <button>Delete</button>
  <button>Comment</button>
  <div data-automationid="transcript-list" class="ms-transcript-list">
    <div data-automationid="transcript-entry" class="ms-transcript-item">
      <span class="entryTimestamp">00:00:12</span>
      <span class="entrySpeaker">Host</span>
      <span class="entryText">Please note the final exam format is closed book.</span>
    </div>
    <div data-automationid="transcript-entry" class="ms-transcript-item">
      <span class="entryTimestamp">00:03:50</span>
      <span class="entryText">End of session summary.</span>
    </div>
  </div>
</body></html>"""

ZOOM_HTML = """<!doctype html>
<html><body>
  <video data-duration="00:05:00"></video>
  <button>Audio transcript</button>
  <button>Share</button>
  <button>Download</button>
  <ul class="transcript-list">
    <li class="transcript-list-item">
      <span class="user-name-span">Instructor:</span>
      <span class="timeline">00:00:08</span>
      <span class="text">Exam date is 15 January 2027 at 9am.</span>
    </li>
    <li class="transcript-list-item">
      <span class="user-name-span">Instructor:</span>
      <span class="timeline">00:04:55</span>
      <span class="text">Thanks everyone for attending.</span>
    </li>
  </ul>
</body></html>"""

NO_TRANSCRIPT_HTML = """<!doctype html>
<html><body>
  <video data-duration="00:45:00"></video>
  <button>Play</button>
  <button>Download video</button>
  <p>No captions available for this video.</p>
</body></html>"""

SCROLL_PAGE_1 = """<!doctype html>
<html><body>
  <video data-duration="01:00:00"></video>
  <div id="transcriptTabPane" class="event-tab-scroll-pane" data-has-more="true">
    <div class="index-event-row"><span class="event-time">00:00:10</span><span class="event-text">Opening remarks.</span></div>
    <div class="index-event-row"><span class="event-time">00:10:00</span><span class="event-text">Part one overview.</span></div>
  </div>
</body></html>"""

SCROLL_PAGE_2_EARLY_STOP = """<!doctype html>
<html><body>
  <video data-duration="01:00:00"></video>
  <div id="transcriptTabPane" class="event-tab-scroll-pane" data-has-more="false">
    <div class="index-event-row"><span class="event-time">00:00:10</span><span class="event-text">Opening remarks.</span></div>
    <div class="index-event-row"><span class="event-time">00:10:00</span><span class="event-text">Part one overview.</span></div>
    <div class="index-event-row"><span class="event-time">00:25:00</span><span class="event-text">Stopped loading here.</span></div>
  </div>
</body></html>"""

RECORDING_PASSCODE_HTML = """<!doctype html>
<html><body>
  <h2>Enter the passcode to watch this recording</h2>
  <form method="post" action="/rec/share/abc123">
    <input type="hidden" name="csrf" value="tok123">
    <label for="passcode">Passcode</label>
    <input id="passcode" name="passcode" type="password">
    <button type="submit">Watch recording</button>
  </form>
</body></html>"""


class FakePage:
    """In-memory fake Playwright page recording every action for assertions."""

    def __init__(self, url: str, html_pages: list[str], *, after_password_html: str | None = None):
        self._url = url
        self._pages = list(html_pages)
        self._idx = 0
        self._after_password_html = after_password_html
        self.muted_script_installed = False
        self.pressed_controls: list[str] = []
        self.filled_passwords: list[tuple[str, str]] = []
        self.password_submits = 0
        self.scroll_calls = 0
        self.route_handler = None

    @property
    def url(self) -> str:
        return self._url

    def goto(self, url: str, **_kw) -> None:
        self._url = url

    def add_init_script(self, script: str) -> None:
        if "muted" in script:
            self.muted_script_installed = True

    def evaluate(self, script: str, *_args):  # noqa: ANN201
        if "muted" in script:
            self.muted_script_installed = True
        return False

    def route(self, _pattern: str, handler) -> None:
        self.route_handler = handler

    def content(self) -> str:
        return self._pages[min(self._idx, len(self._pages) - 1)]

    def click_control(self, label: str) -> bool:
        self.pressed_controls.append(label)
        return True

    def scroll_transcript(self, _selector: str | None) -> bool:
        self.scroll_calls += 1
        if self._idx + 1 < len(self._pages):
            self._idx += 1
            return True
        return False

    def fill_password(self, selector: str, value: str) -> None:
        self.filled_passwords.append((selector, value))

    def submit_password(self) -> None:
        self.password_submits += 1
        if self._after_password_html is not None:
            self._pages = [self._after_password_html]
            self._idx = 0


class FakeLLM:
    def __init__(self, tips: list[RawTip]):
        self.tips = tips
        self.prompts: list[str] = []

    def complete_json(self, *, system: str, user: str, schema, step: str, private: bool = True, max_tokens: int = 2000):  # noqa: ANN001
        self.prompts.append(system + "\n" + user)
        return TipList(tips=self.tips)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "secretary.db",
        finance_db_path=tmp_path / "finance.db",
        data_label="simulated",
        email_send_mode="off",
        notes_dir=None,
        gmail_address="",
        gmail_app_password="",
        discord_bot_token="",
        discord_owner_id=123456,
    )


# ---------------------------------------------------------------------------
# TEST 4: Recording password gate (allowed case + every refusal + zero leaks)
# ---------------------------------------------------------------------------

def test_password_allowed_fills_once_reads_transcript_and_never_leaks(tmp_path: Path, caplog):
    caplog.set_level(logging.DEBUG)
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    mail_text = f"Lecture recording is ready: {ZOOM_URL}\nPasscode: {SECRET_PW}"
    grant = extract_recording_password(mail_text, url=ZOOM_URL, source_kind="mail", source_ref="m1")
    assert grant is not None
    # repr / str must NEVER reveal the secret
    assert SECRET_PW not in repr(grant)
    assert SECRET_PW not in str(grant)

    page = FakePage(ZOOM_URL, [RECORDING_PASSCODE_HTML], after_password_html=ZOOM_HTML)
    llm = FakeLLM([RawTip(kind="date", quote="Exam date is 15 January 2027 at 9am.", summary="Exam date")])
    result, out_file, tips_res = process_recording_page(
        conn,
        settings,
        page,
        ZOOM_URL,
        course="CS101",
        title="Week 1 Lecture",
        recorded_at="2026-12-20",
        llm=llm,
        password_grant=grant,
        now=NOW,
    )

    assert result.status == "ok"
    assert result.player == "zoom"
    assert result.password_used is True
    assert len(page.filled_passwords) == 1
    assert page.password_submits == 1
    assert page.filled_passwords[0][1] == SECRET_PW
    assert grant.used is True
    assert grant.secret_value() == ""  # wiped in memory after single use

    # Secret MUST NOT appear in DB, audit, logs, LLM prompts, transcript file, tips file, or Discord message
    db_dump = json.dumps([dict(r) for r in conn.execute("SELECT * FROM lecture_recording").fetchall()])
    audit_dump = json.dumps([dict(r) for r in conn.execute("SELECT * FROM audit").fetchall()])
    assert SECRET_PW not in db_dump
    assert SECRET_QUERY_TOKEN not in db_dump
    assert SECRET_PW not in audit_dump
    assert SECRET_QUERY_TOKEN not in audit_dump
    assert SECRET_PW not in caplog.text
    assert SECRET_PW not in "\n".join(llm.prompts)
    assert out_file is not None
    assert SECRET_PW not in out_file.read_text(encoding="utf-8")
    assert tips_res is not None and tips_res.state_path is not None
    assert SECRET_PW not in tips_res.state_path.read_text(encoding="utf-8")

    rec = get_recording(conn, conn.execute("SELECT id FROM lecture_recording").fetchone()["id"])
    assert rec is not None
    discord_msg = build_lecture_ready_message(rec, minimal=False)
    assert SECRET_PW not in discord_msg
    assert SECRET_QUERY_TOKEN not in discord_msg
    assert "Exam date is 15 January" not in discord_msg  # count only!
    assert "1 exam tip" in discord_msg
    conn.close()


def test_password_refused_for_every_single_violated_condition():
    # 1. Unknown / non-recording host (even if approved or student site)
    unknown_url = "https://recordings.other-host.example/watch?id=1"
    grant_unknown = RecordingPassword(SECRET_PW, unknown_url, "chat")
    r1 = check_recording_password_allowed(unknown_url, RECORDING_PASSCODE_HTML, grant_unknown)
    assert not r1.allowed and r1.reason == "not_known_recording_host"

    # Look-alike host
    lookalike_url = "https://pan0pto.example/watch?id=1"
    r1b = check_recording_password_allowed(lookalike_url, RECORDING_PASSCODE_HTML, RecordingPassword(SECRET_PW, lookalike_url, "chat"))
    assert not r1b.allowed and r1b.reason == "not_known_recording_host"

    # 2. Sign-in / SSO page (by URL path AND by wording AND by identity host)
    sso_url = "https://example.panopto.com/Panopto/login/signin"
    r2a = check_recording_password_allowed(sso_url, RECORDING_PASSCODE_HTML, RecordingPassword(SECRET_PW, sso_url, "chat"))
    assert not r2a.allowed and r2a.reason == "signin_page"

    sso_html = '<html><body><p>Sign in with your school account. Forgot password?</p><input type="password" name="p"></body></html>'
    r2b = check_recording_password_allowed(ZOOM_URL, sso_html, RecordingPassword(SECRET_PW, ZOOM_URL, "chat"))
    assert not r2b.allowed and r2b.reason == "signin_page"

    id_host_url = "https://login.microsoftonline.com/common/oauth2/authorize"
    r2c = check_recording_password_allowed(id_host_url, RECORDING_PASSCODE_HTML, RecordingPassword(SECRET_PW, id_host_url, "chat"))
    assert not r2c.allowed and r2c.reason in ("not_known_recording_host", "signin_page")

    # 3. More than one password field
    two_pw_html = '<html><body><input type="password" name="p1"><input type="password" name="p2"></body></html>'
    r3a = check_recording_password_allowed(ZOOM_URL, two_pw_html, RecordingPassword(SECRET_PW, ZOOM_URL, "chat"))
    assert not r3a.allowed and r3a.reason == "multiple_password_fields"

    # 4. Username or email field present
    user_pw_html = '<html><body><input type="email" name="user"><input type="password" name="pw"></body></html>'
    r3b = check_recording_password_allowed(ZOOM_URL, user_pw_html, RecordingPassword(SECRET_PW, ZOOM_URL, "chat"))
    assert not r3b.allowed and r3b.reason == "user_or_email_field_present"

    text_user_html = '<html><body><input type="text" placeholder="Username"><input type="password" name="pw"></body></html>'
    r3c = check_recording_password_allowed(ZOOM_URL, text_user_html, RecordingPassword(SECRET_PW, ZOOM_URL, "chat"))
    assert not r3c.allowed and r3c.reason == "user_or_email_field_present"

    # 5. Password missing
    r4a = check_recording_password_allowed(ZOOM_URL, RECORDING_PASSCODE_HTML, None)
    assert not r4a.allowed and r4a.reason == "password_missing"

    # Password from a different link / mail
    other_url = "https://example.zoom.us/rec/share/DIFFERENT999"
    r4b = check_recording_password_allowed(ZOOM_URL, RECORDING_PASSCODE_HTML, RecordingPassword(SECRET_PW, other_url, "mail"))
    assert not r4b.allowed and r4b.reason == "password_link_mismatch"
    assert extract_recording_password(f"Passcode: {SECRET_PW} for {other_url}", url=ZOOM_URL, source_kind="mail") is None

    # 6. Refused on first try -> stops immediately without retrying
    refused_html = '<html><body><p>Incorrect passcode. Try again.</p><input type="password" name="passcode"></body></html>'
    page = FakePage(ZOOM_URL, [RECORDING_PASSCODE_HTML], after_password_html=refused_html)
    grant = RecordingPassword(SECRET_PW, ZOOM_URL, "chat")
    res = read_recording_page(page, ZOOM_URL, password_grant=grant)
    assert res.status == "password_refused"
    assert res.password_refused_reason == "rejected_by_page"
    assert res.password_used is True
    assert len(page.filled_passwords) == 1
    assert page.password_submits == 1
    assert SECRET_PW not in res.message

    # Calling again with same grant refuses because already used
    r5 = check_recording_password_allowed(ZOOM_URL, RECORDING_PASSCODE_HTML, grant)
    assert not r5.allowed and r5.reason == "already_attempted"


def test_normal_agent_gate_still_blocks_password_fields(tmp_path: Path):
    settings = _settings(tmp_path)
    connect(settings.db_path).close()
    obs = observe_parts(ZOOM_URL, RECORDING_PASSCODE_HTML)
    pw_ctrl = next(c for c in obs.controls if c.type_attr == "password")
    assert pw_ctrl.tier == "T3"
    fake_session = SimpleNamespace(last_browser_obs=obs)
    ctx = GateContext(
        db_path=settings.db_path,
        settings=settings,
        owner_request="open recording",
        session=fake_session,
    )
    verdict = evaluate_call(
        "type",
        TypeArgs(target="browser", n=pw_ctrl.n, text=SECRET_PW, snapshot_hash=obs.snapshot_hash),
        ctx,
    )
    assert verdict.decision == "block"
    assert verdict.tier == "T3"


def test_signin_page_uses_existing_signin_card_flow():
    sso_html = '<html><body><p>Sign in with your school account</p><input type="email"><input type="password"></body></html>'
    page = FakePage(PANOPTO_URL, [sso_html])
    res = read_recording_page(page, PANOPTO_URL)
    assert res.status == "needs_signin"
    card = build_recording_signin_card(PANOPTO_URL, course="CS101")
    assert card["kind"] == "sign_in"
    assert "sign in" in card["message"].lower()


# ---------------------------------------------------------------------------
# TEST 6: Players (generic, Panopto, Stream, Zoom), no transcript, early scroll stop, forbidden buttons
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("url", "html", "expected_player", "expected_phrase"),
    [
        (GENERIC_URL, GENERIC_HTML, "generic", "graph traversal"),
        (PANOPTO_URL, PANOPTO_HTML, "panopto", "Quicksort complexity"),
        (STREAM_URL, STREAM_HTML, "stream", "closed book"),
        (ZOOM_URL, ZOOM_HTML, "zoom", "15 January 2027"),
    ],
)
def test_all_four_players_parse_and_never_press_forbidden_controls(url, html, expected_player, expected_phrase):
    # Force generic parser check on a non-panopto URL for the generic fixture
    test_url = "https://recordings.example/watch" if expected_player == "generic" else url
    assert detect_player(test_url, html) == expected_player
    parsed = parse_player_page(test_url, html)
    assert parsed.player == expected_player
    assert parsed.segments
    assert any(expected_phrase in s.text for s in parsed.segments)

    # Allowed buttons only in parsed.buttons
    for btn in parsed.buttons:
        assert is_allowed_player_control(btn.label)

    # Also test full reader flow with fake page (on allowed host)
    page_url = GENERIC_URL if expected_player == "generic" else url
    page = FakePage(page_url, [html])
    res = read_recording_page(page, page_url)
    assert res.status == "ok"
    assert page.muted_script_installed is True
    for forbidden in ("Edit", "Delete", "Share", "Comment", "Download", "Download video"):
        assert forbidden not in page.pressed_controls


def test_generic_vtt_track_is_read_and_video_downloads_blocked():
    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:05.000\nHello from VTT captions.\n"
    html = '<html><body><video data-duration="00:00:10"><track kind="captions" src="/cap/1.vtt"></video></body></html>'
    page = FakePage(PANOPTO_URL, [html])
    fetched: list[str] = []

    def fake_fetch(u: str) -> str:
        fetched.append(u)
        return vtt

    res = read_recording_page(page, PANOPTO_URL, fetch_vtt=fake_fetch)
    assert res.status == "ok"
    assert fetched == ["https://example.panopto.com/cap/1.vtt"]
    assert any("Hello from VTT captions." in s.text for s in res.segments)
    assert is_video_download_url("https://example.panopto.com/video.mp4") is True
    assert is_video_download_url("https://example.panopto.com/stream.m3u8") is True
    assert is_video_download_url("https://example.panopto.com/watch?id=1&download=1") is True
    assert is_video_download_url("https://example.panopto.com/cap/1.vtt") is False


def test_open_muted_recording_tab_blocks_video_downloads_and_allows_single_pw_post():
    aborted: list[str] = []
    continued: list[str] = []

    class MockRoute:
        def __init__(self, url: str):
            self.url = url

        def abort(self):
            aborted.append(self.url)

        def continue_(self):
            continued.append(self.url)

    class MockPage:
        def __init__(self):
            self.handler = None
            self.inits = []

        def add_init_script(self, s: str):
            self.inits.append(s)

        def evaluate(self, _s: str):
            return False

        def route(self, _pat: str, handler):
            self.handler = handler

    mock_page = MockPage()
    ctx = SimpleNamespace(new_page=lambda: mock_page)
    tab = open_muted_recording_tab(ctx, ZOOM_URL)
    assert tab is mock_page
    assert any("muted" in s for s in mock_page.inits)

    # Video download blocked
    mock_page.handler(MockRoute("https://example.zoom.us/rec.mp4"), SimpleNamespace(method="GET", url="https://example.zoom.us/rec.mp4"))
    assert aborted == ["https://example.zoom.us/rec.mp4"]
    # Normal VTT GET allowed
    mock_page.handler(MockRoute("https://example.zoom.us/cap.vtt"), SimpleNamespace(method="GET", url="https://example.zoom.us/cap.vtt"))
    assert continued == ["https://example.zoom.us/cap.vtt"]
    # Random POST blocked
    mock_page.handler(MockRoute("https://example.zoom.us/comment"), SimpleNamespace(method="POST", url="https://example.zoom.us/comment"))
    assert "https://example.zoom.us/comment" in aborted


def test_no_transcript_reports_notes_folder_guidance():
    page = FakePage(PANOPTO_URL, [NO_TRANSCRIPT_HTML])
    res = read_recording_page(page, PANOPTO_URL)
    assert res.status == "no_transcript"
    assert res.message == NO_TRANSCRIPT_MESSAGE
    assert "notes folder" in res.message.lower()
    assert "lecturer allows downloading" in res.message.lower()


def test_scrolling_stops_early_and_reports_missing_part():
    page = FakePage(PANOPTO_URL, [SCROLL_PAGE_1, SCROLL_PAGE_2_EARLY_STOP])
    res = read_recording_page(page, PANOPTO_URL)
    assert res.status == "partial"
    assert page.scroll_calls >= 1
    assert res.missing_range == (1500.0, 3600.0)
    assert res.missing_note is not None
    assert "25:00" in res.missing_note
    assert "1:00:00" in res.missing_note

    # Unit check on coverage helper
    ok, last, missing, note = check_coverage(res.segments, 1505.0)
    assert ok is True and last == 1500.0 and missing is None and note is None


def test_owner_stop_halts_reading_cleanly():
    tok = CancellationToken()
    tok.cancel()
    page = FakePage(PANOPTO_URL, [PANOPTO_HTML])
    reset_tok = OWNER_STOP.set(tok)
    try:
        res = read_recording_page(page, PANOPTO_URL)
    finally:
        OWNER_STOP.reset(reset_tok)
    assert res.status == "stopped"
    assert page.pressed_controls == []


@pytest.mark.parametrize(
    "label",
    ["Edit", "Delete", "Share", "Comment", "Download", "Download video", "Edit transcript", "Delete recording"],
)
def test_forbidden_control_policy_blocks_all(label: str):
    assert is_allowed_player_control(label) is False


@pytest.mark.parametrize("label", ["Play", "Captions", "Closed captions", "CC", "Transcript", "Show transcript"])
def test_allowed_control_policy_permits_safe_controls(label: str):
    assert is_allowed_player_control(label) is True


# ---------------------------------------------------------------------------
# PART 5: Discord notification (count only, dedup, pause, quiet, minimal) + Dashboard API
# ---------------------------------------------------------------------------

def test_part5_discord_notification_count_only_dedup_pause_and_quiet(tmp_path: Path):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    rec, _ = record_discovery(
        conn,
        recording_key=recording_key_from_url(ZOOM_URL),
        course="CS101",
        title="Secret Title Never Sent",
        recorded_at="2026-12-20",
        host="example.zoom.us",
        source_kind="mail",
        status="done",
        now=NOW,
    )
    update_recording_result(
        conn, rec.id, status="done", file_name="CS101 2026-12-20 lec.txt",
        tips_file="CS101 2026-12-20 lec.tips.json", tip_count=3, now=NOW,
    )

    # Quiet hours -> held
    assert collect_pending_notifications(conn, settings, now=QUIET_NOW) == []
    # Owner chatting -> held
    assert collect_pending_notifications(conn, settings, now=NOW, owner_chatting=True) == []
    # Paused -> held
    repo.set_paused(conn, True)
    assert collect_pending_notifications(conn, settings, now=NOW) == []
    repo.set_paused(conn, False)

    # Full mode: count only (no title, no quote, no URL, no password)
    batch = collect_pending_notifications(conn, settings, now=NOW)
    assert len(batch) == 1
    msg_full = batch[0][1]
    assert "3 exam tips" in msg_full
    assert "Secret Title Never Sent" not in msg_full
    assert SECRET_QUERY_TOKEN not in msg_full
    assert "https://" not in msg_full

    # Minimal mode: hides even course code
    repo.set_setting(conn, "discord_detail", "minimal")
    batch_min = collect_pending_notifications(conn, settings, now=NOW)
    assert "3 exam tips" in batch_min[0][1]
    assert "CS101" not in batch_min[0][1]
    conn.close()

    # Send through bot/send.py -> succeeds once, then deduped
    sent_texts: list[str] = []

    class FakeTarget:
        async def send(self, text: str, **_kw):
            sent_texts.append(text)

    first = asyncio.run(send_ready_notifications(settings.db_path, settings, FakeTarget(), now=NOW))
    second = asyncio.run(send_ready_notifications(settings.db_path, settings, FakeTarget(), now=NOW))
    assert first == [rec.id]
    assert second == []
    assert len(sent_texts) == 1


def test_part5_dashboard_api_returns_tips_with_quote_time_and_no_auto_save(tmp_path: Path):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    rec, _ = record_discovery(
        conn,
        recording_key=recording_key_from_url(PANOPTO_URL),
        course="CS101",
        title="Week 2 Lecture",
        recorded_at="2026-12-21",
        host="example.panopto.com",
        source_kind="page_reader",
        status="done",
        now=NOW,
    )
    ldir = lectures_dir(settings)
    ldir.mkdir(parents=True, exist_ok=True)
    tips_name = "CS101 2026-12-21 Week 2 Lecture.tips.json"
    (ldir / tips_name).write_text(
        json.dumps({
            "status": "done",
            "tips": [
                {
                    "kind": "date",
                    "quote": "Midterm is on 12 February.",
                    "summary": "Midterm date",
                    "start": 125.0,
                    "stamp": "02:05",
                    "speaker": "Lecturer",
                    "offer_deadline": True,
                },
                {
                    "kind": "in_exam",
                    "quote": "Dynamic programming will be tested.",
                    "summary": "DP in exam",
                    "start": 600.0,
                    "stamp": "10:00",
                    "speaker": None,
                    "offer_deadline": False,
                },
            ],
        }),
        encoding="utf-8",
    )
    update_recording_result(
        conn, rec.id, status="done", file_name="CS101 2026-12-21 Week 2 Lecture.txt",
        tips_file=tips_name, tip_count=2, now=NOW,
    )
    conn.close()

    app = create_dashboard_app(settings.db_path, settings=settings, llm=None)
    client = TestClient(app)
    r_list = client.get("/api/lectures")
    assert r_list.status_code == 200
    recs = r_list.json()["recordings"]
    assert len(recs) == 1
    assert recs[0]["tip_count"] == 2
    assert recs[0]["has_transcript"] is True

    r_tips = client.get(f"/api/lectures/{rec.id}/tips")
    assert r_tips.status_code == 200
    tips = r_tips.json()["tips"]
    assert len(tips) == 2
    assert tips[0]["kind"] == "date"
    assert tips[0]["quote"] == "Midterm is on 12 February."
    assert tips[0]["stamp"] == "02:05"
    assert tips[0]["offer_deadline"] is True
    assert tips[0]["auto_saved"] is False
    assert tips[1]["offer_deadline"] is False
    assert tips[1]["auto_saved"] is False

    # Missing recording returns 404
    assert client.get("/api/lectures/9999/tips").status_code == 404


def test_dashboard_includes_lecture_tips_panel_without_remote_resources():
    from secretary import privacy_report
    from secretary.dashboard.page import page_html

    html = page_html()
    assert "loadLectureTips" in html
    assert "/api/lectures" in html
    assert "Date tip (not auto-saved)" in html
    assert privacy_report.remote_resources(html) == []
