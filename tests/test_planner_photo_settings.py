"""Settings for photo reading and the planner model: reachable without editing .env."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from secretary import settings_edit
from secretary.agent_loop import runner
from secretary.config import Settings
from tests.helpers import NOW


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "x.db")


def change(conn, settings, name, value):
    planned = settings_edit.plan_change(conn, settings, name, value)
    settings_edit.apply_overrides(settings, conn)
    return planned, settings_edit.apply_change(conn, settings, planned.arguments(), now=NOW)


@pytest.mark.parametrize(("name", "key"), [("photo-reading address", "ocr_base_url"), ("planner address", "llm_planner_base_url")])
def test_an_address_must_be_on_this_pc_and_can_be_cleared(conn, settings, name, key):
    for bad in ("https://api.example.com/v1", "http://192.168.1.5:8080/v1", "ftp://127.0.0.1/", "example.com/v1"):
        with pytest.raises(settings_edit.SettingEditError):
            settings_edit.plan_change(conn, settings, name, bad)
    planned, _ = change(conn, settings, name, "127.0.0.1:8093/v1")  # as typed from the example in the box
    assert planned.safety and planned.loosens
    assert "must stay on this PC" in settings_edit.describe_change(planned)
    assert getattr(settings, key) == "http://127.0.0.1:8093/v1"
    planned, _ = change(conn, settings, name, "off")
    assert not planned.loosens
    assert getattr(settings, key) == ""


def test_the_next_task_uses_the_planner_settings(conn, settings):
    change(conn, settings, "planner model", "bigger-model-q4")
    change(conn, settings, "planner address", "http://localhost:8094/v1")
    change(conn, settings, "planner thinking", "off")
    asked = []

    class Model:
        def complete_planner_turn(self, **kw):
            asked.append(kw)
            raise RuntimeError("stop here")

    call = runner._default_planner(SimpleNamespace(llm=Model(), settings=settings))
    with pytest.raises(RuntimeError):
        call([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], 1)
    assert (asked[0]["model_override"], asked[0]["base_url_override"], asked[0]["thinking"]) == (
        "bigger-model-q4", "http://localhost:8094/v1", False)


def test_the_words_the_settings_page_sends_reach_the_right_setting(conn, settings):
    for name, key in (("photo-reading address", "ocr_base_url"), ("planner address", "llm_planner_base_url"),
                      ("planner model", "llm_planner_model"), ("planner thinking", "llm_planner_thinking")):
        assert settings_edit.classify_name(name)[1].key == key


def test_the_page_shows_the_rows_and_an_empty_value_reads_as_not_set(conn, settings):
    from secretary.dashboard.page import page_html

    html = page_html()
    for key in ("ocr_base_url", "llm_planner_model", "llm_planner_base_url", "llm_planner_thinking"):
        assert key in html
    text = settings_edit.describe_settings(conn, settings)
    assert "photo-reading address (not set)" in text and "planner thinking on" in text
