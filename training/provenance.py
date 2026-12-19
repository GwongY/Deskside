"""The synthetic-only guard, importable without the data factory's API client (`openai`).

Same rule as `synth_factory.assert_synthetic_provenance`: refuse any path or metadata that points at real
student data. The training kit for the campus experts uses this one so it runs on a GPU box with only
torch / transformers / peft installed.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FORBIDDEN_TOKENS = ("real_gold", "secretary.db", "real_log", "real_review")


def assert_synthetic_provenance(path: Path | str, meta: dict[str, Any] | None = None) -> None:
    text = str(path).lower()
    if any(tok in text for tok in FORBIDDEN_TOKENS):
        raise ValueError(f"Refusing non-synthetic path: {path}")
    if meta:
        blob = json.dumps(meta, ensure_ascii=False).lower()
        if any(tok in blob for tok in FORBIDDEN_TOKENS) or meta.get("label") == "real":
            raise ValueError("Refusing real student data")
