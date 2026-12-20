"""Bosco's fourth PC test (Dec 20, after PR #21): Remove that did not clear a saved secret, Blackboard's Courses
button, the eStudent course search that ended on an error, the sign-in card choice, Canvas cards when signed in,
a Login button that only resumes the PolyU session, the Discord bot after a restart, Collect now, the timetable's
time column, secret replies, the Settings jump bar, and Gmail: a guide, more accounts and an approved archive."""
from __future__ import annotations

import asyncio
import imaplib
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from secretary import secret_store
from secretary.config import Settings
from secretary.store import repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 21, 9, 0, tzinfo=HKT)
HDR = {"X-Secretary-Request": "1"}
TOKEN = "MTA5ODc2NTQzMjEwOTg3NjU0Mw.GaBcDe.abcdefghijklmnopqrstuvwxyz0123456789AB"
PW = "abcdefghijklmnop"
STATIC = Path(__file__).resolve().parent.parent / "secretary" / "dashboard" / "static" / "index.html"


# ---------------------------------------------------------------- 1. Remove really clears (even with a .env value)

def test_remove_goes_back_to_the_env_value_the_app_started_with(tmp_path):
    s = SimpleNamespace(db_path=str(tmp_path / "s.db"), discord_bot_token="", gmail_address="", gmail_app_password="")
    secret_store.save(s, "discord_bot_token", TOKEN, now=NOW)
    assert secret_store.clear(s, "discord_bot_token")["set"] is False and s.discord_bot_token == ""
    env = SimpleNamespace(db_path=str(tmp_path / "e.db"), discord_bot_token="from-env.abcdefghijklmnopqrstu.x" * 1)
    secret_store.save(env, "discord_bot_token", TOKEN, now=NOW)
    info = secret_store.clear(env, "discord_bot_token")
    assert info["source"] == "env" and env.discord_bot_token.startswith("from-env")  # .env still there, said so


# ---------------------------------------------------------------- 2. nav buttons, sign-in choice, hidden frames

class _Req:
    def __init__(self, method, url, nav=False, kind="xhr", frame=None):
        self.method, self.url, self._nav, self.resource_type, self.frame = method, url, nav, kind, frame

    def is_navigation_request(self):
        return self._nav


class _Route:
    def __init__(self, log):
        self.log = log

    def continue_(self):
        self.log.append("continue")

    def abort(self):
        self.log.append("abort")


class _Page:
    def __init__(self, html, posts, url="https://learn.polyu.edu.hk/ultra/stream"):
        self.url, self.html, self.posts, self.log, self.handler = url, html, posts, [], None
        self.main_frame = object()

    def route(self, pattern, handler):
        self.handler = handler

    def on(self, *a):
        pass

    def content(self):
        return self.html

    def get_by_role(self, role, name="", exact=False):
        page = self

        class L:
            def count(self):
                return 1

            def nth(self, i):
                return self

            @property
            def first(self):
                return self

            def click(self, timeout=None):
                for req in page.posts:
                    page.handler(_Route(page.log), req)
        return L()

    def wait_for_load_state(self, *a):
        pass

    def wait_for_timeout(self, *a):
        pass


def test_blackboard_courses_button_reads_without_a_card():
    from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface

    host = "learn.polyu.edu.hk"
    page = _Page('<nav><button type="button">Courses</button></nav>', [_Req("POST", f"https://{host}/learn/api/x")])
    surf = PlaywrightBrowserSurface(page, allowed_hosts=(host,))
    btn = next(c for c in surf.observe().controls if c.label == "Courses")
    assert btn.kind == "button" and btn.tier == "T0"
    surf.click(btn)
    assert page.log == ["continue"]


def test_a_hidden_session_frame_is_not_a_sign_in_page():
    from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface

    host = "canvas.polyu.edu.hk"
    page = _Page("<h1>Dashboard</h1>", [], url=f"https://{host}/")
    surf = PlaywrightBrowserSurface(page, allowed_hosts=(host,))
    child = SimpleNamespace(parent_frame=page.main_frame)
    surf._guard(_Route(page.log), _Req("GET", "https://login.microsoftonline.com/x", nav=True, kind="document",
                                       frame=child))
    assert not surf.signin_seen and "signin_subframe" in surf.blocked
    surf._guard(_Route(page.log), _Req("GET", "https://login.microsoftonline.com/x", nav=True, kind="document",
                                       frame=page.main_frame))
    assert surf.signin_seen


def test_login_block_gives_a_sign_in_card_and_submit_a_your_step_card():
    from secretary.chat.service import _AUTH_BLOCK_RE
    from secretary.collectors.portal.agent_actions import classify_control

    login = classify_control(kind="button", label="Log in")
    final = classify_control(kind="button", label="Final submit")
    assert login[0] == "T3" and _AUTH_BLOCK_RE.search(login[1])
    assert final[0] == "T3" and not _AUTH_BLOCK_RE.search(final[1])


# ---------------------------------------------------------------- 3. a Login button that only resumes the session

def test_polyu_login_without_a_password_box_needs_a_card_not_a_refusal():
    from secretary.collectors.portal.agent_actions import SSO_REASON, allow_sso_resume, observe_html

    home = observe_html("https://www38.polyu.edu.hk/eStudent/", '<h1>eStudent</h1><button>Login</button>')
    login = next(c for c in allow_sso_resume(home).controls if c.label == "Login")
    assert login.tier == "T2" and login.block_reason == SSO_REASON
    form = observe_html("https://www38.polyu.edu.hk/eStudent/",
                        '<form><input name="user"><input type="password" name="pw"><button>Login</button></form>')
    assert next(c for c in allow_sso_resume(form).controls if c.label == "Login").tier == "T3"  # a password box
    other = observe_html("https://shop.example.com/", '<button>Login</button>')
    assert next(c for c in allow_sso_resume(other).controls if c.label == "Login").tier == "T3"  # not PolyU
    out = observe_html("https://www38.polyu.edu.hk/eStudent/", '<button>Logout</button>')
    assert next(c for c in allow_sso_resume(out).controls if c.label == "Logout").tier == "T3"


def test_approved_resume_may_load_polyu_sign_in_but_stops_at_a_password_page():
    from secretary.collectors.portal.agent_actions import SSO_REASON, InteractiveControl
    from secretary.collectors.portal.browser_surface import ActionRefused, PlaywrightBrowserSurface

    host = "www38.polyu.edu.hk"
    page = _Page("<button>Login</button>", [_Req("GET", "https://adfs.polyu.edu.hk/adfs/ls", nav=True, kind="document",
                                                 frame=None)], url=f"https://{host}/eStudent/")
    surf = PlaywrightBrowserSurface(page, allowed_hosts=(host,))
    ctrl = InteractiveControl(n=1, kind="button", label="Login", tier="T2", block_reason=SSO_REASON)
    surf.click(ctrl, approved=True)  # the session comes back: PolyU's sign-in host loaded and handed it over
    assert page.log == ["continue"] and "sso_resume" in surf.blocked and not surf._sso_ok
    page.url = "https://adfs.polyu.edu.hk/adfs/ls"  # but it stayed on the password page this time
    with pytest.raises(ActionRefused):
        surf.click(ctrl, approved=True)
    assert surf.signin_seen
    with pytest.raises(ActionRefused):  # never without the card
        surf.click(InteractiveControl(n=1, kind="button", label="Login", tier="T3"), approved=False)


# ---------------------------------------------------------------- 4. the bot after a restart, Collect now

def test_bot_restarts_after_a_dashboard_restart_unless_stopped(tmp_path):
    from secretary.bot import process

    s = SimpleNamespace(db_path=str(tmp_path / "s.db"), discord_bot_token=TOKEN)
    started = []
    pop = lambda a, **k: started.append(a) or SimpleNamespace(pid=77)  # noqa: E731
    assert process.resume_after_restart(s, alive=lambda p: False, lock_held=lambda x: False, popen=pop) is False
    (tmp_path / process.STATE_NAME).write_text(json.dumps({"pid": 12}))
    assert process.resume_after_restart(s, alive=lambda p: False, lock_held=lambda x: False, popen=pop) is True
    assert started and json.loads((tmp_path / process.STATE_NAME).read_text())["pid"] == 77
    assert process.resume_after_restart(s, alive=lambda p: True, lock_held=lambda x: True, popen=pop) is False


@pytest.mark.raw_client
def test_collect_now_button_runs_a_collect(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from secretary.dashboard.app import create_dashboard_app
    from secretary.pipeline import collect

    settings = Settings(_env_file=None, db_path=tmp_path / "secretary.db", finance_db_path=tmp_path / "f.db",
                        data_label="simulated")
    connect(settings.db_path).close()
    monkeypatch.setattr(collect, "collect_all", lambda *a, **k: {"pages": 5, "new": 2, "items": 3,
                                                                  "needs_login": ["bb"], "site_names": {"bb": "Blackboard"}})
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, llm=SimpleNamespace(),
                                             now_fn=lambda: NOW))
    assert client.post("/api/collect", json={}).status_code == 403
    assert client.post("/api/collect", json={}, headers=HDR).json()["running"] is True
    for _ in range(50):
        d = client.get("/api/collect").json()
        if not d["running"]:
            break
        __import__("time").sleep(0.05)
    assert "Read 5 messages and pages (2 new); found 3" in d["message"] and "Blackboard" in d["message"]
    assert 'id="collect-now"' in STATIC.read_text(encoding="utf-8")


# ---------------------------------------------------------------- 5. timetable times, secret replies, jump bar

def test_timetable_takes_the_clock_column_and_names_a_period():
    from secretary.chat.service import _table_preview

    rows = [{"Subject Code": "HTI1710", "Class": "LEC", "Day": "Mon", "Period": "1", "Time": "08:30-10:20",
             "Venue": "Y303"}]
    assert _table_preview(rows) == ["HTI1710 | LEC | Mon | 08:30-10:20 | Y303"]
    assert _table_preview([{"Subject Code": "HTI1710", "Day": "Mon", "Period": "9", "Venue": "Y303"}]) == [
        "HTI1710 | Mon | period 9 | Y303"]


def test_secret_questions_point_to_the_settings_box():
    from secretary import settings_edit

    s = SimpleNamespace(discord_bot_token="x", gmail_app_password="y")
    assert "Settings -> Mail account" in settings_edit.describe_one(None, s, "gmail app password")
    assert "Settings -> Discord bot" in settings_edit.describe_one(None, s, "discord bot token")


def test_settings_jump_bar_is_a_grouped_glass_panel():
    html = STATIC.read_text(encoding="utf-8")
    assert ".sec-nav .grp-label" in html and "background: var(--glass)" in html.split(".sec-nav {", 1)[1][:600]
    assert "['Set up', [" in html and "['Discord', [" in html and "['Your data', [" in html


# ---------------------------------------------------------------- 6. Gmail: guide, more accounts, approved archive

def test_mail_guide_opens_googles_app_password_page():
    from secretary.dashboard.app import GMAIL_APP_PASSWORD_URL

    html = STATIC.read_text(encoding="utf-8")
    assert GMAIL_APP_PASSWORD_URL == "https://myaccount.google.com/apppasswords"
    assert "guideLink.href = d.guide_url" in html and "guideLink.rel = 'noopener noreferrer'" in html


def test_more_mail_accounts_are_sealed_and_read(tmp_path):
    s = SimpleNamespace(db_path=str(tmp_path / "s.db"), gmail_address="", gmail_app_password="", gmail_configured=False)
    with pytest.raises(secret_store.SecretError):
        secret_store.add_more_account(s, "b@gmail.com", PW, now=NOW)  # the first account comes first
    secret_store.save_many(s, {"gmail_address": "a@gmail.com", "gmail_app_password": PW}, now=NOW)
    s.gmail_configured = True
    secret_store.add_more_account(s, "b@gmail.com", PW, now=NOW)
    with pytest.raises(secret_store.SecretError):
        secret_store.add_more_account(s, "a@gmail.com", PW, now=NOW)
    assert [a for a, _ in secret_store.mail_accounts(s)] == ["a@gmail.com", "b@gmail.com"]
    assert secret_store.more_account_addresses(s) == ["b@gmail.com"]
    assert secret_store.remove_more_account(s, "b@gmail.com", now=NOW) and secret_store.mail_accounts(s) == [
        ("a@gmail.com", PW)]


class _Imap:
    def __init__(self, hits=(b"42",)):
        self.hits, self.calls = hits, []

    def login(self, u, p):
        self.calls.append("login")

    def list(self, *a):
        return "OK", [b'(\\HasNoChildren \\All) "/" "[Gmail]/All Mail"']

    def select(self, box, readonly=True):
        self.calls.append(("select", readonly))
        return "OK", [b"1"]

    def uid(self, cmd, *args):
        self.calls.append((cmd, args))
        if cmd == "SEARCH":
            return "OK", [b" ".join(self.hits)]
        return "OK", [b""]

    def logout(self):
        self.calls.append("logout")


def test_archive_only_takes_the_inbox_label_off_one_exact_mail():
    from secretary.collectors import gmail

    imap = _Imap()
    ok, msg = gmail.archive_message("a@gmail.com", PW, "<abc@polyu.edu.hk>", imap_factory=lambda h: imap)
    assert ok and "nothing was deleted" in msg
    store = [c for c in imap.calls if isinstance(c, tuple) and c[0] == "STORE"]
    assert store == [("STORE", (b"42", "-X-GM-LABELS", "(\\Inbox)"))]
    assert not any(isinstance(c, tuple) and c[0] in ("COPY", "MOVE", "EXPUNGE") for c in imap.calls)
    two = _Imap(hits=(b"1", b"2"))
    ok, msg = gmail.archive_message("a@gmail.com", PW, "<abc@polyu.edu.hk>", imap_factory=lambda h: two)
    assert not ok and not any(isinstance(c, tuple) and c[0] == "STORE" for c in two.calls)


def test_archive_by_chat_is_a_card_for_gmail_mail_only(tmp_path, monkeypatch):
    from secretary.chat.intents import ArchiveMailIntent, GeneralHelpIntent, IntentTier, tier_for_intent
    from secretary.chat.service import UnifiedChatService
    from secretary.collectors import gmail

    db = tmp_path / "s.db"
    conn = connect(db)
    src = conn.execute("INSERT INTO source (kind, name) VALUES ('outlook', 'outlook:x@polyu.edu.hk')").lastrowid
    raw = conn.execute("INSERT INTO raw_item (source_id, external_id, fetched_at, title, body_text, hash, label, meta_json) "
                       "VALUES (?, 'email_1', ?, 'Lab briefing', 'b', 'h', 'simulated', ?)",
                       (src, NOW.isoformat(), json.dumps({"message_id": "<m1@polyu.edu.hk>", "account": 0}))).lastrowid
    iid = conn.execute("INSERT INTO item (raw_item_id, type, title, evidence_quote, created_at) "
                       "VALUES (?, 'deadline', 'Lab', 'q', ?)", (raw, NOW.isoformat())).lastrowid
    conn.commit()
    conn.close()
    settings = Settings(_env_file=None, db_path=str(db), gmail_address="a@gmail.com", gmail_app_password=PW)
    svc = UnifiedChatService(db, settings, llm=None, allow_network=True)
    parsed = asyncio.run(svc.parse_intent(f"archive #{iid}")).parsed
    assert isinstance(parsed, ArchiveMailIntent) and tier_for_intent(parsed) == IntentTier.T2_APPROVAL
    target = asyncio.run(svc.resolve_t2_target(parsed))
    args = asyncio.run(svc.bind_t2_arguments(parsed, target))
    assert "nothing is deleted" in asyncio.run(svc.describe_t2_target(parsed, target))
    seen = []
    monkeypatch.setattr(gmail, "archive_message", lambda a, p, m: seen.append((a, m)) or (True, "Archived."))
    out = asyncio.run(svc.execute_approved_t2("archive_mail", target, {**args, "message_id": "<other>"}))
    assert not out["ok"] and seen == []  # the card was signed over another mail: nothing happens
    out = asyncio.run(svc.execute_approved_t2("archive_mail", target, args))
    assert out["ok"] and seen == [("a@gmail.com", "<m1@polyu.edu.hk>")]
    assert isinstance(asyncio.run(svc.parse_intent("archive #99999")).parsed, GeneralHelpIntent)


@pytest.mark.raw_client
def test_more_accounts_endpoint_needs_confirm_and_never_returns_a_password(tmp_path):
    from fastapi.testclient import TestClient

    from secretary.dashboard.app import create_dashboard_app

    settings = Settings(_env_file=None, db_path=tmp_path / "secretary.db", finance_db_path=tmp_path / "f.db",
                        data_label="simulated", gmail_address="a@gmail.com", gmail_app_password=PW)
    connect(settings.db_path).close()
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, llm=SimpleNamespace(),
                                             now_fn=lambda: NOW))
    body = {"address": "b@gmail.com", "app_password": PW}
    assert client.post("/api/mail-account/more", json=body).status_code == 403
    assert client.post("/api/mail-account/more", json=body, headers=HDR).status_code == 400  # not confirmed
    r = client.post("/api/mail-account/more", json={**body, "confirm": True}, headers=HDR)
    assert r.status_code == 200 and r.json()["more"] == ["b@gmail.com"] and PW not in r.text
    assert client.get("/api/mail-account").json()["guide_url"].startswith("https://myaccount.google.com/")
    r = client.post("/api/mail-account/more", json={"address": "b@gmail.com", "remove": True, "confirm": True},
                    headers=HDR)
    assert r.json()["more"] == []
