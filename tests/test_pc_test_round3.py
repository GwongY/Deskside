"""Bosco's third PC test (Dec 20, after PR #18): a false phishing alarm on PolyU bulk mail, the router jumping to
the portfolio or an opportunity, a test that reached his live Agent Chrome, nav links that still asked, a browse
that ended with "Done" and no answer, one test split into four deadlines, alerts dropped into a DM conversation,
the model server gone after a restart, Canvas "unknown", no Start button for the bot, the wrong reply language
and a hard-to-read timetable."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from secretary.chat.intents import GeneralHelpIntent, RunPortalGoalIntent
from secretary.chat.service import (FlatIntentCall, UnifiedChatService, _page_end_lines, _page_end_summary,
                                    _portal_findings, _table_preview)
from secretary.config import Settings
from secretary.domain import ItemRow
from secretary.store import repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 20, 18, 0, tzinfo=HKT)
HDR = {"X-Secretary-Request": "1"}


class RouteLLM:
    """The small router model picks `intent` for every message (and answers small talk with `reply`)."""

    def __init__(self, intent="general_help", reply="Hey! How can I help?", lang="en", **fields):
        self.intent, self.reply, self.lang, self.fields = intent, reply, lang, fields

    def complete_json(self, *, system, user, schema, step, private=True, max_tokens=2000):
        if schema is FlatIntentCall:
            return FlatIntentCall(intent=self.intent, reply_language=self.lang, **self.fields)
        return schema(reply=self.reply)


def _svc(tmp_path, llm=None):
    db = tmp_path / "s.db"
    conn = connect(db)
    repo.ensure_default_sites(conn, now=NOW)
    conn.close()
    return UnifiedChatService(db, Settings(_env_file=None, db_path=str(db)), llm=llm, allow_network=True)


def _route(svc, text, via="chat"):
    return asyncio.run(svc.parse_intent(text, via=via)).parsed


# ---------------------------------------------------------------- 1. PolyU bulk mail is not phishing

def test_polyu_bulk_mail_redirect_is_not_phishing():
    from secretary.safety import phishing as p

    meta = {"links": [{"text": "sllo.info@polyu.edu.hk", "host": "t.edm.polyu.edu.hk", "scheme": "https"},
                      {"text": "Register: www.polyu.edu.hk/sllo", "host": "t.edm.polyu.edu.hk", "scheme": "https"}]}
    assert p.assess_message("SLLO <sllo.info@polyu.edu.hk>", "Service-Learning briefing",
                            "Register via the link. Contact sllo.info@polyu.edu.hk", meta) == []
    assert p.text_domains("write to sllo.info@polyu.edu.hk") == []  # an email address names no site
    # the real attack is still caught: the text shows PolyU, the link goes to a look-alike
    bad = {"links": [{"text": "www.polyu.edu.hk", "host": "polyu-login.co", "scheme": "https"}]}
    codes = [w.code for w in p.assess_message("IT <it@polyu.edu.hk>", "verify", "log in now", bad)]
    assert "lookalike_link" in codes and "link_mismatch" in codes


def test_discord_warning_shows_addresses_without_brackets_or_backslashes():
    from secretary.bot import messages

    out = messages._plain_defanged("SLLO <sllo.info@polyu.edu.hk>. See https://evil.co/x *bold* @everyone")
    assert "`sllo.info@polyu.edu.hk`" in out and "[.]" not in out and "\\." not in out
    assert "hxxps://`evil.co`/x" in out and "https://" not in out and "\\*bold\\*" in out
    assert "@\u200beveryone" in out


# ---------------------------------------------------------------- 2. routing: no jump to portfolio or opportunities

def test_model_cannot_route_a_browse_task_to_the_portfolio(tmp_path):
    svc = _svc(tmp_path, RouteLLM(intent="show_profile", profile_kind="portfolio"))
    parsed = _route(svc, "list my courses please")
    assert parsed.intent != "show_profile"
    assert _route(svc, "show my portfolio").intent == "show_profile"  # asked in words: still works
    url_task = _route(svc, "open https://learn.polyu.edu.hk/ultra/course and list my courses", via="discord_dm")
    assert isinstance(url_task, RunPortalGoalIntent)  # Discord and the dashboard share this router


def test_model_cannot_route_a_course_search_to_an_opportunity(tmp_path):
    from secretary import site_admin

    svc = _svc(tmp_path, RouteLLM(intent="mark_interested"))
    text = "I'm interested in AI and data science, find a suitable course on eStudent and add it to my cart"
    first = _route(svc, text)
    assert isinstance(first, GeneralHelpIntent) and "add my PolyU eStudent" in first.clarification_prompt
    conn = connect(svc.db_path)
    try:
        repo.add_site(conn, site_admin.plan_add(conn, name=None, url=None, preset_code="PolyU-eStudent"), now=NOW)
    finally:
        conn.close()
    parsed = _route(svc, text)
    assert isinstance(parsed, RunPortalGoalIntent) and "www38.polyu.edu.hk" in parsed.url
    assert "data science" in parsed.goal
    assert _route(svc, "I'm interested in the hackathon #3").intent == "mark_interested"  # its own words
    assert not isinstance(_route(svc, "show my deadlines on Canvas"), RunPortalGoalIntent)  # read from mail


# ---------------------------------------------------------------- 3. tests never reach a live Agent Chrome

def test_tests_never_touch_a_live_agent_chrome():
    from secretary.collectors import cdp

    with pytest.raises(cdp.CDPConnectionError):
        cdp.open_tabs("http://127.0.0.1:9333")
    with pytest.raises(cdp.CDPConnectionError):
        with cdp.connect_cdp("http://127.0.0.1:9333"):
            pass


# ---------------------------------------------------------------- 4. nav links on Blackboard and Canvas are reads

def test_courses_and_dashboard_buttons_are_reads():
    from secretary.collectors.portal.agent_actions import classify_control

    for label in ("Courses", "All courses", "Dashboard", "Calendar", "Modules", "Assignments"):
        assert classify_control(kind="button", label=label)[0] == "T0", label
    assert classify_control(kind="button", label="Submit assignment")[0] != "T0"
    assert classify_control(kind="button", label="Add to cart")[0] != "T0"


class _Req:
    def __init__(self, method, url, nav=False, kind="xhr"):
        self.method, self.url, self._nav, self.resource_type = method, url, nav, kind

    def is_navigation_request(self):
        return self._nav


class _Route:
    def __init__(self, log):
        self.log = log

    def continue_(self):
        self.log.append("continue")

    def abort(self):
        self.log.append("abort")


class _LinkPage:
    """Canvas-like: opening the All courses link loads a page that reads its data with POST calls."""

    def __init__(self, posts):
        self.url = "https://canvas.polyu.edu.hk/"
        self.posts, self.log, self.handler = posts, [], None

    def route(self, pattern, handler):
        self.handler = handler

    def on(self, *a):
        pass

    def content(self):
        return '<nav><a href="https://canvas.polyu.edu.hk/courses">All courses</a></nav><h1>Dashboard</h1>'

    def goto(self, url, **k):
        for req in self.posts:
            self.handler(_Route(self.log), req)
        self.url = url

    def wait_for_load_state(self, *a):
        pass

    def wait_for_timeout(self, *a):
        pass


def test_opening_a_nav_link_lets_the_app_read_and_drops_offsite_posts():
    from secretary.collectors.portal.agent_actions import WriteNeedsApproval
    from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface

    host = "canvas.polyu.edu.hk"
    page = _LinkPage([_Req("POST", f"https://{host}/api/graphql"),
                      _Req("POST", "https://telemetry.example.net/collect", kind="fetch")])
    surf = PlaywrightBrowserSurface(page, allowed_hosts=(host,))
    link = next(c for c in surf.observe().controls if c.label == "All courses")
    surf.click(link)  # no card: the page reading its own data; the off-site post dropped, never sent
    assert page.log == ["continue", "abort"] and "offsite_background_post" in surf.blocked
    form = _LinkPage([_Req("POST", f"https://{host}/courses/enroll", nav=True, kind="document")])
    surf2 = PlaywrightBrowserSurface(form, allowed_hosts=(host,))
    with pytest.raises(WriteNeedsApproval):  # a form post still waits for a card
        surf2.click(next(c for c in surf2.observe().controls if c.label == "All courses"))


# ---------------------------------------------------------------- 5. a browse ends with an answer, not "Done"

def test_recommend_goal_names_matching_subjects_from_the_last_page():
    text = ("Subject Search results\nCOMP1011 Programming Fundamentals\nAMA2104 Probability and Engineering Statistics\n"
            "COMP2411 Database Systems for Data Science\nCOMP3511 Artificial Intelligence Concepts\n")
    end = _page_end_summary("Subject Search", text, "I'm interested in AI and data science, recommend a course")
    out = "\n".join(_page_end_lines(end, zh=False))
    assert "COMP3511 Artificial Intelligence Concepts" in out and "COMP2411" in out
    assert out.index("COMP3511") < out.index("Programming") if "Programming" in out else True
    assert "waits for your OK" in out
    empty = _page_end_summary("eStudent Home", "Welcome. Announcements.", "recommend a course to add")
    assert "found no list of subjects" in _portal_findings({"page_end": empty}, zh=False)


def test_a_run_with_nothing_read_looks_at_the_last_page(tmp_path):
    from secretary.chat import service as svc_mod
    from secretary.collectors.portal.agent_loop import GoalRunResult

    svc = _svc(tmp_path)
    svc._vision_ready = lambda: False
    page = SimpleNamespace(screenshot=lambda **k: b"")
    surface = SimpleNamespace(signin_seen=False, observe=lambda: SimpleNamespace(
        title="Subject Search", text="COMP3511 Artificial Intelligence Concepts"))
    orig = svc_mod.run_hybrid_goal
    svc_mod.run_hybrid_goal = lambda *a, **k: GoalRunResult(status="done", goal="g", steps=[{}, {}, {}])
    try:
        res = svc._drive_portal(page, surface, "recommend an AI course", ("www38.polyu.edu.hk",))
    finally:
        svc_mod.run_hybrid_goal = orig
    reply = svc_mod._portal_reply(res, zh=False, card=False)
    assert "Done (3 steps)." in reply and "COMP3511" in reply


# ---------------------------------------------------------------- 6. one test, not four deadlines

def test_rules_for_one_test_fold_into_one_item():
    from secretary.pipeline.extract import merge_rule_items

    due = NOW + timedelta(days=2)
    items = [ItemRow(type="deadline", title=t, evidence_quote="q", due_at=due, course="HSS2011")
             for t in ("Closed-book test", "Rules Compliance", "Bring Required ID", "No Electronic Devices",
                       "Secure Written Materials")]
    kept, merged = merge_rule_items(items)
    assert [k.title for k in kept] == ["Closed-book test"] and merged == 4
    only_rules = items[1:]
    kept, merged = merge_rule_items(only_rules)
    assert len(kept) == 1 and merged == 3 and "Bring Required ID" in kept[0].title
    # two real deadlines at the same time are both kept
    two = [ItemRow(type="deadline", title="Lab report", evidence_quote="q", due_at=due),
           ItemRow(type="deadline", title="Essay", evidence_quote="q", due_at=due)]
    assert merge_rule_items(two) == (two, 0)


# ---------------------------------------------------------------- 7. alerts wait while the owner is chatting

def test_alert_buttons_are_one_row_and_wait_while_the_owner_chats(tmp_path, monkeypatch):
    from secretary.bot import discord_bot
    from secretary.bot.buttons import item_view

    view = item_view([1, 2, 3, 4, 5, 6], compact=True)
    assert len(view.children) == 5 and all(c.custom_id.startswith("sec:done:") for c in view.children)
    assert len(item_view([7], compact=True).children) == 4  # one item keeps its full row

    settings = Settings(_env_file=None, db_path=str(tmp_path / "s.db"), discord_owner_id=42)
    connect(settings.db_path).close()
    monkeypatch.setattr(discord_bot, "collect_all", lambda *a, **k: {})
    bot = discord_bot.SecretaryBot(settings, SimpleNamespace(), now_fn=lambda: NOW)
    built = []
    monkeypatch.setattr(discord_bot.commands, "urgent_alert_text", lambda *a, **k: built.append(1) or [])
    bot._last_owner_message = __import__("time").monotonic()
    asyncio.run(bot._collect_tick())
    assert built == []  # held: nothing built, nothing marked
    bot._last_owner_message = None
    asyncio.run(bot._collect_tick())
    assert built == [1]


# ---------------------------------------------------------------- 8. the model server comes back after a restart

def test_model_server_restarts_unless_stopped(tmp_path):
    from secretary.llm import server

    s = SimpleNamespace(db_path=str(tmp_path / "s.db"), llm_base_url="http://127.0.0.1:8091/v1",
                        vision_base_url="http://127.0.0.1:8092/v1", llama_server_bin="", llm_model_file="")
    started = []
    assert server.resume_after_restart(s, alive=lambda p: False, probe=lambda u: {"up": False},
                                       popen=lambda *a, **k: started.append(a)) == []  # never started here
    (tmp_path / server.STATE_NAME).write_text(json.dumps({"pid": 99, "experts": True}))
    calls = []
    orig = server.start
    server.start = lambda settings, **k: calls.append(k["experts"]) or (0, "ok")
    try:
        assert server.resume_after_restart(s, alive=lambda p: False, probe=lambda u: {"up": False}) == ["model"]
        assert calls == [True]  # the same way it was started
        assert server.resume_after_restart(s, alive=lambda p: True, probe=lambda u: {"up": True}) == []
    finally:
        server.start = orig


# ---------------------------------------------------------------- 9. Canvas reads as signed in

def test_canvas_dashboard_reads_as_signed_in():
    from secretary.collectors import cdp

    html = ('<header><a id="global_nav_profile_link" href="/profile">Account</a></header>'
            '<script>ENV = {"current_user_id":"123"}</script><h1>Dashboard</h1>')
    assert cdp.page_signin_verdict("https://canvas.polyu.edu.hk/", "Dashboard", html) == "signed_in"
    assert cdp.page_signin_verdict("https://canvas.polyu.edu.hk/x", "Page", "<h1>Hello</h1>") == "unknown"


# ---------------------------------------------------------------- 10. Start and stop the Discord bot in Settings

def test_discord_bot_start_and_stop_without_a_command(tmp_path):
    from secretary.bot import process

    s = SimpleNamespace(db_path=str(tmp_path / "s.db"), discord_bot_token="")
    st = process.status(s, alive=lambda p: False, lock_held=lambda x: False)
    assert not st["running"] and not st["can_start"] and "token" in st["message"]
    s.discord_bot_token = "x"
    got = []
    code, msg = process.start(s, popen=lambda args, **k: got.append((args, k)) or SimpleNamespace(pid=4321),
                              alive=lambda p: False, lock_held=lambda x: False, python="/usr/bin/python3")
    assert code == 0 and got[0][0][1:] == ["-m", "secretary", "bot"]
    assert "creationflags" in got[0][1] or got[0][1].get("start_new_session") is True
    st = process.status(s, alive=lambda p: p == 4321, lock_held=lambda x: True)
    assert st["running"] and st["started_here"]
    killed = []
    code, msg = process.stop(s, alive=lambda p: False if killed else p == 4321, kill=killed.append,
                             lock_held=lambda x: False, sleep=lambda t: None)
    assert code == 0 and killed == [4321]
    # a bot started in a terminal is left alone
    code, msg = process.stop(s, alive=lambda p: False, lock_held=lambda x: True)
    assert code == 1 and "not started from the dashboard" in msg


@pytest.mark.raw_client
def test_discord_bot_endpoints_and_settings_card(tmp_path):
    from fastapi.testclient import TestClient

    from secretary.bot import process
    from secretary.dashboard.app import create_dashboard_app

    settings = Settings(_env_file=None, db_path=tmp_path / "secretary.db", finance_db_path=tmp_path / "f.db",
                        data_label="simulated")
    connect(settings.db_path).close()
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW))
    d = client.get("/api/discord-bot").json()
    assert "running" in d and d["can_start"] is False  # no token in this test
    assert client.post("/api/discord-bot/start", json={}).status_code == 403  # cross-site guard
    assert client.post("/api/discord-bot/start", json={}, headers=HDR).status_code == 409
    html = (Path(__file__).resolve().parent.parent / "secretary" / "dashboard" / "static" / "index.html").read_text(
        encoding="utf-8")
    assert "function loadDiscordBot" in html and "loadDiscordBot(host)" in html
    assert "does not share your everyday Chrome" in html  # Agent Chrome keeps its own saved sign-ins
    assert process.STATE_NAME == "discord-bot.json"
    from secretary.chat.intents import detect_settings_guide

    assert detect_settings_guide("how do I start the discord bot?").section == "Discord bot"


# ---------------------------------------------------------------- 11. the reply follows the owner's language

def test_english_hi_gets_english(tmp_path):
    from secretary.chat import smalltalk

    svc = _svc(tmp_path, RouteLLM(reply="你好！有咩可以幫你？", lang="zh-HK"))
    parsed = _route(svc, "Hi")
    assert parsed.reply_language == "en" and parsed.clarification_prompt == smalltalk.GREETING_EN
    svc2 = _svc(tmp_path / "b", RouteLLM(reply="Hello! How can I help?", lang="en"))
    (tmp_path / "b").mkdir(exist_ok=True)
    parsed2 = _route(_svc(tmp_path / "b", RouteLLM(reply="Hello! How can I help?")), "你好")
    assert parsed2.reply_language == "zh-HK" and parsed2.clarification_prompt == smalltalk.GREETING_ZH
    del svc2


# ---------------------------------------------------------------- 12. a timetable reads class by class

def test_timetable_preview_is_one_class_per_line():
    rows = [{"Subject Code": "Day", "Subject Title": "Time", "Class": "Venue"},
            {"Subject Code": "HTI1710", "Subject Title": "Intro Medical Radiation", "Class": "Lecture",
             "Day": "Mon", "Time": "08:30-10:20", "Venue": "Y303"},
            {"Subject Code": "", "Subject Title": "", "Class": "Tutorial", "Day": "Wed", "Time": "14:30-15:20",
             "Venue": "QT404"}]
    assert _table_preview(rows) == ["HTI1710 | Lecture | Mon | 08:30-10:20 | Y303",
                                    "HTI1710 | Tutorial | Wed | 14:30-15:20 | QT404"]
    assert _table_preview([{"Name": "A", "Score": "90"}]) == ["A | 90"]
