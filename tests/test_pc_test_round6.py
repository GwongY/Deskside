"""Bosco's sixth PC test (Dec 21, after PR #23): approving the PolyU Login card failed when the model asked with
"ask_approval", "show my timetable" went to the activity log, the Settings jump bar covered sections while
scrolling, and a log-offset test failed on Windows (CRLF)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest

from secretary.collectors.portal.agent_actions import AgentAction, allow_sso_resume, observe_html
from secretary.collectors.portal.agent_loop import execute_action
from secretary.collectors.portal.browser_surface import execute_approved_action
from secretary.config import Settings
from secretary.store.db import connect

ESTUDENT = "https://www38.polyu.edu.hk/eStudent/"
STATIC = Path(__file__).resolve().parent.parent / "secretary" / "dashboard" / "static" / "index.html"


def _login_page():
    return allow_sso_resume(observe_html(ESTUDENT, "<h1>eStudent</h1><button>Login</button>"))


class _Surface:
    def __init__(self, obs):
        self.obs, self.clicked = obs, []

    def observe(self):
        return self.obs

    def click(self, ctrl, approved=False):
        self.clicked.append((ctrl.label, approved))


# ---------------------------------------------------------------- 1. the PolyU Login card, both ways the model asks

@pytest.mark.parametrize("kind", ["ask_approval", "click"])
def test_login_card_is_a_click_whichever_way_it_was_asked(kind):
    obs = _login_page()
    login = next(c for c in obs.controls if c.label == "Login")
    out = execute_action(_Surface(obs), obs, AgentAction(kind=kind, target=login.n), expected_hash=obs.snapshot_hash)
    assert out.status == "needs_approval" and out.approval_request.action_kind == "click"
    surf = _Surface(obs)
    done = execute_approved_action(surf, out.approval_request)
    assert done.status == "ok" and surf.clicked == [("Login", True)]


def test_a_card_staged_as_ask_approval_before_this_fix_still_runs_once_checked():
    obs = _login_page()
    login = next(c for c in obs.controls if c.label == "Login")
    out = execute_action(_Surface(obs), obs, AgentAction(kind="click", target=login.n), expected_hash=obs.snapshot_hash)
    old = __import__("dataclasses").replace(out.approval_request, action_kind="ask_approval")
    surf = _Surface(obs)
    assert execute_approved_action(surf, old).status == "ok" and surf.clicked == [("Login", True)]


def test_approved_login_is_refused_when_the_page_now_asks_for_a_password():
    obs = _login_page()
    login = next(c for c in obs.controls if c.label == "Login")
    req = execute_action(_Surface(obs), obs, AgentAction(kind="ask_approval", target=login.n),
                         expected_hash=obs.snapshot_hash).approval_request
    pw = allow_sso_resume(observe_html(ESTUDENT, '<form><input name="u"><input type="password" name="p">'
                                                 "<button>Login</button></form>"))
    surf = _Surface(pw)
    out = execute_approved_action(surf, req)
    assert out.status in ("stale", "blocked") and surf.clicked == []


def test_ask_approval_on_a_dropdown_needs_the_choice():
    obs = observe_html("https://www38.polyu.edu.hk/eStudent/x",
                       '<select name="t"><option>Sem 1</option><option>Sem 2</option></select>')
    sel = next(c for c in obs.controls if c.kind == "select")
    out = execute_action(_Surface(obs), obs, AgentAction(kind="ask_approval", target=sel.n),
                         expected_hash=obs.snapshot_hash)
    assert out.status == "error" and out.approval_request is None


# ---------------------------------------------------------------- 2. "show my timetable"

def _svc(tmp_path, with_estudent=True):
    from secretary.chat.service import UnifiedChatService
    from secretary.collectors import sites
    from secretary.store import repo

    db = tmp_path / "s.db"
    conn = connect(db)
    if with_estudent:
        repo.add_site(conn, sites.new_site(name="eStudent", start_url=ESTUDENT, kind="generic"),
                      now=datetime(2026, 12, 21, tzinfo=timezone.utc))
    conn.commit()
    conn.close()
    return UnifiedChatService(db, Settings(_env_file=None, db_path=str(db)), llm=None, allow_network=False)


@pytest.mark.parametrize("text", ["show my timetable", "what's my class schedule this week", "我嘅課表",
                                  "timetable tomorrow?"])
def test_timetable_reads_estudent(tmp_path, text):
    from secretary.chat.intents import RunPortalGoalIntent

    p = asyncio.run(_svc(tmp_path).parse_intent(text)).parsed
    assert isinstance(p, RunPortalGoalIntent) and p.url == ESTUDENT and "eStudent" in p.goal


def test_timetable_with_the_model_sending_it_elsewhere(tmp_path):
    from secretary.chat.intents import RunPortalGoalIntent
    from secretary.chat.service import FlatIntentCall

    svc = _svc(tmp_path)

    class WrongModel:
        def complete_json(self, **kw):
            return FlatIntentCall(intent="show_timeline", reply_language="en")

    svc.llm = WrongModel()
    assert isinstance(asyncio.run(svc.parse_intent("show my timetable")).parsed, RunPortalGoalIntent)


def test_other_timetable_words_and_the_activity_log_keep_their_routes(tmp_path):
    from secretary.chat.intents import RunPortalGoalIntent, ShowTimelineIntent

    svc = _svc(tmp_path)
    assert isinstance(asyncio.run(svc.parse_intent("what did you do today")).parsed, ShowTimelineIntent)
    for t in ("check my timetable for clashes", "use the timetable date for #3", "import my timetable ics"):
        assert not isinstance(asyncio.run(svc.parse_intent(t)).parsed, RunPortalGoalIntent), t


def test_timetable_without_estudent_says_how_to_add_it(tmp_path):
    p = asyncio.run(_svc(tmp_path, with_estudent=False).parse_intent("show my timetable")).parsed
    assert "add my PolyU eStudent" in p.clarification_prompt


# ---------------------------------------------------------------- 3. the jump bar never covers a section

def test_jump_bar_is_not_sticky_and_the_return_button_is_solid():
    html = STATIC.read_text(encoding="utf-8")
    nav_css = html.split(".sec-nav {", 1)[1].split("}", 1)[0]
    assert "position: static" in nav_css and "sticky" not in nav_css
    top_css = html.split(".sec-top {", 1)[1].split("}", 1)[0]
    assert "position: fixed" in top_css and "background: var(--bg)" in top_css and "backdrop" not in top_css
    assert "new IntersectionObserver" in html and "'sec-top', 'Sections'" in html
