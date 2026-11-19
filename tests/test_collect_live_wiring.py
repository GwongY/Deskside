"""Unit tests for collect_all wiring in live mode."""
from datetime import datetime, timezone
from secretary.collectors.base import FetchedPage
from secretary.config import Settings
from secretary.pipeline import collect as collect_mod


def test_collect_all_live_aggregates_collectors(tmp_path, monkeypatch):
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    settings = Settings(_env_file=None, db_path=tmp_path / "test.db", fixture_pages_dir=None)

    fake_gmail_page = FetchedPage(
        kind="outlook",
        source_name="outlook:prof@polyu.edu.hk",
        external_id="msg_001",
        title="Lab Report 1 Deadline",
        body_text="Lab report due tomorrow",
        url=None,
        received=now,
    )
    fake_canvas_page = FetchedPage(
        kind="canvas",
        source_name="canvas:HSS2011",
        external_id="topic_002",
        title="Anatomy Quiz 1",
        body_text="Quiz on Monday",
        url=None,
        received=now,
    )
    fake_bb_page = FetchedPage(
        kind="blackboard",
        source_name="blackboard:ABCT2326",
        external_id="bb_003",
        title="Physiology Lecture Notes",
        body_text="New slides posted",
        url=None,
        received=now,
    )

    monkeypatch.setattr(collect_mod, "collect_gmail_messages", lambda **kw: [fake_gmail_page])
    monkeypatch.setattr(collect_mod, "collect_canvas", lambda browser, **kw: [fake_canvas_page])
    monkeypatch.setattr(collect_mod, "collect_blackboard", lambda browser, **kw: [fake_bb_page])

    from contextlib import contextmanager
    @contextmanager
    def mock_cdp(url):
        yield object()

    monkeypatch.setattr(collect_mod, "connect_cdp", mock_cdp)

    class DummyLLM:
        def complete_json(self, **kwargs):
            from secretary.pipeline.extract import ExtractResult
            return ExtractResult(items=[])

    stats = collect_mod.collect_all(settings, DummyLLM(), now=now, live=True)
    assert stats["pages"] == 3
    assert stats["new"] == 3
