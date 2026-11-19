"""Tests for Canvas LMS collector."""
from datetime import datetime, timezone
from secretary.collectors.canvas import parse_canvas_courses_html, parse_canvas_announcements_html

SAMPLE_COURSES_HTML = """
<div id="content">
  <table id="my_courses_table" class="course-list-table">
    <tbody>
      <tr class="course-list-table-row">
        <td><a href="/courses/5284" title="HUMAN ANATOMY">HUMAN ANATOMY</a></td>
      </tr>
      <tr class="course-list-table-row">
        <td><a href="/courses/4252" title="BSc in Radiography">BSc in Radiography</a></td>
      </tr>
    </tbody>
  </table>
</div>
"""

SAMPLE_ANNOUNCEMENTS_HTML = """
<div class="announcements-v2__wrapper">
  <div class="ic-item-row">
    <div class="ic-item-row__content">
      <a class="ic-item-row__content-link" href="https://canvas.polyu.edu.hk/courses/5284/discussion_topics/12345">
        Lab Report 2 submission deadline extended
      </a>
      <div>Please note that the deadline for Lab Report 2 is extended to 27 Nov 2026 23:59.</div>
    </div>
    <div class="ic-item-row__meta-col">
      <time datetime="2026-11-20T10:00:00Z">20 Nov 2026</time>
    </div>
  </div>
</div>
"""


def test_parse_canvas_courses():
    courses = parse_canvas_courses_html(SAMPLE_COURSES_HTML, base_url="https://canvas.polyu.edu.hk")
    assert len(courses) == 2
    assert courses[0]["id"] == "5284"
    assert courses[0]["name"] == "HUMAN ANATOMY"
    assert courses[0]["url"] == "https://canvas.polyu.edu.hk/courses/5284"


def test_parse_canvas_announcements():
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    pages = parse_canvas_announcements_html(
        SAMPLE_ANNOUNCEMENTS_HTML,
        course_name="HUMAN ANATOMY",
        base_url="https://canvas.polyu.edu.hk",
        now=now,
    )
    assert len(pages) == 1
    page = pages[0]
    assert page.kind == "canvas"
    assert page.source_name == "canvas:HUMAN ANATOMY"
    assert page.external_id == "canvas_topic_12345"
    assert "Lab Report 2 submission deadline" in page.title
    assert "27 Nov 2026 23:59" in page.body_text
    assert page.url == "https://canvas.polyu.edu.hk/courses/5284/discussion_topics/12345"
