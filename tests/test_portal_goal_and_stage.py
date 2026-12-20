from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from secretary.chat.intents import RunPortalGoalIntent, detect_portal_goal, tier_for_intent
from secretary.chat.service import FlatIntentCall, UnifiedChatService
from secretary.collectors.portal.agent_actions import observe_html
from secretary.collectors.portal.extract_data import CourseSection
from secretary.config import Settings
from secretary.pipeline.course_plan import stage_registration_plan
from secretary.store.db import connect

HKT = ZoneInfo("Asia/Hong_Kong")


def test_detect_portal_goal_english_and_cantonese() -> None:
    en = detect_portal_goal("open https://www38.polyu.edu.hk/eStudent/ and check my GPA")
    assert isinstance(en, RunPortalGoalIntent)
    assert en.url == "https://www38.polyu.edu.hk/eStudent/"
    assert en.reply_language == "en"
    assert tier_for_intent(en).value == "T0"

    zh = detect_portal_goal("幫我開 https://www38.polyu.edu.hk/eStudent/ 睇下我今個學期 GPA")
    assert isinstance(zh, RunPortalGoalIntent)
    assert zh.reply_language == "zh-HK"

    # Bare URL, site-add, and link-safety questions must NOT trigger run_portal_goal.
    assert detect_portal_goal("https://www38.polyu.edu.hk/eStudent/") is None
    assert detect_portal_goal("add https://www38.polyu.edu.hk/eStudent/ as estudent") is None
    assert detect_portal_goal("is this link safe https://evil.example/") is None
    # Model-facing flat schema must NOT expose run_portal_goal.
    assert "run_portal_goal" not in str(FlatIntentCall.model_json_schema())


def test_run_portal_goal_refuses_sandbox_and_unknown_host(tmp_path) -> None:
    db_path = tmp_path / "secretary.db"
    conn = connect(db_path)
    conn.close()
    settings = Settings(db_path=str(db_path))
    now = datetime(2026, 12, 20, 18, 0, tzinfo=HKT)

    sandbox_svc = UnifiedChatService(db_path, settings, allow_network=False)
    conn = connect(db_path)
    try:
        msg, offer = sandbox_svc._run_portal_goal(
            conn, RunPortalGoalIntent(url="https://learn.polyu.edu.hk/", goal="open it and read deadlines"), now
        )
        assert "public sandbox" in msg.lower() and offer is None
    finally:
        conn.close()

    local_svc = UnifiedChatService(db_path, settings, allow_network=True)
    conn = connect(db_path)
    try:
        msg, offer = local_svc._run_portal_goal(
            conn, RunPortalGoalIntent(url="https://unknown.example.com/", goal="open it and read GPA"), now
        )
        assert "allowed_hosts" in msg and offer is None
    finally:
        conn.close()


class _FakeSurface:
    def __init__(self, pages: list[tuple[str, str]]) -> None:
        self._pages = pages
        self._idx = 0
        self.searches: list[str] = []
        self.clicks: list[str] = []

    def observe(self):
        url, html = self._pages[min(self._idx, len(self._pages) - 1)]
        return observe_html(url, html)

    def search(self, ctrl, query: str) -> None:
        self.searches.append(query)
        if self._idx + 1 < len(self._pages):
            self._idx += 1

    def click(self, ctrl) -> None:
        self.clicks.append(ctrl.label)


def test_stage_registration_plan_pauses_at_t2_and_blocks_t3() -> None:
    sec = CourseSection(
        course_code="COMP2021",
        section="L01",
        day="Mon",
        start_hhmm="10:00",
        end_hhmm="12:00",
        credits=3.0,
        venue="PQ304",
    )

    assert stage_registration_plan([], surface=_FakeSurface([("https://e.polyu.edu.hk/", "")])).status == "empty"

    # T0 search -> T2 select button pauses for approval, never submitted.
    t2_surface = _FakeSurface([
        ("https://e.polyu.edu.hk/reg", '<input name="q" placeholder="Search course" type="search">'),
        ("https://e.polyu.edu.hk/reg", '<button>Add COMP2021 L01</button>'),
    ])
    res_t2 = stage_registration_plan([sec], surface=t2_surface)
    assert t2_surface.searches == ["COMP2021"]
    assert res_t2.status == "needs_approval"
    assert res_t2.submitted is False
    assert res_t2.steps[0].approval is not None

    # T3 Confirm button is blocked immediately.
    t3_surface = _FakeSurface([
        ("https://e.polyu.edu.hk/reg", '<button>Confirm Registration COMP2021 L01</button>'),
    ])
    res_t3 = stage_registration_plan([sec], surface=t3_surface)
    assert res_t3.status == "blocked"
    assert res_t3.submitted is False
    assert t3_surface.clicks == []
