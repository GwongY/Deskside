"""All configuration comes from environment variables or .env (never committed)."""
from __future__ import annotations

from datetime import time
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    llm_base_url: str = "http://127.0.0.1:1234/v1"
    llm_model: str = "qwen3.8-27b"
    llm_timeout_s: float = 300.0

    db_path: Path = Path("data/secretary.db")
    data_label: Literal["real", "simulated"] = "real"
    timezone: str = "Asia/Hong_Kong"

    digest_time: time = time(8, 0)
    collect_interval_min: int = 60

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)
