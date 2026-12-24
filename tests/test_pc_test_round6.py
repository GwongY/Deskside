"""Bosco's sixth PC test (Dec 21, after PR #23): approving the PolyU Login card failed, "show my timetable" went to the activity log, the Settings jump bar covered sections while
scrolling, and a log-offset test failed on Windows (CRLF)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest

from secretary.collectors.portal.agent_actions import (ApprovalRequest, allow_sso_resume, compute_stable_signature,
                                                       observe_html)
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


# ---------------------------------------------------------------- round 7: stage, approve, click, come back (end to end)

class _Req:
    def __init__(self, method, url, frame=None):
        self.method, self.url, self.resource_type, self.frame = method, url, "document", frame

    def is_navigation_request(self):
        return True


class _Route:
    def __init__(self, log, url):
        self.log, self.url = log, url

    def continue_(self):
        self.log.append(("continue", self.url))

    def abort(self):
        self.log.append(("abort", self.url))


class _SsoPage:
    """eStudent's home with a Login button. Clicking it runs PolyU's sign-in hops through the guard, then the tab
    lands on `end` (with `end_html`)."""

    def __init__(self, hops, end, end_html="<h1>My timetable</h1>"):
        self.url, self.html, self.hops, self.end, self.end_html = ESTUDENT, "<h1>eStudent</h1><button>Login</button>", hops, end, end_html
        self.log, self.handler, self.main_frame, self.clicks = [], None, object(), 0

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

            def click(self, timeout=None):
                page.clicks += 1
                for method, url in page.hops:
                    page.handler(_Route(page.log, url), _Req(method, url, frame=page.main_frame))
                page.url, page.html = page.end, page.end_html
        return L()

    def wait_for_load_state(self, *a):
        pass

    def wait_for_timeout(self, *a):
        pass


def _stage_and_approve(page):
    from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface

    host = "www38.polyu.edu.hk"
    staged = PlaywrightBrowserSurface(page, allowed_hosts=(host,))
    obs = staged.observe()
    login = next(c for c in obs.controls if c.label == "Login")
    assert login.tier == "T2"  # a card, made by the agent loop (tests/test_site_goal.py)
    req = ApprovalRequest(url=obs.url, snapshot_hash=obs.snapshot_hash, action_kind="click", control_n=login.n,
                          control_kind=login.kind, control_label=login.label,
                          stable_sig=compute_stable_signature(obs.url, obs.controls))
    live = PlaywrightBrowserSurface(page, allowed_hosts=(host,))  # a new surface, as after the card is approved
    return live, execute_approved_action(live, req)


def test_sso_card_end_to_end_resumes_through_polyu_and_microsoft_hops():
    hops = [("GET", "https://www38.polyu.edu.hk/eStudent/login"),
            ("GET", "https://id.polyu.edu.hk/saml/start"),  # a PolyU host with no sign-in word in its name
            ("GET", "https://login.microsoftonline.com/polyu/saml2"),  # the saved Microsoft session
            ("POST", "https://www38.polyu.edu.hk/eStudent/saml/acs")]  # the SAML post back
    page = _SsoPage(hops, end="https://www38.polyu.edu.hk/eStudent/secure/home")
    surf, out = _stage_and_approve(page)
    assert out.status == "ok" and page.clicks == 1, out
    assert [a for a, _ in page.log] == ["continue"] * 4 and not surf.signin_seen


def test_sso_card_stops_on_a_password_page_and_never_leaves_polyu():
    page = _SsoPage([("GET", "https://login.microsoftonline.com/polyu/saml2")],
                    end="https://login.microsoftonline.com/polyu/saml2",
                    end_html='<form><input name="loginfmt"><input type="password" name="passwd"></form>')
    surf, out = _stage_and_approve(page)
    assert out.status == "blocked" and surf.signin_seen and "password" in out.message
    other = _SsoPage([("GET", "https://evil.example.com/steal")], end="chrome-error://chromewebdata/")
    surf, out = _stage_and_approve(other)
    assert ("abort", "https://evil.example.com/steal") in other.log and out.status == "blocked" and surf.signin_seen


def test_sso_hops_are_only_allowed_inside_the_approved_click():
    from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface

    page = _SsoPage([], end=ESTUDENT)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=("www38.polyu.edu.hk",))
    surf._guard(_Route(page.log, "https://id.polyu.edu.hk/x"), _Req("GET", "https://id.polyu.edu.hk/x",
                                                                     frame=page.main_frame))
    assert page.log == [("abort", "https://id.polyu.edu.hk/x")]


# ---------------------------------------------------------------- Bosco, Dec 21: Login needs no approval during a read

def test_auto_resume_presses_login_itself_during_a_read():
    from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface

    hops = [("GET", "https://id.polyu.edu.hk/saml/start"), ("GET", "https://login.microsoftonline.com/polyu/saml2"),
            ("POST", "https://www38.polyu.edu.hk/eStudent/saml/acs")]
    page = _SsoPage(hops, end="https://www38.polyu.edu.hk/eStudent/secure/home")
    surf = PlaywrightBrowserSurface(page, allowed_hosts=("www38.polyu.edu.hk",), sso_auto=True)
    obs = surf.observe()
    login = next(c for c in obs.controls if c.label == "Login")
    assert login.tier == "T0"
    surf.click(login)
    assert surf.sso_resumed == 1
    assert [a for a, _ in page.log] == ["continue"] * 3


def test_auto_resume_never_touches_a_password_page_or_other_sites():
    from secretary.collectors.portal.browser_surface import ActionRefused, PlaywrightBrowserSurface

    form = _SsoPage([], end=ESTUDENT)
    form.html = '<form><input name="u"><input type="password" name="p"><button>Login</button></form>'
    obs = PlaywrightBrowserSurface(form, allowed_hosts=("www38.polyu.edu.hk",), sso_auto=True).observe()
    assert next(c for c in obs.controls if c.label == "Login").tier == "T3"  # a password box: always yours
    shop = allow_sso_resume(observe_html("https://shop.example.com/", "<button>Login</button>"), auto=True)
    assert next(c for c in shop.controls if c.label == "Login").tier == "T3"
    out = allow_sso_resume(observe_html(ESTUDENT, "<button>Logout</button>"), auto=True)
    assert next(c for c in out.controls if c.label == "Logout").tier == "T3"
    pw = _SsoPage([("GET", "https://login.microsoftonline.com/x")], end="https://login.microsoftonline.com/x",
                  end_html='<input type="password" name="passwd">')
    surf = PlaywrightBrowserSurface(pw, allowed_hosts=("www38.polyu.edu.hk",), sso_auto=True)
    login = next(c for c in surf.observe().controls if c.label == "Login")
    with pytest.raises(ActionRefused):
        surf.click(login)
    assert surf.signin_seen  # the sign-in card comes next; nothing was typed


def test_switch_off_brings_the_card_back():
    from secretary.collectors.portal.browser_surface import ActionRefused, PlaywrightBrowserSurface

    page = _SsoPage([], end=ESTUDENT)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=("www38.polyu.edu.hk",), sso_auto=False)
    obs = surf.observe()
    login = next(c for c in obs.controls if c.label == "Login")
    assert login.tier == "T2"
    with pytest.raises(ActionRefused):
        surf.click(login)
    assert page.clicks == 0


def test_setting_and_activity_log(tmp_path):
    from secretary import settings_edit, timeline
    from secretary.store import repo

    assert Settings(_env_file=None).polyu_sso_auto is True
    spec = settings_edit._BY_KEY["polyu_sso_auto"]
    assert spec.parse("off") is False and spec.safety and spec.loosens(False, True)
    conn = connect(tmp_path / "s.db")
    now = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
    repo.audit(conn, "agent", "polyu_sso_resumed", {"site": "www38.polyu.edu.hk", "count": 1,
                                                     "password_page": False}, now=now)
    conn.commit()
    lines = [e.text for e in timeline.timeline_events(conn, timezone.utc, now=now, days=1)]
    assert any("pressed PolyU's Login to resume your sign-in on www38.polyu.edu.hk" in x for x in lines)
    html = STATIC.read_text(encoding="utf-8")
    # shown as "school" (other students are not at PolyU); the old PolyU phrase still finds the setting
    assert "Resume my school sign-in automatically" in html and "set resume my school sign-in automatically to" in html
    assert "PolyU" not in spec.label and "resume my polyu sign-in automatically" in spec.aliases


def test_autofilled_school_signin_auto_clicks_sign_in_and_keeps_password_t3():
    from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface

    signin_url = "https://login.microsoftonline.com/polyu/saml2"
    home_url = "https://www38.polyu.edu.hk/eStudent/secure/home"

    class _AutofillSigninPage(_SsoPage):
        def __init__(self, *, autofilled: bool = True, html: str | None = None):
            super().__init__(
                hops=[("POST", signin_url), ("POST", "https://www38.polyu.edu.hk/eStudent/saml/acs")],
                end=home_url,
                end_html="<h1>My timetable</h1>",
            )
            self._autofilled = autofilled
            self.signin_html = html or (
                '<form><input name="UserName" type="email"><input name="Password" type="password">'
                '<span id="submitButton" role="button">Sign in</span></form>'
            )
            self.url = signin_url
            self.html = self.signin_html

        def evaluate(self, script, *args):
            return self._autofilled

        def goto(self, url, **kwargs):
            self.handler(_Route(self.log, signin_url), _Req("GET", signin_url, frame=self.main_frame))
            self.url = signin_url
            self.html = self.signin_html

    page = _AutofillSigninPage(autofilled=True)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=("www38.polyu.edu.hk",), sso_auto=True)
    obs = surf.observe()
    assert obs.autofilled_signin is True
    signin_btn = next(c for c in obs.controls if c.label == "Sign in")
    pw_box = next(c for c in obs.controls if c.type_attr == "password")
    assert signin_btn.tier == "T0"
    assert pw_box.tier == "T3"  # never typed into

    surf.goto(home_url)
    assert page.clicks == 1
    assert surf.sso_resumed == 1
    assert page.url == home_url
    assert not surf.signin_seen


def test_empty_password_and_otp_signin_pages_stay_blocked():
    from secretary.collectors.portal.browser_surface import ActionRefused, PlaywrightBrowserSurface

    signin_url = "https://login.microsoftonline.com/polyu/saml2"
    home_url = "https://www38.polyu.edu.hk/eStudent/secure/home"

    class _EmptyOrOtpPage(_SsoPage):
        def __init__(self, *, autofilled: bool, html: str):
            super().__init__(hops=[], end=home_url)
            self._autofilled = autofilled
            self.signin_html = html
            self.url = signin_url
            self.html = html

        def evaluate(self, script, *args):
            return self._autofilled

        def goto(self, url, **kwargs):
            self.handler(_Route(self.log, signin_url), _Req("GET", signin_url, frame=self.main_frame))
            self.url = signin_url
            self.html = self.signin_html

    empty = _EmptyOrOtpPage(
        autofilled=False,
        html='<form><input name="UserName"><input name="Password" type="password"><button>Sign in</button></form>',
    )
    surf = PlaywrightBrowserSurface(empty, allowed_hosts=("www38.polyu.edu.hk",), sso_auto=True)
    with pytest.raises(ActionRefused):
        surf.goto(home_url)
    assert empty.clicks == 0 and surf.signin_seen

    otp = _EmptyOrOtpPage(
        autofilled=True,
        html='<form><input name="Password" type="password"><input name="otp" placeholder="Verification code">'
             '<button>Sign in</button></form>',
    )
    obs_otp = PlaywrightBrowserSurface(otp, allowed_hosts=("www38.polyu.edu.hk",), sso_auto=True).observe()
    assert next(c for c in obs_otp.controls if c.label == "Sign in").tier == "T3"
