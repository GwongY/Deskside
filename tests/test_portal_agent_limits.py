"""PR #14 review fixes: the browser agent keeps its abilities, with limits on every step that changes a site."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from secretary.chat.intents import detect_portal_goal
from secretary.chat.service import _portal_findings, _portal_model_note
from secretary.collectors.portal.agent_actions import (
    PageObservation,
    WriteNeedsApproval,
    classify_control,
    observe_html,
)
from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface
from secretary.collectors.portal.extract_data import CourseSection
from secretary.collectors.portal.teach import has_valid_evidence, record_observation
from secretary.pipeline.course_plan import stage_registration_plan
from secretary.pipeline.send_mail import com_time_to_utc

HOST = "estudent.polyu.edu.hk"


# ---- 1. changing controls always need approval; the hard T3 list stays T3

@pytest.mark.parametrize("kind,label", [
    ("button", "Submit"), ("button", "Register"), ("link", "Enrol COMP1011 A01"),
    ("link", "Add to cart COMP1011"), ("link", "Swap section"), ("link", "Accept offer"),
    ("button", "Save"), ("button", "Next and submit"), ("link", "提交"),
])
def test_changing_controls_need_approval(kind, label):
    assert classify_control(kind=kind, label=label)[0] == "T2"


@pytest.mark.parametrize("label", ["Confirm Registration", "Drop Course", "Pay Tuition Now", "Sign in", "Withdraw"])
def test_hard_t3_list_unchanged(label):
    assert classify_control(kind="button", label=label)[0] == "T3"


@pytest.mark.parametrize("kind,label", [("link", "My GPA and Credits"), ("button", "Search"),
                                        ("button", "Course details"), ("link", "Next page")])
def test_reading_controls_stay_automatic(kind, label):
    assert classify_control(kind=kind, label=label)[0] == "T0"


# ---- 2. the live browser guard: no form post without approval, no off-site move

class _Req:
    def __init__(self, method: str, url: str, nav: bool) -> None:
        self.method, self.url, self._nav = method, url, nav

    def is_navigation_request(self) -> bool:
        return self._nav


class _Route:
    def __init__(self, log: list) -> None:
        self.log = log

    def continue_(self) -> None:
        self.log.append("continue")

    def abort(self) -> None:
        self.log.append("abort")


class _Loc:
    def __init__(self, page, desc: str) -> None:
        self.page, self.desc = page, desc

    @property
    def first(self):
        return self

    def fill(self, value, timeout=None):
        self.page.log.append(("fill", value))

    def press(self, key, timeout=None):
        self.page.fire(*self.page.on_press)

    def click(self, timeout=None):
        self.page.fire(*self.page.on_click)


class _GuardPage:
    def __init__(self, html: str, *, on_press=("GET", f"https://{HOST}/search?q=x", True),
                 on_click=("POST", f"https://{HOST}/cart", False)) -> None:
        self.url = f"https://{HOST}/reg"
        self._html = html
        self.log: list = []
        self.routes: list = []
        self.handler = None
        self.on_press, self.on_click = on_press, on_click

    def route(self, pattern, handler):
        self.handler = handler

    def on(self, event, fn):
        pass

    def fire(self, method, url, nav):
        self.handler(_Route(self.routes), _Req(method, url, nav))

    def content(self):
        return self._html

    def goto(self, url, wait_until=None, timeout=None):
        self.fire("GET", url, True)
        if self.routes[-1] == "continue":
            self.url = url

    def get_by_role(self, role, name="", exact=False):
        return _Loc(self, f"{role}:{name}")

    def locator(self, sel):
        return _Loc(self, sel)

    def get_by_text(self, text, exact=False):
        return _Loc(self, text)


HTML = '<input type="search" name="q" placeholder="Search course"><a href="/details">COMP2021 details</a>' \
       '<button>Export Transcript</button>'


def test_guard_lets_get_search_run_and_stops_form_post():
    page = _GuardPage(HTML)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=(HOST,))
    box = next(c for c in surf.observe().controls if c.kind == "input")
    surf.search(box, "COMP2021")  # a GET search: allowed
    assert page.routes == ["continue"]

    page.on_press = ("POST", f"https://{HOST}/search", False)  # a search that posts a form
    with pytest.raises(WriteNeedsApproval):
        surf.search(box, "COMP2021")
    assert page.routes[-1] == "abort"

    surf.search(box, "COMP2021", approved=True)  # the owner's OK opens a one-step window
    assert page.routes[-1] == "continue"


def test_guard_never_posts_off_site_even_when_approved():
    page = _GuardPage(HTML, on_click=("POST", "https://evil.example/steal", False))
    surf = PlaywrightBrowserSurface(page, allowed_hosts=(HOST,))
    btn = next(c for c in surf.observe().controls if c.label == "Export Transcript")
    surf.click(btn, approved=True)
    assert page.routes[-1] == "abort" and "non_get" in surf.blocked


def test_guard_aborts_off_site_navigation_and_remembers_sign_in():
    page = _GuardPage(HTML)
    surf = PlaywrightBrowserSurface(page, allowed_hosts=(HOST,))
    page.fire("GET", "https://evil.example/", True)
    page.fire("GET", "https://login.microsoftonline.com/x", True)
    assert page.routes == ["abort", "abort"]
    assert "outside_host" in surf.blocked and surf.signin_seen


# ---- 3. course staging searches and reads by itself, pauses before anything that picks a course

class _StageSurface:
    def __init__(self, html: str) -> None:
        self.html = html
        self.clicks: list[str] = []
        self.searches: list[str] = []

    def observe(self) -> PageObservation:
        return observe_html(f"https://{HOST}/reg", self.html)

    def search(self, ctrl, q):
        self.searches.append(q)

    def click(self, ctrl):
        self.clicks.append(ctrl.label)


SEC = CourseSection(course_code="COMP2021", section="L01", day="Mon", start_hhmm="10:00", end_hhmm="12:00")


def test_staging_pauses_before_a_plain_course_link():
    surf = _StageSurface('<input type="search" name="q" placeholder="Search course"><a href="/x">COMP2021 L01</a>')
    res = stage_registration_plan([SEC], surface=surf)
    assert surf.searches == ["COMP2021"] and surf.clicks == []
    assert res.status == "needs_approval" and res.steps[0].approval is not None


def test_staging_opens_course_details_by_itself():
    surf = _StageSurface('<a href="/d">COMP2021 L01 details</a>')
    res = stage_registration_plan([SEC], surface=surf)
    assert surf.clicks == ["COMP2021 L01 details"] and res.status == "ready_for_owner_submit"
    assert res.submitted is False


def test_staging_never_types_into_a_random_box():
    surf = _StageSurface('<input type="text" name="phone" placeholder="Mobile number"><a href="/x">COMP2021 L01</a>')
    stage_registration_plan([SEC], surface=surf)
    assert surf.searches == []


# ---- 4. vision "done" needs page proof, or it is marked unverified


# ---- 5. smaller fixes

def test_empty_page_is_not_evidence():
    assert not has_valid_evidence(record_observation("https://x", "", extracted_count=0))
    assert has_valid_evidence(record_observation("https://x", "GPA 3.6", extracted_count=0))


def test_findings_are_written_by_code_and_model_note_drops_links():
    text = _portal_findings({"gpa_credits": {"cgpa": 3.68, "gpa": None, "credits_earned": 90, "grades": []}},
                            zh=False)
    assert "Cumulative GPA: 3.68" in text and "Credits earned: 90" in text
    assert _portal_model_note("See https://evil.example now", 0) == "See  now"
    assert _portal_model_note("anything", 1) == ""


@pytest.mark.parametrize("text", ["fyi got this https://example.com/a, check later",
                                  "scout https://hkpolyu.edu.hk/events find internships",
                                  "see https://x.edu/find?q=1"])
def test_not_every_message_with_a_link_opens_the_browser(text):
    assert detect_portal_goal(text) is None


def test_outlook_time_is_read_as_local_not_utc():
    aware = datetime(2026, 12, 20, 18, 0, tzinfo=timezone(timedelta(hours=8)))
    assert com_time_to_utc(aware) == datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    naive = datetime(2026, 12, 20, 18, 0)
    assert com_time_to_utc(naive) == naive.astimezone(timezone.utc)
    assert com_time_to_utc(None) is None


def test_baseline_raw_scoring_keeps_the_old_rule(monkeypatch):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
    import expert_baseline as eb

    gold = {"items": [{"title": "Lab report", "due_date": "2026-12-01", "type": "deadline",
                       "evidence_quote": "due 1 Dec"}]}
    no_type = {"items": [{"title": "Lab report", "due_date": "2026-12-01", "evidence_quote": "due 1 Dec"}]}
    monkeypatch.setattr(eb, "ask", lambda cfg, job, msgs: json.dumps(no_type))
    rec = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "due 1 Dec"},
                        {"role": "assistant", "content": json.dumps(gold)}]}
    cfg = {"name": "fake"}
    new = eb.run_job(cfg, "deadline", [rec], progress=lambda *_: None)
    old = eb.run_job(cfg, "deadline", [rec], progress=lambda *_: None, raw_scoring=True)
    assert new["date_f1"] > old["date_f1"]
    assert "--raw-scoring" in eb.SCORING_NOTES["raw"] and "55.3%" in eb.SCORING_NOTES["defaults"]


@pytest.mark.parametrize("label,expected", [
    ("Apply Filter", "T0"),
    ("Apply Filters", "T0"),
    ("Apply", "T2"),
    ("Apply Now", "T2"),
    ("Apply for scholarship", "T2"),
])
def test_apply_filter_is_t0_while_other_apply_stays_t2(label, expected):
    assert classify_control(kind="button", label=label, in_form=True)[0] == expected


def test_wrapped_label_sets_near_without_changing_label_or_leaking_options():
    from secretary.collectors.portal.agent_actions import extract_controls, render_controls

    html = (
        '<form method="get" action="/results">'
        '<label>Campus Building <select name="building"><option>Select</option><option>North</option></select></label>'
        '<label>Date <input name="date" placeholder="YYYY-MM-DD"></label>'
        '<label>Seats <input name="seats" placeholder="20"></label>'
        '<button type="submit">Apply Filter</button>'
        '</form>'
    )
    ctrls = extract_controls(html, f"https://{HOST}/filter")
    assert [(c.kind, c.label, c.near, c.tier) for c in ctrls] == [
        ("select", "building", "Campus Building", "T0"),
        ("input", "YYYY-MM-DD", "Date", "T2"),
        ("input", "20", "Seats", "T2"),
        ("button", "Apply Filter", "", "T0"),
    ]
    formatted = render_controls(ctrls)
    assert '(at "Date")' in formatted
    assert '(at "Seats")' in formatted
    assert "North" not in ctrls[0].near


def test_aria_controls_deduplicates_html_inputs_by_name_and_unique_near():
    from secretary.collectors.portal.agent_actions import aria_controls, extract_controls

    html = (
        '<form method="get" action="/results">'
        '<label>Date <input name="date" placeholder="YYYY-MM-DD"></label>'
        '<label>Seats <input name="seats" placeholder="20"></label>'
        '<label>Notes <input name="notes_a" placeholder="Text"></label>'
        '</form>'
    )
    known = extract_controls(html, f"https://{HOST}/")
    aria = (
        '- textbox "Date"\n'
        '- textbox "Seats"\n'
        '- textbox "notes_a"\n'
        '- textbox "Shadow Filter"\n'
    )
    extra, _ = aria_controls(aria, known=known)
    assert [c.label for c in extra] == ["Shadow Filter"]
