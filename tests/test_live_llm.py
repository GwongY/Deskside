"""Run with: .venv/Scripts/python -m pytest -m live -s -v  (needs LM Studio running)."""
import time

import pytest
from pydantic import BaseModel

from secretary.config import Settings
from secretary.llm.client import LLMClient


class Probe(BaseModel):
    course_code: str
    is_deadline: bool


@pytest.mark.live
def test_local_model_returns_schema_valid_json():
    s = Settings()
    logs = []
    client = LLMClient(s.llm_base_url, s.llm_model, s.llm_timeout_s, on_log=logs.append)
    t0 = time.perf_counter()
    out = client.complete_json(
        system="Answer in JSON.",
        user="RS1010 Lab Report 2 is due on Friday 27 November 2026 at 23:59. "
             "Give the course code and whether this is a deadline.",
        schema=Probe, step="live_probe",
    )
    print(f"\nmodel={s.llm_model} seconds={time.perf_counter() - t0:.1f} "
          f"tokens_in={logs[0].tokens_in} tokens_out={logs[0].tokens_out}")
    assert out.course_code == "RS1010"
    assert out.is_deadline is True
