"""Phase 5 tests: Moodle LMS parser and 8-university UGC collector registry."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from secretary.collectors.moodle import parse_moodle_html
from secretary.collectors.registry import HK_UGC_UNIVERSITIES, default_registry

TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 11, 18, 9, 0, tzinfo=TZ)

MOODLE_HTML = """
<div data-region="timeline-view">
  <ul class="list-group">
    <li class="list-group-item event-list-item" data-region="event-list-item">
      <div class="event-name"><a href="/mod/assign/view.php?id=101">COMP2119 Assignment 3 is due</a></div>
      <span class="course-name">COMP2119</span>
      <span class="date">27 Nov 2026, 23:59</span>
    </li>
    <li class="list-group-item event-list-item" data-region="event-list-item">
      <div class="event-name"><a href="/mod/quiz/view.php?id=202">STAT2601 Midterm Quiz</a></div>
      <span class="course-name">STAT2601</span>
      <span class="date">30 Nov 2026, 14:00</span>
    </li>
  </ul>
</div>
"""


def test_parse_moodle_html_extracts_events():
    pages = parse_moodle_html(MOODLE_HTML, base_url="https://moodle.hku.hk/my/", now=NOW)
    assert len(pages) == 2
    assert pages[0].kind == "moodle"
    assert pages[0].source_name == "moodle:COMP2119"
    assert pages[0].url == "https://moodle.hku.hk/mod/assign/view.php?id=101"
    assert "27 Nov 2026, 23:59" in pages[0].body_text
    assert pages[1].external_id != pages[0].external_id


def test_collector_registry_covers_all_eight_hk_ugc_universities():
    assert set(HK_UGC_UNIVERSITIES.keys()) == {
        "PolyU", "HKU", "CUHK", "HKUST", "CityU", "HKBU", "Lingnan", "EdUHK"
    }
    reg = default_registry()
    assert reg.supported_kinds() == ("blackboard", "canvas", "moodle")

    called: list[str] = []
    reg.register("moodle", lambda browser, *, now: called.append("moodle") or parse_moodle_html(MOODLE_HTML, base_url="https://moodle.hku.hk/my/", now=now))
    pages = reg.collect_for_university("HKU", browser=object(), now=NOW)
    assert called == ["moodle"]
    assert len(pages) == 2
