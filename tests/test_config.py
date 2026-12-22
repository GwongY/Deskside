from pathlib import Path
from datetime import time

from secretary.config import Settings


def test_settings_read_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no .env here, so only the variables below apply
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("DIGEST_TIME", "07:30")
    monkeypatch.setenv("COLLECT_INTERVAL_MIN", "30")

    s = Settings()

    assert s.llm_model == "test-model"
    assert s.digest_time == time(7, 30)
    assert s.collect_interval_min == 30
    assert s.tz.key == "Asia/Hong_Kong"


def test_defaults_point_at_local_llm(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_CONTEXT_TOKENS", raising=False)
    monkeypatch.delenv("LLM_REASONING_EFFORT", raising=False)
    s = Settings()
    assert s.llm_base_url == "http://127.0.0.1:8080/v1"
    assert s.llm_model == "nanbeige4.3-3b-q4_k_m"
    assert s.llm_context_tokens == 16384
    assert s.llm_reasoning_effort == "none"
    assert s.data_label == "real"
    assert s.chrome_cdp_url == "http://127.0.0.1:9333"


def test_init_arguments_override_env(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_LABEL", "real")
    s = Settings(_env_file=None, data_label="simulated", db_path=tmp_path / "x.db")
    assert s.data_label == "simulated"
    assert s.db_path == tmp_path / "x.db"


def test_discord_and_fixture_settings(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "tok")
    monkeypatch.setenv("DISCORD_OWNER_ID", "123456789")
    monkeypatch.setenv("FIXTURE_PAGES_DIR", "tests/fixtures/pages")
    s = Settings()
    assert (s.discord_bot_token, s.discord_owner_id) == ("tok", 123456789)
    assert s.fixture_pages_dir == Path("tests/fixtures/pages")


def test_discord_defaults_and_empty_fixture_dir_is_none(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    monkeypatch.delenv("DISCORD_OWNER_ID", raising=False)
    monkeypatch.setenv("FIXTURE_PAGES_DIR", "")
    s = Settings()
    assert (s.discord_bot_token, s.discord_owner_id) == ("", 0)
    assert s.fixture_pages_dir is None


def test_digest_defaults_match_bosco_routine(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DIGEST_TIME", raising=False)
    monkeypatch.delenv("DIGEST_WEEKDAYS_ONLY", raising=False)
    s = Settings()
    assert s.digest_time == time(7, 30)
    assert s.digest_weekdays_only is True
