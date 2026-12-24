"""A browser step that waits for the owner becomes a signed card, and is carried on in the same tab."""
from __future__ import annotations

import contextlib
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from chat_patch import patch_chat
from secretary.chat import service as service_mod
from secretary.chat.intents import RunPortalGoalIntent, detect_browser_step_request, tier_for_intent
from secretary.chat.service import FlatIntentCall, UnifiedChatService
from secretary.agent_loop.schemas import PlannerCall
from secretary.config import Settings
from secretary.safety.outbound_preview import preview
from secretary.store import repo
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")
HOST = "learn.polyu.edu.hk"
FORM = '<h1>Survey</h1><p>Course feedback form</p><button type="submit">Submit feedback</button>'
THANKS = "<h1>Thank you</h1><p>Your feedback was submitted.</p>"


class _Loc:
    def __init__(self, page, name: str) -> None:
        self.page, self.name = page, name

    def count(self) -> int:
        return 1 if self.name in self.page.html else 0

    def nth(self, i: int):
        return self

    @property
    def first(self):
        return self

    def click(self, timeout=None) -> None:
        self.page.clicks.append(self.name)
        self.page.handler(_Route(self.page), _Req("POST", f"https://{HOST}/survey", False))
        if self.page.last == "continue":
            self.page.html = THANKS


class _Req:
    def __init__(self, method, url, nav):
        self.method, self.url, self._nav = method, url, nav

    def is_navigation_request(self):
        return self._nav


class _Route:
    def __init__(self, page):
        self.page = page

    def continue_(self):
        self.page.last = "continue"

    def abort(self):
        self.page.last = "abort"


class _Page:
    def __init__(self) -> None:
        self.url = "about:blank"
        self.html = FORM
        self.clicks: list[str] = []
        self.handler = None
        self.last = ""
        self.closed = False

    def route(self, pattern, handler):
        self.handler = handler

    def on(self, event, fn):
        pass

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url

    def content(self):
        return self.html

    def get_by_role(self, role, name="", exact=False):
        return _Loc(self, name)

    def screenshot(self, type="png"):
        return b""

    def close(self):
        self.closed = True


class _Ctx:
    def __init__(self, page):
        self.pages = [page]
        self._page = page

    def new_page(self):
        return self._page


class _Browser:
    def __init__(self, page):
        self.contexts = [_Ctx(page)]


def _hash(user: str) -> str:
    return re.findall(r"hash=([0-9a-f]+)", user)[-1]


class _LLM:
    """Wants to press Submit while the form is there, then says done."""

    def complete_json(self, *, system, user, schema, step, **kw):
        if schema is not PlannerCall:  # the check that the answer is on the page
            shown = "Thank you" in user
            return schema(proved=shown) if "proved" in schema.model_fields else schema(supported=shown)
        m = re.search(r"\[(\d+)\][^\n]*Submit feedback", user)
        if m:
            return PlannerCall(tool="click", args={"n": int(m.group(1)), "snapshot_hash": _hash(user)}, reason="press submit")
        return PlannerCall(tool="finish", args={"answer": "Submitted.", "evidence": [
            {"requirement": "Your feedback was submitted", "step": 1}]})


def _service(tmp_path, monkeypatch, page):
    db_path = tmp_path / "s.db"
    conn = connect(db_path)
    now = datetime(2026, 12, 20, 18, 0, tzinfo=HKT)
    repo.ensure_default_sites(conn, now=now)
    conn.close()
    svc = UnifiedChatService(db_path, Settings(db_path=str(db_path)), llm=_LLM(), allow_network=True)

    @contextlib.contextmanager
    def fake_cdp(_url):
        yield _Browser(page)

    patch_chat(monkeypatch, "connect_cdp", fake_cdp)
    monkeypatch.setattr(svc, "_vision_ready", lambda: False)
    monkeypatch.setattr(svc, "_portal_hosts", lambda conn, now: (HOST,))
    return svc, now


def test_paused_step_becomes_a_card_and_runs_in_the_same_tab(tmp_path, monkeypatch):
    page = _Page()
    svc, now = _service(tmp_path, monkeypatch, page)
    conn = connect(svc.db_path)
    try:
        text, offer = svc._run_portal_goal(
            conn, RunPortalGoalIntent(url=f"https://{HOST}/survey", goal="open it and send the feedback"), now)
    finally:
        conn.close()
    assert offer is not None and offer["action_type"] == "browser_step"
    assert offer["arguments"]["control_label"] == "Submit feedback"
    assert "card" in text.lower() and page.clicks == [] and not page.closed  # tab kept open at that step
    assert svc.latest_browser_step_offer()["target"] == offer["target"]

    # an approval for a different step is refused, and nothing is pressed
    bad = dict(offer["arguments"], control_label="Pay now")
    assert svc._execute_t2_sync("browser_step", offer["target"], bad)["ok"] is False
    assert page.clicks == []

    # the step is single-use: the refused call used it up, so a new run makes a new card
    conn = connect(svc.db_path)
    try:
        _text, offer = svc._run_portal_goal(
            conn, RunPortalGoalIntent(url=f"https://{HOST}/survey", goal="open it and send the feedback"), now)
    finally:
        conn.close()
    out = svc._execute_t2_sync("browser_step", offer["target"], offer["arguments"])
    assert out["ok"] is True and page.clicks == ["Submit feedback"]  # the approved post went through
    assert "Done" in out["message"] and page.closed
    assert svc._execute_t2_sync("browser_step", offer["target"], offer["arguments"])["ok"] is False


def test_card_wording_and_preview():
    from secretary.chat.service import PendingBrowserStep, browser_step_offer
    from secretary.collectors.portal.agent_actions import ApprovalRequest

    step = PendingBrowserStep(id="abc", approval=ApprovalRequest(
        url=f"https://{HOST}/survey", snapshot_hash="h", action_kind="click", control_n=3,
        control_kind="button", control_label="Submit feedback"), goal="g", allowed_hosts=(HOST,), zh=False,
        created=datetime(2026, 12, 20, tzinfo=HKT))
    offer = browser_step_offer(step)
    assert "Press 'Submit feedback' on learn.polyu.edu.hk" in offer["diff_summary"]
    pv = preview("browser_step", offer["arguments"], Settings())
    assert pv["leaves_device"] is True


def test_continue_browser_step_is_the_owners_words_only():
    assert detect_browser_step_request("continue browser step") is not None
    assert detect_browser_step_request("繼續瀏覽器步驟") is not None
    assert detect_browser_step_request("please continue browser step and pay") is None
    assert tier_for_intent(detect_browser_step_request("approve browser step")).value == "T0"
    assert "show_browser_step" not in str(FlatIntentCall.model_json_schema())
