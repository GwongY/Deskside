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

from secretary.chat import service as service_mod
from secretary.chat.intents import (RunPortalGoalIntent, SignInHandbackIntent, detect_explicit_t3_request,
                                    detect_signin_handback, tier_for_intent)
from secretary.chat.service import SIGNIN_TTL_S, UnifiedChatService
from secretary.collectors.portal.agent_loop import GoalRunResult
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
    svc = UnifiedChatService(db, Settings(_env_file=None, db_path=str(db)), llm=None, allow_network=True)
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

    monkeypatch.setattr(service_mod, "connect_cdp", fake_cdp)
    monkeypatch.setattr(service_mod, "PlaywrightBrowserSurface", lambda page, **kw: type("S", (), {"goto": lambda s, u: page.goto(u)})())
    monkeypatch.setattr(svc, "_drive_portal", drive)
    monkeypatch.setattr(svc, "_portal_hosts", lambda conn, now: (HOST,))
    return svc, ctx, runs


def _ask(svc, text):
    env = asyncio.run(svc.parse_intent(text))
    return env.parsed, asyncio.run(svc.execute_safe_intent(env.parsed))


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
    monkeypatch.setattr("secretary.chrome_launcher.launch", lambda s, tcp_probe: (0, "already running"))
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
    monkeypatch.setattr("secretary.chrome_launcher.launch", lambda s, tcp_probe: (0, "Started the agent Chrome."))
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
    monkeypatch.setattr("secretary.chrome_launcher.launch", lambda s, tcp_probe: (1, "Chrome was not found."))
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
    html = (Path(service_mod.__file__).parents[1] / "dashboard" / "static" / "index.html").read_text(encoding="utf-8")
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
    monkeypatch.setattr("secretary.chrome_launcher.launch", lambda s, tcp_probe: (0, "running"))
    assert svc.open_signin(res.card_payload["id"])["ok"] and ctx.pages[-1].front
    _parsed, res = _ask(svc, "done")
    assert "I did not press anything" in res.summary_text and svc.pending_signin() is None
