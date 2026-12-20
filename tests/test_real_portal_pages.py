"""Real portal pages: the redaction tool (always tested on a synthetic page), and the harness that checks
pages Bosco saved on his PC with `secretary portal-capture` (data/portal_pages/, git-ignored; skipped
when there are none, as in CI)."""
from __future__ import annotations

from pathlib import Path

import pytest

from secretary.collectors.portal.agent_actions import observe_parts
from secretary.collectors.portal.fixtures import (
    PAGES_DIR,
    check_capture,
    leftovers,
    redact_html,
    save_capture,
    saved_pages,
)

PAGE = """<html><head><title>Academic Record</title><script>var token="abc";</script></head><body>
<!-- staff note -->
<p>Name: LEUNG Yan Ho  Student ID: 25012345A  Email: someone@connect.polyu.hk  Mobile: 9123 4567</p>
<p>HKID: A123456(7)  Academic year 2026-2027  Cumulative GPA: 3.68  Credits Earned: 30</p>
<a href="https://www38.polyu.edu.hk/eStudent/grades?session=ZXhhbXBsZXNlc3Npb250b2tlbjEyMzQ1Njc4OTA#top">Grades</a>
<form action="/eStudent/save?csrf=1"><input type="hidden" name="csrf" value="secret-token-value">
<input name="q" value="typed text" placeholder="Search course"><button onclick="go()">View</button>
<button>View</button></form></body></html>"""


def test_redaction_removes_personal_data_and_keeps_the_page_readable():
    red = redact_html(PAGE, extra_terms=["Leung", "Yan Ho"])
    html = red.html
    for gone in ("25012345A", "someone@connect.polyu.hk", "9123 4567", "A123456(7)", "LEUNG", "Yan Ho",
                 "secret-token-value", "typed text", "session=", "csrf=1", "staff note", "var token", "onclick"):
        assert gone not in html, gone
    assert "2026-2027" in html and "3.68" in html and "Search course" in html
    assert leftovers(html) == []
    obs = observe_parts("https://www38.polyu.edu.hk/eStudent/grades", html)
    views = [c for c in obs.controls if c.label == "View"]
    assert [c.occurrence for c in views] == [0, 1]  # the two "View" buttons stay apart


def test_scramble_keeps_the_format_but_not_the_numbers():
    html = redact_html("<p>Cumulative GPA: 3.68</p>", scramble_numbers=True).html
    assert "3.68" not in html and "Cumulative GPA: " in html


def test_save_and_check_round_trip(tmp_path: Path):
    folder = tmp_path / "grades"
    save_capture(folder, url="https://www38.polyu.edu.hk/eStudent/grades?x=1", html=PAGE,
                 frames=[("https://www38.polyu.edu.hk/frame?y=2", "<p>Term GPA: 3.80</p>")],
                 aria='- button "Download transcript"\n- img "GPA trend chart: 3.5 to 3.7"', extra_terms=["Leung"])
    rep = check_capture(folder)
    assert rep["url"] == "https://www38.polyu.edu.hk/eStudent/grades"
    assert any(c[3] == "Download transcript" and c[6] == "aria" for c in rep["controls"])
    assert "gpa_credits" in rep["extracted"]
    assert rep["problems"] == []


PAGES = saved_pages(Path(__file__).resolve().parents[1] / PAGES_DIR)


@pytest.mark.skipif(not PAGES, reason="no real pages saved (run `secretary portal-capture --name <name>`)")
@pytest.mark.parametrize("page_dir", PAGES, ids=[p.name for p in PAGES])
def test_saved_real_page(page_dir: Path):
    rep = check_capture(page_dir)
    assert rep["problems"] == [], rep["problems"]
    assert rep["controls"], "the agent saw no controls on this page"
    if rep["name"] in ("gpa", "grades", "record"):
        assert "gpa_credits" in rep["extracted"]
    if rep["name"] in ("timetable", "timeslots", "schedule", "sections"):
        assert "course_sections" in rep["extracted"]
