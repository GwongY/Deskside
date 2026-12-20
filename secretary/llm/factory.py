"""Build the LLM client used by the CLI and the bot, with every call recorded in run_log."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from secretary.config import Settings
from secretary.domain import RunLogEntry
from secretary.llm.client import LLMClient

log = logging.getLogger("secretary.llm")


def db_run_logger(db_path: Path) -> Callable[[RunLogEntry], None]:
    """on_log callback: one row per LLM call (step, tokens, ms, error type). Never the prompt."""
    from secretary.store import repo
    from secretary.store.db import connect

    def on_log(entry: RunLogEntry) -> None:
        try:
            conn = connect(db_path)
            try:
                repo.log_run(conn, entry)
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001 - telemetry must never break a model call
            log.warning("run_log write failed: %s", type(e).__name__)

    return on_log


def parse_lora_by_step(spec: str) -> dict[str, int]:
    """"extract:0, triage:1" -> {"extract": 0, "triage": 1}. A malformed entry is an error at start, not a
    silent fallback, so a typo never sends a step to the wrong expert."""
    out: dict[str, int] = {}
    if (spec or "").strip().lower() in ("off", "none"):
        return out  # the dashboard / chat switch for "no campus experts"
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        step, sep, raw_id = part.partition(":")
        if not sep or not step.strip() or not raw_id.strip().isdigit():
            raise ValueError(f"LLM_LORA_BY_STEP entry {part!r} must look like step:adapter_id")
        out[step.strip()] = int(raw_id.strip())
    return out


def make_llm(settings: Settings, *, record: bool = True) -> LLMClient:
    return LLMClient(settings.llm_base_url, settings.llm_model, settings.llm_timeout_s,
                     on_log=db_run_logger(settings.db_path) if record else None,
                     reasoning_effort=settings.llm_reasoning_effort,
                     lora_by_step=parse_lora_by_step(settings.llm_lora_by_step))
