from pathlib import Path

import pytest

import secretary.__main__ as cli
from test_collect import FakeLLM

PAGES = Path(__file__).parent / "fixtures" / "pages"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # so the real .env is never read
    monkeypatch.setenv("DB_PATH", str(tmp_path / "cli.db"))
    monkeypatch.setenv("DATA_LABEL", "simulated")
    monkeypatch.setenv("FIXTURE_PAGES_DIR", str(PAGES))
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "")
    monkeypatch.setattr(cli, "make_llm", lambda settings: FakeLLM())


def test_collect_then_digest(env, capsys):
    assert cli.main(["--now", "2026-11-18T09:00+08:00", "collect"]) == 0
    assert "'new': 5" in capsys.readouterr().out
    assert cli.main(["--now", "2026-11-25T09:00+08:00", "digest"]) == 0
    out = capsys.readouterr().out
    assert "Lab Report 2" in out and "RS1010" in out


def test_naive_now_is_interpreted_in_settings_tz(env, capsys):
    cli.main(["--now", "2026-11-18T09:00+08:00", "collect"])
    capsys.readouterr()
    cli.main(["--now", "2026-11-25T09:00+08:00", "digest"])
    aware = capsys.readouterr().out
    cli.main(["--now", "2026-11-25T09:00", "digest"])
    assert capsys.readouterr().out == aware


def test_bot_calls_run_bot_with_settings(env, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "run_bot", lambda settings: seen.append(settings))
    assert cli.main(["bot"]) == 0
    assert len(seen) == 1 and seen[0].data_label == "simulated"
