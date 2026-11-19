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
    s = Settings()
    assert s.llm_base_url == "http://127.0.0.1:1234/v1"
    assert s.data_label == "real"


def test_init_arguments_override_env(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_LABEL", "real")
    s = Settings(_env_file=None, data_label="simulated", db_path=tmp_path / "x.db")
    assert s.data_label == "simulated"
    assert s.db_path == tmp_path / "x.db"
