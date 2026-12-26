"""Offline tests for PlaywrightBrowserSurface and approved T2 execution (no real browser)."""
from __future__ import annotations

import pytest

from secretary.collectors.portal.agent_actions import ApprovalRequest
from secretary.collectors.portal.browser_surface import (
    ActionRefused,
    PlaywrightBrowserSurface,
    execute_approved_action,
)

HTML = """
<html><head><title>Portal</title></head><body>
<a href="https://estudent.polyu.edu.hk/gpa">My GPA</a>
<button type="button">Export Transcript</button>
<button type="button">Drop Course</button>
<select name="term" aria-label="Term"><option>Sem 1</option><option>Sem 2</option></select>
<input type="search" name="q" placeholder="Search course" />
</body></html>
"""


class _FakeLocator:
    def __init__(self, log: list, desc: str) -> None:
        self._log = log
        self._desc = desc

    @property
    def first(self):
        return self

    def click(self, timeout=None) -> None:
        self._log.append(("click", self._desc))

    def select_option(self, label=None, timeout=None) -> None:
        self._log.append(("select", f"{self._desc}={label}"))

    def fill(self, value: str, timeout=None) -> None:
        self._log.append(("fill", f"{self._desc}={value}"))

    def press(self, key: str, timeout=None) -> None:
        self._log.append(("press", f"{self._desc}:{key}"))


class _FakePage:
    def __init__(self, url: str, html: str) -> None:
        self.url = url
        self._html = html
        self.log: list = []

    def content(self) -> str:
        return self._html

    def goto(self, url: str, wait_until=None, timeout=None) -> None:
        self.log.append(("goto", url))
        self.url = url

    def go_back(self, wait_until=None, timeout=None) -> None:
        self.log.append(("back", ""))

    def evaluate(self, js: str) -> None:
        self.log.append(("eval", js))

    def get_by_role(self, role: str, name: str = "", exact: bool = False):
        return _FakeLocator(self.log, f"{role}:{name}")

    def get_by_text(self, text: str, exact: bool = False):
        return _FakeLocator(self.log, f"text:{text}")

    def locator(self, selector: str):
        return _FakeLocator(self.log, selector)


def test_surface_allows_t0_blocks_t3_and_gates_t2():
    page = _FakePage("https://estudent.polyu.edu.hk/home", HTML)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=("estudent.polyu.edu.hk",))
    obs = surf.observe()
    by_label = {c.label: c for c in obs.controls}

    # T0 search and dropdown work automatically
    surf.search(by_label["Search course"], "COMP3011")
    surf.select(by_label["Term"], "Sem 2")
    assert ("fill", 'input[name="q"]=COMP3011') in page.log
    assert ("select", 'select[name="term"]=Sem 2') in page.log

    # T2 refuses unapproved direct click
    with pytest.raises(ActionRefused):
        surf.click(by_label["Export Transcript"])

    # T3 refuses even if approved=True!
    with pytest.raises(ActionRefused):
        surf.click(by_label["Drop Course"], approved=True)

    # T2 succeeds ONLY through execute_approved_action with matching URL + snapshot_hash
    btn = by_label["Export Transcript"]
    approval = ApprovalRequest(
        url=obs.url,
        snapshot_hash=obs.snapshot_hash,
        action_kind="click",
        control_n=btn.n,
        control_kind=btn.kind,
        control_label=btn.label,
    )
    res = execute_approved_action(surf, approval)
    assert res.status == "ok" and res.tier == "T2"
    assert ("click", "button:Export Transcript") in page.log

    # Stale snapshot hash rejected
    stale = ApprovalRequest(
        url=obs.url,
        snapshot_hash="deadbeef00000000",
        action_kind="click",
        control_n=btn.n,
        control_kind=btn.kind,
        control_label=btn.label,
    )
    assert execute_approved_action(surf, stale).status == "stale"


def test_surface_guard_allows_owa_read_posts_and_aborts_write_posts():
    class _FakeRoute:
        def __init__(self):
            self.actions = []

        def continue_(self):
            self.actions.append("continue")

        def abort(self):
            self.actions.append("abort")

    class _FakeReq:
        def __init__(self, method: str, url: str, headers: dict | None = None):
            self.method = method
            self.url = url
            self.headers = headers or {}
            self.resource_type = "xhr"

        def is_navigation_request(self) -> bool:
            return False

    page = _FakePage("https://outlook.cloud.microsoft/mail/", HTML)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=("outlook.cloud.microsoft",))
    assert surf._spa_reads is False

    r_find = _FakeRoute()
    surf._guard(r_find, _FakeReq("POST", "https://outlook.cloud.microsoft/owa/service.svc?action=FindItem"))
    assert r_find.actions == ["continue"]

    r_boot = _FakeRoute()
    surf._guard(r_boot, _FakeReq("POST", "https://outlook.cloud.microsoft/owa/startupdata.ashx?app=Mail"))
    assert r_boot.actions == ["continue"]

    r_send = _FakeRoute()
    surf._guard(r_send, _FakeReq("POST", "https://outlook.cloud.microsoft/owa/service.svc?action=SendItem"))
    assert r_send.actions == ["abort"]

    r_create = _FakeRoute()
    surf._guard(r_create, _FakeReq("POST", "https://outlook.cloud.microsoft/owa/service.svc?action=CreateItem"))
    assert r_create.actions == ["abort"]


def test_surface_rejects_outside_host():
    page = _FakePage("https://evil.example/phish", HTML)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=("estudent.polyu.edu.hk",))
    with pytest.raises(ActionRefused):
        surf.observe()


def test_chrome_error_page_stops_with_a_load_error():
    page = _FakePage("chrome-error://chromewebdata/", HTML)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=("estudent.polyu.edu.hk",))
    with pytest.raises(ActionRefused, match="couldn't load"):
        surf.observe()


def test_surface_observe_prepends_outlook_inbox_rows():
    owa_html = (
        '<html><body>'
        '<div role="option" data-convid="c1" aria-label="Course Final quiz scores released today 13:05"></div>'
        '<div role="option" data-convid="c2" aria-label="SAO Career fair next week"></div>'
        '</body></html>'
    )
    page = _FakePage("https://outlook.cloud.microsoft/mail/inbox", owa_html)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=("outlook.cloud.microsoft",))
    obs = surf.observe()
    assert obs.text.startswith("Visible items / messages (newest first):")
    assert "Final quiz scores released today 13:05" in obs.text
    assert "SAO Career fair next week" in obs.text


def test_extract_list_rows_gmail_and_phishing_t3_blocked():
    from secretary.collectors.portal.agent_actions import observe_html
    from secretary.collectors.portal.browser_surface import extract_list_rows

    gmail_html = (
        '<table>'
        '<tr class="zA"><td>Prof Chan</td><td>Quiz 1 grades posted</td><td>13:06</td></tr>'
        '<tr class="zA"><td>Library</td><td>Book due tomorrow CAUTION: This email is not originated from us</td><td>09:15</td></tr>'
        '</table>'
    )
    rows = extract_list_rows(gmail_html)
    assert len(rows) == 2
    assert "Quiz 1 grades posted" in rows[0]
    assert "CAUTION:" not in rows[1]

    obs = observe_html(
        "https://outlook.cloud.microsoft/mail/",
        '<html><body>'
        '<button>Report this message as phishing.</button>'
        '<button>Report spam</button>'
        '<button>Block sender</button>'
        '<button>Unsubscribe</button>'
        '</body></html>',
    )
    assert obs.controls
    assert all(c.tier == "T3" for c in obs.controls)


def test_a_button_that_only_shows_information_needs_no_card():
    from secretary.collectors.portal.agent_actions import classify_control

    def tier(label: str, **kw) -> str:
        return classify_control(kind="button", label=label, type_attr="button", **kw)[0]

    assert {tier(x) for x in ("Show opening hours", "Show the full address", "顯示開放時間")} == {"T0"}
    assert tier("Show opening hours", in_form=True) == "T2"
    for label in ("Show interest", "Show my support", "Show and submit", "Show and pay fees", "Show up and register", "Show & delete list"):
        assert tier(label) != "T0", label
