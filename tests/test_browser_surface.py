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


def test_surface_rejects_outside_host():
    page = _FakePage("https://evil.example/phish", HTML)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=("estudent.polyu.edu.hk",))
    with pytest.raises(ActionRefused):
        surf.observe()
