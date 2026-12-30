"""Optional local complex-document parser adapter for MinerU 4.5 (`tier="basic"`, ONNX Runtime).

Clean-room integration for `docs/FIVE_REPO_UPGRADES_SPEC.md` (U2):
- Never downloads models silently (respects `EGRESS_ENFORCE=true`).
- Returns `None` cleanly whenever `mineru` is not installed, local weights are missing, or parsing fails/times out,
  so callers automatically fall back to `pymupdf` / `python-docx` / Windows OCR.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any


def _local_model_dir_ready(model_dir: Path | None = None) -> bool:
    """Return True if a configured local MinerU model directory exists and is non-empty.

    If no explicit `MINERU_MODEL_DIR` / `model_dir` is set, returns True when `mineru` itself is installed
    (the caller is expected to opt in explicitly via setup).
    """
    raw = str(model_dir) if model_dir is not None else os.environ.get("MINERU_MODEL_DIR", "").strip()
    if not raw:
        return True
    p = Path(raw)
    return p.is_dir() and any(p.iterdir())


def is_available(*, model_dir: Path | None = None) -> bool:
    """True when `mineru` is importable and any configured local model bundle is present on disk."""
    if importlib.util.find_spec("mineru") is None:
        return False
    return _local_model_dir_ready(model_dir)


def _extract_markdown_from_result(result: Any) -> str | None:
    if isinstance(result, str):
        text = result.strip()
        return text or None
    if isinstance(result, dict):
        for key in ("markdown", "md", "text", "content"):
            val = result.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    for attr in ("markdown", "md", "text"):
        val = getattr(result, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def parse_to_markdown(
    source: str | Path | bytes,
    *,
    tier: str = "basic",
    timeout_s: float = 45.0,
    suffix: str = ".pdf",
    model_dir: Path | None = None,
) -> str | None:
    """Parse a complex PDF/Office/image document into Markdown using local MinerU if available.

    Returns `None` on unavailability, timeout, or any parser error so callers fall back gracefully.
    """
    if not is_available(model_dir=model_dir):
        return None

    try:
        mineru_mod = importlib.import_module("mineru")
    except Exception:  # noqa: BLE001 - optional dependency
        return None

    parse_fn = getattr(mineru_mod, "parse", None)
    if not callable(parse_fn):
        return None

    temp_path: Path | None = None
    try:
        if isinstance(source, (bytes, bytearray)):
            fd, raw_name = tempfile.mkstemp(suffix=suffix if suffix.startswith(".") else f".{suffix}")
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(source)
            except Exception:
                os.unlink(raw_name)
                raise
            temp_path = Path(raw_name)
            target_path = temp_path
        else:
            target_path = Path(source)
            if not target_path.is_file():
                return None

        def _run() -> Any:
            return parse_fn(str(target_path), tier=tier, local_only=True)

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(_run)
            try:
                res = fut.result(timeout=max(0.1, float(timeout_s)))
            except FutureTimeout:
                return None
        return _extract_markdown_from_result(res)
    except Exception:  # noqa: BLE001 - never crash caller pipeline
        return None
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
