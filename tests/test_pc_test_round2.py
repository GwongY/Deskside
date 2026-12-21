"""Bosco's second PC test (Dec 20, after PR #17): seven things a normal user could not do. PolyU portals by name,
a plain message when the screen-reading helper is off (and a read that finishes without it), "how do I" questions
that open the right Settings section, sites added by a name or a tab, a stricter signed-in check, Blackboard's
single-page app (nav links are reads; approvals survive a redraw), and Agent Chrome surviving a dashboard restart."""
from __future__ import annotations

import asyncio
import subprocess
import sys
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from secretary.chat.admin_intents import TAB_PRESET, CAPABILITIES_EN, detect_admin_request
from secretary.chat.intents import (AddSiteIntent, GeneralHelpIntent, RunPortalGoalIntent, SettingsGuideIntent,
                                    detect_settings_guide)
from secretary.chat.service import UnifiedChatService, _finish_read, _portal_reply
from secretary.collectors import sites as site_profiles
from secretary.collectors.portal.agent_actions import ApprovalRequest, compute_stable_signature, observe_html
from secretary.collectors.portal.agent_loop import GoalRunResult
from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface, execute_approved_action
from secretary.config import Settings
from secretary.store import repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
BB = "learn.polyu.edu.hk"


def _svc(tmp_path):
    db = tmp_path / "s.db"
    conn = connect(db)
    repo.ensure_default_sites(conn, now=datetime(2026, 12, 20, 18, 0, tzinfo=HKT))
    conn.close()
    return UnifiedChatService(db, Settings(_env_file=None, db_path=str(db)), llm=None, allow_network=True)


def _route(svc, text):
    return asyncio.run(svc.parse_intent(text)).parsed


# ---------------------------------------------------------------- 1. PolyU portals by name, and named browse tasks

def test_polyu_portals_by_name():
    assert detect_admin_request("add my PolyU eStudent").preset == "PolyU-eStudent"
    assert detect_admin_request("add my eStudent").preset == "PolyU-eStudent"
    p = site_profiles.preset("PolyU-eStudent")
    assert p["start_url"] == "https://www38.polyu.edu.hk/eStudent/" and "adfs.polyu.edu.hk" in p["signin_hosts"]
    # general for any school (Dec 21): a named school's learning site is known; with several schools and none
    # named, it asks which one instead of assuming PolyU
    assert detect_admin_request("add my HKU Moodle").preset == "HKU"
    assert detect_admin_request("add my CityU Canvas").preset == "CityU"
    which = detect_admin_request("add my Moodle")
    assert isinstance(which, GeneralHelpIntent) and "Which school" in which.clarification_prompt
    assert "PolyU" not in which.clarification_prompt
    unknown = detect_admin_request("add my library portal")
    assert isinstance(unknown, GeneralHelpIntent) and "add this tab as" in unknown.clarification_prompt
    assert site_profiles.find_portal("canvas", hosts=["canvas.cityu.edu.hk"])[0]["school"] == "CityU"
    assert site_profiles.find_portal("canvas")[0] is None and len(site_profiles.find_portal("canvas")[1]) == 3
    assert detect_admin_request("add this tab as eStudent").preset == TAB_PRESET


def test_add_polyu_estudent_shows_a_card_with_signin_hosts(tmp_path):
    from secretary import site_admin

    svc = _svc(tmp_path)
    parsed = _route(svc, "add my PolyU eStudent")
    assert isinstance(parsed, AddSiteIntent) and parsed.preset == "PolyU-eStudent"  # a card, not added yet
    conn = connect(svc.db_path)
    try:
        site = site_admin.plan_add(conn, name=None, url=None, preset_code="PolyU-eStudent")
        assert site.allowed_hosts == ("www38.polyu.edu.hk",) and site.signin_hosts
        assert repo.get_site_by_name(conn, "eStudent") is None
    finally:
        conn.close()


def test_add_this_tab_reads_the_agent_chrome_tab_and_needs_a_card(tmp_path, monkeypatch):
    from secretary.collectors import cdp

    svc = _svc(tmp_path)
    monkeypatch.setattr(cdp, "open_tabs", lambda url: [
        {"url": "https://www38.polyu.edu.hk/eStudent/home", "title": "eStudent"},
        {"url": "https://login.microsoftonline.com/x", "title": "Sign in"}])
    parsed = _route(svc, "add this tab as eStudent")
    assert isinstance(parsed, AddSiteIntent) and parsed.url == "https://www38.polyu.edu.hk/eStudent/home"
    assert parsed.name == "eStudent" and parsed.preset is None  # the address was not typed: a card, not T1

    def down(url):
        raise cdp.CDPConnectionError("x")
    monkeypatch.setattr(cdp, "open_tabs", down)
    assert "Agent Chrome is not open" in _route(svc, "add this tab as eStudent").clarification_prompt


def test_open_estudent_by_name_becomes_a_browse_task(tmp_path):
    svc = _svc(tmp_path)
    parsed = _route(svc, "open PolyU eStudent and recommend a course to add to my cart")
    assert isinstance(parsed, GeneralHelpIntent) and "add my PolyU eStudent" in parsed.clarification_prompt
    conn = connect(svc.db_path)
    try:
        from secretary import site_admin

        repo.add_site(conn, site_admin.plan_add(conn, name=None, url=None, preset_code="PolyU-eStudent"),
                      now=datetime(2026, 12, 20, 18, 0, tzinfo=HKT))
    finally:
        conn.close()
    parsed = _route(svc, "open PolyU eStudent and recommend a course to add to my cart")
    assert isinstance(parsed, RunPortalGoalIntent) and parsed.url.startswith("https://www38.polyu.edu.hk/eStudent")
    assert "recommend a course" in parsed.goal
    parsed = _route(svc, "open Blackboard and show my courses")  # a default site
    assert isinstance(parsed, RunPortalGoalIntent) and BB in parsed.url


# ---------------------------------------------------------------- 2. the screen-reading helper

def test_vision_off_is_a_plain_message_and_a_read_finishes():
    res = GoalRunResult(status="stuck", goal="show my timetable", steps=[{"n": 1}] * 3, reason="vision_off",
                        extracted={"table_rows": [{"Day": "Mon", "Time": "08:30", "Subject": "HTI17103"}] * 48})
    done = _finish_read(res, "show my timetable")
    text = _portal_reply(done, zh=False, card=False)
    assert done.status == "done" and text.startswith("I read the page data.") and "HTI17103" in text
    assert "URLError" not in text
    write = GoalRunResult(status="stuck", goal="add COMP1001 to my cart", steps=[{"n": 1}], reason="vision_off",
                          extracted={"table_rows": [{"a": "b"}]})
    assert _finish_read(write, "add COMP1001 to my cart").status == "stuck"  # a change is never "done" this way
    text = _portal_reply(write, zh=False, card=False)
    assert "screen-reading helper (vision model) is off" in text and "Settings → Model" in text
    err = GoalRunResult(status="stuck", goal="add x to cart", reason="dom=stuck; vision_fallback_error=URLError")
    assert "did not answer" in _portal_reply(err, zh=False, card=False)


def test_vision_helper_start_and_status(tmp_path):
    from secretary.llm import server as model_server

    exe, m, mm = tmp_path / "llama-server.exe", tmp_path / "fara.gguf", tmp_path / "mmproj.gguf"
    for f in (exe, m, mm):
        f.write_text("")
    s = Settings(_env_file=None, db_path=tmp_path / "d.db", llama_server_bin=str(exe))
    assert model_server.vision_status(s, probe=lambda u: {"up": False})["missing"]
    s = Settings(_env_file=None, db_path=tmp_path / "d.db", llama_server_bin=str(exe), vision_model_file=str(m),
                 vision_mmproj_file=str(mm))
    calls = []
    code, msg = model_server.start_vision(s, probe=lambda u: {"up": False},
                                          popen=lambda a, **kw: calls.append((a, kw)) or SimpleNamespace(pid=77))
    assert code == 0 and "--mmproj" in calls[0][0] and calls[0][0][calls[0][0].index("--port") + 1] == "8092"
    assert calls[0][0][calls[0][0].index("--host") + 1] == "127.0.0.1"
    st = model_server.vision_status(s, probe=lambda u: {"up": False}, alive=lambda pid: pid == 77)
    assert st["started_here"] and "starting" in st["message"]
    code, _msg = model_server.stop_vision(s, alive=lambda pid: False, probe=lambda u: {"up": False})
    assert code == 0


def test_portal_run_skips_vision_when_the_helper_is_off(tmp_path, monkeypatch):
    from secretary.chat import service as service_mod

    svc = _svc(tmp_path)
    monkeypatch.setattr(svc, "_vision_ready", lambda: False)
    seen = {}

    def hybrid(goal, **kw):
        seen["vision_fn"] = kw.get("vision_fn")
        return GoalRunResult(status="stuck", goal=goal, steps=[{"n": 1}])
    monkeypatch.setattr(service_mod, "run_hybrid_goal", hybrid)
    surface = SimpleNamespace(signin_seen=False)
    res = svc._drive_portal(SimpleNamespace(screenshot=lambda **k: b""), surface, "add x to my cart", (BB,))
    assert seen["vision_fn"] is None and "vision_off" in res.reason


# ---------------------------------------------------------------- 3. "how do I ..." opens the Settings section

def test_how_do_i_points_to_settings_not_env(tmp_path):
    g = detect_settings_guide("how do I turn on email sending?")
    assert isinstance(g, SettingsGuideIntent) and g.section == "Email sending and notes folder"
    assert detect_settings_guide("how do I set my notes folder?").section == "Email sending and notes folder"
    assert detect_settings_guide("how do I start the model?").section == "Model"
    assert detect_settings_guide("set email sending to drafts") is None  # a command, not a question
    svc = _svc(tmp_path)
    parsed = _route(svc, "how do I turn on email sending?")  # even before the settings reader answers "off"
    assert isinstance(parsed, SettingsGuideIntent)
    res = asyncio.run(svc.execute_safe_intent(parsed))
    assert res.card_tool_name == "render_settings_link" and ".env" not in res.summary_text
    assert "Settings → Email sending and notes folder" in res.summary_text and "set email sending to drafts" in res.summary_text
    from pathlib import Path
    html = (Path(__file__).parents[1] / "secretary" / "dashboard" / "static" / "index.html").read_text(encoding="utf-8")
    assert "render_settings_link" in html and "function openSettingsSection(title)" in html


# ---------------------------------------------------------------- 4. adding a site: help text matches the code

def test_help_text_says_how_adding_a_site_works():
    assert "typed is added at once" in CAPABILITIES_EN and "shows a card first" in CAPABILITIES_EN
    assert "adding a site or a host needs your approval" not in CAPABILITIES_EN


# ---------------------------------------------------------------- 6. single-page apps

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


class _SpaPage:
    """A Blackboard Ultra-like page: clicking the Courses link makes the app POST to itself to load the list."""

    def __init__(self, html, posts):
        self.url, self.html, self.posts, self.log, self.handler = f"https://{BB}/ultra/stream", html, posts, [], None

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


NAV = '<nav><a role="link" href="javascript:void(0)">Courses</a></nav><h1>Activity</h1>'


def test_spa_nav_link_posts_are_reads_but_form_posts_still_ask():
    from secretary.collectors.portal.agent_actions import WriteNeedsApproval

    page = _SpaPage(NAV, [_Req("POST", f"https://{BB}/learn/api/v1/courses/query"),
                          _Req("POST", "https://analytics.example.com/b", kind="beacon")])
    surf = PlaywrightBrowserSurface(page, allowed_hosts=(BB,))
    link = next(c for c in surf.observe().controls if c.label == "Courses")
    assert link.kind == "link" and link.tier == "T0"
    surf.click(link)  # no WriteNeedsApproval: the app reading its own data, and the beacon dropped quietly
    assert page.log == ["continue", "abort"]
    # a document (form) POST, or a POST to another host, from the same link still needs approval
    page2 = _SpaPage(NAV, [_Req("POST", f"https://{BB}/webapps/submit", nav=True, kind="document")])
    surf2 = PlaywrightBrowserSurface(page2, allowed_hosts=(BB,))
    with pytest.raises(WriteNeedsApproval):
        surf2.click(next(c for c in surf2.observe().controls if c.label == "Courses"))
    page3 = _SpaPage('<button>Refresh</button>', [_Req("POST", f"https://{BB}/learn/api/v1/x")])
    surf3 = PlaywrightBrowserSurface(page3, allowed_hosts=(BB,))
    with pytest.raises(WriteNeedsApproval):  # a button is not a nav link: its POST still asks
        surf3.click(next(c for c in surf3.observe().controls if c.label == "Refresh"))


def test_an_approval_survives_a_harmless_redraw_but_not_a_change():
    url = f"https://{BB}/ultra/courses"
    before = observe_html(url, '<p>Updated 10:01</p><button>Submit feedback</button><a href="/x?s=1">Help</a>')
    btn = next(c for c in before.controls if c.label == "Submit feedback")
    req = ApprovalRequest(url=url, snapshot_hash=before.snapshot_hash, action_kind="click", control_n=btn.n,
                          control_kind=btn.kind, control_label=btn.label,
                          stable_sig=compute_stable_signature(url, before.controls))

    class _S:
        def __init__(self, html, live_url=url):
            self.html, self.url, self.clicked = html, live_url, []

        def observe(self):
            return observe_html(self.url, self.html)

        def click(self, ctrl, approved=False):
            self.clicked.append((ctrl.label, approved))

    redrawn = _S('<p>Updated 10:02</p><button>Submit feedback</button><a href="/x?s=2">Help</a>', url + "#feed")
    assert execute_approved_action(redrawn, req).status == "ok" and redrawn.clicked == [("Submit feedback", True)]
    changed = _S('<p>Updated 10:02</p><button>Withdraw</button><button>Submit feedback</button>')
    assert execute_approved_action(changed, req).status == "stale" and changed.clicked == []
    other = _S('<p>Updated 10:01</p><button>Submit feedback</button><a href="/x?s=1">Help</a>',
               f"https://{BB}/ultra/grades")
    assert execute_approved_action(other, req).status == "stale"


# ---------------------------------------------------------------- 7. Agent Chrome outlives the dashboard

def test_agent_chrome_and_model_server_start_detached(tmp_path):
    from secretary import chrome_launcher as cl
    from secretary.procutil import detached_kwargs

    kw = detached_kwargs()
    if sys.platform == "win32":
        assert kw["creationflags"] & subprocess.DETACHED_PROCESS and kw["creationflags"] & 0x01000000
    else:
        assert kw == {"start_new_session": True}
    exe = tmp_path / "chrome.exe"
    exe.write_text("")
    s = SimpleNamespace(chrome_cdp_url="http://127.0.0.1:9333", chrome_path=str(exe),
                        chrome_profile_dir=tmp_path / "p")
    got = []
    up = iter([False, True])
    code, _ = cl.launch(s, tcp_probe=lambda h, p: next(up, True), popen=lambda a, **k: got.append(k) or SimpleNamespace(poll=lambda: None),
                        sleep=lambda t: None, pids_fn=lambda p: [])
    assert code == 0 and ("creationflags" in got[0] or got[0].get("start_new_session") is True)

    # a launcher that keeps children in a job that may not be left: started inside it instead
    tries = []

    def strict(args, **k):
        tries.append(k)
        if len(tries) == 1:
            raise OSError("access denied")
        return SimpleNamespace(poll=lambda: None)
    (tmp_path / "p" / "lockfile").unlink(missing_ok=True)
    up2 = iter([False, True])
    code, _ = cl.launch(s, tcp_probe=lambda h, p: next(up2, True), popen=strict, sleep=lambda t: None,
                        pids_fn=lambda p: [])
    assert code == 0 and len(tries) == 2
