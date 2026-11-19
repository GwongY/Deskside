import json
from pathlib import Path

import pytest

from secretary.collectors.fixture_pages import load_fixture_pages

FIXTURES = Path(__file__).parent / "fixtures" / "pages"


def test_loads_all_five_fixtures_in_name_order():
    pages = load_fixture_pages(FIXTURES)
    assert [p.external_id for p in pages][0] == "canvas-rs1010-ann-201"
    assert len(pages) == 5
    assert {p.kind for p in pages} == {"canvas", "blackboard", "outlook"}
    assert all(p.received.tzinfo is not None for p in pages)
    assert "Lab Report 2 is due Fri 27 Nov 2026 23:59" in pages[0].body_text


def _write(tmp_path, **over):
    data = dict(kind="web", source="s", external_id="e", title="t", body="b", url=None,
                received="2026-11-18T09:00:00+08:00")
    data.update(over)
    data = {k: v for k, v in data.items() if v is not ...}
    (tmp_path / "x.json").write_text(json.dumps(data), encoding="utf-8")


def test_missing_key_names_the_file(tmp_path):
    _write(tmp_path, title=...)
    with pytest.raises(ValueError, match=r"x\.json.*title"):
        load_fixture_pages(tmp_path)


def test_naive_datetime_is_rejected(tmp_path):
    _write(tmp_path, received="2026-11-18T09:00:00")
    with pytest.raises(ValueError, match=r"x\.json"):
        load_fixture_pages(tmp_path)
