"""Tests for Blackboard Learn Ultra collector."""
from datetime import datetime, timezone
from secretary.collectors.blackboard import parse_blackboard_stream_html

SAMPLE_BB_STREAM_HTML = """
<div id="body-content" class="base-recent-activity">
  <div class="activity-stream" id="activity-stream">
    <div class="js-upcomingStreamEntries activity-group">
      <ul>
        <li class="stream-item-container notification-default">
          <div class="stream-item">
            <div class="element-card stream-panel-activity-card">
              <div class="element-details course-color-classic">
                <a bb-peek-sref="course.l1.outline({courseId: '_134945_1'})">
                  RS1020 Anatomy and Physiology
                </a>
                <a class="js-title-link" href="/ultra/courses/_134945_1/grades">
                  Quiz 3: Cardiovascular System is due on 1 Dec 2026 at 23:59.
                </a>
              </div>
            </div>
          </div>
        </li>
      </ul>
    </div>
  </div>
</div>
"""


def test_parse_blackboard_stream():
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    pages = parse_blackboard_stream_html(
        SAMPLE_BB_STREAM_HTML,
        base_url="https://learn.polyu.edu.hk",
        now=now,
    )
    assert len(pages) == 1
    page = pages[0]
    assert page.kind == "blackboard"
    assert "RS1020" in page.source_name
    assert "Quiz 3" in page.title
    assert "1 Dec 2026 at 23:59" in page.body_text
    assert page.url == "https://learn.polyu.edu.hk/ultra/courses/_134945_1/grades"
