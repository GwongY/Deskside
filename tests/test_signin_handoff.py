"""Sign-in as normal use (Bosco, Dec 20): when a site needs the owner to sign in, the agent pauses with a sign-in
card (dashboard and Discord). The card brings the sign-in page up in Agent Chrome, the owner signs in by hand (the
agent never types a password or a code), then hands back with "done" / "I've signed in"; the agent checks before
it carries on with the same task. Cancel, expiry and "still signed out" are handled. Offline: fake Chrome."""
from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from fake_router import SimRouterLLM
from secretary.dashboard.page import page_html
from chat_patch import patch_chat
from secretary.chat import service as service_mod, service_portal
from secretary.chat.intents import (RunPortalGoalIntent, SignInHandbackIntent, detect_explicit_t3_request,
                                    detect_signin_handback, tier_for_intent)
from secretary.chat.service import SIGNIN_TTL_S, UnifiedChatService
from secretary.agent_loop.site_goal import GoalRunResult
from secretary.config import Settings
from secretary.store import repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
HOST = "learn.polyu.edu.hk"
LOGIN = "https://login.microsoftonline.com/common/oauth2/authorize"


class _Page:
    def __init__(self, url="about:blank", title=""):
        self.url, self.title_text, self.front, self.closed = url, title, False, False

    def route(self, *a): pass
    def on(self, *a): pass
    def goto(self, url, wait_until=None, timeout=None): self.url = url
    def content(self): return ""
    def screenshot(self, type="png"): return b""
    def bring_to_front(self): self.front = True
    def close(self): self.closed = True


class _Ctx:
    def __init__(self):
        self.pages: list[_Page] = []

    def new_page(self):
        p = _Page()
        self.pages.append(p)
        return p


class _Browser:
    def __init__(self, ctx):
        self.contexts = [ctx]


def _svc(tmp_path, monkeypatch, outcomes):
    db = tmp_path / "s.db"
    conn = connect(db)
    repo.ensure_default_sites(conn, now=datetime(2026, 12, 20, 18, 0, tzinfo=HKT))
    conn.close()
    svc = UnifiedChatService(db, Settings(_env_file=None, db_path=str(db)), llm=SimRouterLLM(), allow_network=True)
    ctx = _Ctx()

    @contextlib.contextmanager
    def fake_cdp(_url):
        yield _Browser(ctx)

    runs = []

    def drive(page, surface, goal, allowed_hosts, max_steps=12):
        runs.append(goal)
        status = outcomes.pop(0)
        if status == "signed_out":
            page.url = LOGIN
        return GoalRunResult(status=status, goal=goal, answer="", steps=[{"n": 1}])

    patch_chat(monkeypatch, "connect_cdp", fake_cdp)
    patch_chat(monkeypatch, "PlaywrightBrowserSurface", lambda page, **kw: type("S", (), {"goto": lambda s, u: page.goto(u)})())
    monkeypatch.setattr(svc, "_drive_portal", drive)
    monkeypatch.setattr(svc, "_portal_hosts", lambda conn, now: (HOST,))
    return svc, ctx, runs


def _ask(svc, text):
    env = asyncio.run(svc.parse_intent(text))
    return env.parsed, asyncio.run(svc.execute_safe_intent(env.parsed))


def test_closed_browser_yes_opens_only_and_done_retries_original_goal(tmp_path, monkeypatch):
    svc, ctx, runs = _svc(tmp_path, monkeypatch, ["done"])
    working = service_portal.connect_cdp

    def closed(_url):
        raise service_mod.CDPConnectionError("offline")

    patch_chat(monkeypatch, "connect_cdp", closed)
    parsed, result = _ask(svc, f"open https://{HOST}/ultra/course and list my courses")
    assert result.card_payload["kind"] == "browser"
    assert "yes" in result.summary_text and not runs
    _, retry = _ask(svc, "done")
    assert retry.card_payload["kind"] == "browser" and "signed out" not in retry.summary_text
    patch_chat(monkeypatch, "connect_cdp", working)
    monkeypatch.setattr(svc, "_start_agent_chrome", lambda: (0, "started"))
    opened, _ = _ask(svc, "yes")
    assert opened.action == "open" and ctx.pages[-1].front and not runs
    _ask(svc, "done")
    assert runs == [parsed.goal] and svc.pending_signin() is None


def test_words_for_the_handoff():
    assert detect_signin_handback("I've signed in").action == "done"
    assert detect_signin_handback("登入咗").action == "done"
    assert detect_signin_handback("open sign in for Blackboard").site == "Blackboard"
    assert detect_signin_handback("cancel sign in").action == "cancel"
    assert detect_signin_handback("done").bare and detect_signin_handback("cancel").bare
    assert detect_signin_handback("done #12") is None
    assert tier_for_intent(SignInHandbackIntent()).name.startswith("T0")
    # asking the agent to sign in is still T3, and the refusal says how to do it yourself
    t3 = detect_explicit_t3_request("sign in to blackboard for me")
    assert t3 is not None and "open sign in for" in t3.parsed.safe_t2_alternative


def test_signed_out_pauses_with_a_card_then_done_carries_on(tmp_path, monkeypatch):
    svc, ctx, runs = _svc(tmp_path, monkeypatch, ["signed_out", "done"])
    parsed, res = _ask(svc, f"open https://{HOST}/ultra/course and list my courses")
    assert isinstance(parsed, RunPortalGoalIntent)
    assert res.card_tool_name == "render_signin_card"
    card = res.card_payload
    assert card["site"] and "never type passwords" in card["message"] and card["done_text"] == "I've signed in"
    assert "reply \"done\"" in res.summary_text  # the Discord words
    tab = ctx.pages[-1]
    assert tab.url == LOGIN and not tab.closed  # the sign-in tab stays open for the owner

    # "Open sign-in page": brings that same tab to the front (Agent Chrome already running)
    monkeypatch.setattr(svc, "_start_agent_chrome", lambda: (0, "already running"))
    out = svc.open_signin(card["id"])
    assert out["ok"] and tab.front and len(ctx.pages) == 1

    # the owner signs in by hand, then hands back: the same task runs again and finishes
    parsed, res = _ask(svc, "I've signed in")
    assert isinstance(parsed, SignInHandbackIntent)
    assert "you're signed in" in res.summary_text and "Done" in res.summary_text
    assert len(runs) == 2 and runs[0] == runs[1] and svc.pending_signin() is None


def test_still_signed_out_after_handback_offers_the_card_again(tmp_path, monkeypatch):
    svc, ctx, runs = _svc(tmp_path, monkeypatch, ["signed_out", "signed_out"])
    _ask(svc, f"open https://{HOST}/ultra/course and list my courses")
    parsed, res = _ask(svc, "done")  # bare "done" counts while a sign-in waits
    assert isinstance(parsed, SignInHandbackIntent)
    assert res.card_tool_name == "render_signin_card" and "still look signed out" in res.summary_text
    assert svc.pending_signin() is not None


def test_cancel_and_expiry(tmp_path, monkeypatch):
    svc, ctx, runs = _svc(tmp_path, monkeypatch, ["signed_out"])
    _ask(svc, f"open https://{HOST}/ultra/course and list my courses")
    _parsed, res = _ask(svc, "cancel sign in")
    assert "Cancelled" in res.summary_text and svc.pending_signin() is None
    # with nothing waiting, a bare "done" is not taken as a hand-back
    parsed, _res = _ask(svc, "done")
    assert not isinstance(parsed, SignInHandbackIntent)
    _parsed, res = _ask(svc, "I've signed in")
    assert "No sign-in is waiting" in res.summary_text

    (tmp_path / "b").mkdir()
    svc2, _ctx, _runs = _svc(tmp_path / "b", monkeypatch, ["signed_out"])
    _ask(svc2, f"open https://{HOST}/ultra/course and list my courses")
    real_now = svc2._now
    monkeypatch.setattr(svc2, "_now", lambda: real_now() + timedelta(seconds=SIGNIN_TTL_S + 5))
    _parsed, res = _ask(svc2, "I've signed in")
    assert "15 minutes" in res.summary_text and len(_runs) == 1  # nothing ran again


def test_open_sign_in_for_a_named_site_without_a_task(tmp_path, monkeypatch):
    svc, ctx, runs = _svc(tmp_path, monkeypatch, [])
    monkeypatch.setattr(svc, "_start_agent_chrome", lambda: (0, "Started the agent Chrome."))
    parsed, res = _ask(svc, "open sign in for Blackboard")
    assert isinstance(parsed, SignInHandbackIntent) and res.card_tool_name == "render_signin_card"
    assert ctx.pages and ctx.pages[-1].url.startswith("https://") and ctx.pages[-1].front
    # hand-back with no task: checked from the open tabs
    from secretary.collectors import cdp
    tab = {"url": f"https://{HOST}/ultra/stream", "title": "Activity"}
    monkeypatch.setattr(cdp, "open_tabs", lambda url: [tab])
    monkeypatch.setattr(cdp, "tabs_with_pages", lambda url, hosts: [dict(tab, html="<h1>Activity</h1>")])
    _parsed, res = _ask(svc, "done")
    assert "can't tell yet" in res.summary_text  # no Sign out on the page: not claimed as signed in
    monkeypatch.setattr(cdp, "tabs_with_pages",
                        lambda url, hosts: [dict(tab, html='<h1>Activity</h1><a href="/logout">Sign out</a>')])
    _parsed, res = _ask(svc, "done")
    assert "Checked: you're signed in to" in res.summary_text
    _parsed, res = _ask(svc, "open sign in for Nowhere")
    assert res.card_tool_name != "render_signin_card"


def test_handback_without_chrome_says_so(tmp_path, monkeypatch):
    svc, ctx, runs = _svc(tmp_path, monkeypatch, [])
    monkeypatch.setattr(svc, "_start_agent_chrome", lambda: (1, "Chrome was not found."))
    _parsed, res = _ask(svc, "open sign in for Blackboard")
    assert "Chrome was not found" in res.card_payload["message"]
    from secretary.collectors import cdp

    def down(url):
        raise cdp.CDPConnectionError("x")
    monkeypatch.setattr(cdp, "open_tabs", down)
    _parsed, res = _ask(svc, "I've signed in")
    assert "Agent Chrome is not open" in res.summary_text and res.card_tool_name == "render_signin_card"


def test_signin_open_endpoint_and_card_in_page(tmp_path, monkeypatch):
    from pathlib import Path

    from fastapi.testclient import TestClient

    from secretary.dashboard.app import create_dashboard_app

    settings = Settings(_env_file=None, db_path=tmp_path / "d.db", data_label="simulated")
    connect(settings.db_path).close()
    app = create_dashboard_app(settings.db_path, settings=settings)
    client = TestClient(app)
    assert client.post("/api/signin/zz/open", json={}).status_code == 404
    r = client.post("/api/signin/0123456789ab/open", json={})
    assert r.status_code == 409 and "expired" in r.json()["detail"]
    html = page_html()
    assert "render_signin_card: signinCard" in html and "/api/signin/" in html


def test_discord_gets_buttons_for_the_signin_card():
    from secretary.bot.natural import SignInView
    assert {"on_open", "on_done", "on_cancel"} <= set(dir(SignInView))


def test_login_dm_says_how_to_hand_back(tmp_path):
    from secretary.bot.commands import login_alert_texts

    conn = connect(tmp_path / "x.db")
    try:
        texts = login_alert_texts(conn, {"needs_login": ["canvas"], "chrome_closed": True},
                                  now=datetime(2026, 12, 20, 18, 0, tzinfo=HKT))
    finally:
        conn.close()
    assert any("open sign in for Canvas" in t and "`done`" in t for t in texts)
    assert not any("secretary chrome" in t for t in texts)


def test_a_blocked_step_is_handed_to_the_owner_not_done(tmp_path, monkeypatch):
    """Confirm Registration stays T3: the agent never presses it, but the owner gets the page and a hand-back."""
    svc, ctx, runs = _svc(tmp_path, monkeypatch, [])

    def drive(page, surface, goal, allowed_hosts, max_steps=12):
        page.url = f"https://{HOST}/cart"
        return GoalRunResult(status="blocked", goal=goal, steps=[{"n": 1}], reason="T3: Confirm Registration")
    monkeypatch.setattr(svc, "_drive_portal", drive)
    _parsed, res = _ask(svc, f"open https://{HOST}/cart and register for COMP1001")
    assert res.card_tool_name == "render_signin_card" and res.card_payload["kind"] == "your_step"
    assert "Confirming the registration" in res.card_payload["message"] and "I never do it for you" in res.card_payload["message"]
    assert not ctx.pages[-1].closed  # the page stays open for the owner
    monkeypatch.setattr(svc, "_start_agent_chrome", lambda: (0, "running"))
    assert svc.open_signin(res.card_payload["id"])["ok"] and ctx.pages[-1].front
    _parsed, res = _ask(svc, "done")
    assert "I did not press anything" in res.summary_text and svc.pending_signin() is None


def test_outlook_web_signed_in_verdict_and_login_page():
    from secretary.collectors import cdp

    assert cdp.page_signin_verdict(
        "https://outlook.cloud.microsoft/mail/sentitems",
        "Sent Items - Student - Outlook",
        '<div id="ReadingPaneContainerId"></div><div role="option" data-convid="abc"></div>'
        '<button aria-label="New mail">New mail</button>',
    ) == "signed_in"
    assert cdp.page_signin_verdict(
        "https://login.microsoftonline.com/common/oauth2/authorize",
        "Sign in",
        '<input type="password">',
    ) == "signed_out"
    assert cdp._valid_account_email("olk-reportdialogstringsinformation-tai-man.chan@connect.polyu.hk") is False
    assert cdp._valid_account_email("26012345d@connect.polyu.hk") is True


def test_close_stuck_blank_tabs_only_closes_zombie_http_pages():
    import httpx
    from secretary.collectors import cdp

    closed_paths = []
    targets = [
        {"id": "ZOMBIE1", "type": "page", "title": "about:blank", "url": "https://outlook.office.com/mail/"},
        {"id": "ZOMBIE2", "type": "page", "title": "about:blank", "url": "http://example.edu/portal"},
        {"id": "LOADED", "type": "page", "title": "Drafts - Student - Outlook", "url": "https://outlook.cloud.microsoft/mail/drafts"},
        {"id": "NEWTAB", "type": "page", "title": "about:blank", "url": "about:blank"},
        {"id": "WORKER", "type": "service_worker", "title": "about:blank", "url": "https://outlook.cloud.microsoft/sw.js"},
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/json/list":
            return httpx.Response(200, json=targets)
        if req.url.path.startswith("/json/close/"):
            closed_paths.append(req.url.path)
            return httpx.Response(200, text="Target is closing")
        return httpx.Response(404)

    n = cdp._close_stuck_blank_tabs("http://127.0.0.1:9333", transport=httpx.MockTransport(handler))
    assert n == 2
    assert closed_paths == ["/json/close/ZOMBIE1", "/json/close/ZOMBIE2"]


def test_open_signin_skips_card_when_already_signed_in(tmp_path, monkeypatch):
    from secretary.chat.intents import ShowGradesIntent
    from secretary.collectors import sites

    db = tmp_path / "s.db"
    conn = connect(db)
    p = sites.preset("Outlook")
    repo.add_site(conn, sites.new_site(
        name=p["label"], start_url=p["start_url"], kind=p["kind"],
        allowed_hosts=p["allowed_hosts"], signin_hosts=p["signin_hosts"],
    ), now=datetime(2026, 12, 23, 16, 0, tzinfo=HKT))
    conn.close()
    svc = UnifiedChatService(db, Settings(_env_file=None, db_path=str(db)), llm=None, allow_network=True)
    monkeypatch.setattr(svc, "_signin_state", lambda _p: "signed_in")
    monkeypatch.setattr(svc, "_detect_and_save_outlook_account", lambda _c: "26012345d@connect.polyu.hk")
    monkeypatch.setattr(
        svc,
        "_live_outlook_inbox_lines",
        lambda *, query_words=(), course=None, limit=8: [
            "INTRODUCTION TO AI Final quiz scores: 18/20",
            "Submission Posted: Final quiz",
        ] if any("grade" in w for w in query_words) else ["Latest notice email"],
    )

    _parsed, res = _ask(svc, "open sign in for Outlook")
    assert res.card_tool_name != "render_signin_card"
    assert "already signed in to Outlook" in res.summary_text
    assert "Latest notice email" in res.summary_text

    res_g = asyncio.run(svc.execute_safe_intent(ShowGradesIntent()))
    assert "No grades stored yet" in res_g.summary_text
    assert "Final quiz scores" not in res_g.summary_text
    assert "Want me to check" not in res_g.summary_text


def test_summarize_mail_rows_groups_and_word_boundary_filter():
    from secretary.chat.service import UnifiedChatService

    rows = [
        "INTRODUCTION TO ARTIFICIAL INTELLIGENCE AND DATA ANALYTICS Final quiz scores: INTRODUCTION TO ARTIFICIAL INTELLIGENCE AND DATA ANALYTICS 13:06 CAUTION: This email is not originated from us",
        "Unread INTRODUCTION TO ARTIFICIAL INTELLIGENCE AND DATA ANALYTICS Submission Posted: Final quiz, INTRODUCTION TO ARTIFICIAL INTELLIGENCE AND DATA ANALYTICS 12:40 CAUTION: This email is not originated from us",
        "PE Programme [SAO] Fitness Training Course - January 2027 14:06 Details and registration Sender marks this message as mandatory, thus opt-out option on receiving direct marketing",
    ]
    assert UnifiedChatService._row_matches_words("direct marketing opt-out", ("mark", "marks")) is False
    assert UnifiedChatService._row_matches_words("Final quiz scores", ("score", "scores")) is True
    summary = UnifiedChatService._summarize_mail_rows(rows[:2])
    assert summary.count("INTRODUCTION TO ARTIFICIAL INTELLIGENCE AND DATA ANALYTICS") == 1
    assert "CAUTION:" not in summary
    assert "(2 notifications)" in summary
    assert "Final quiz scores" in summary
    assert "Submission Posted: Final quiz (unread)" in summary
