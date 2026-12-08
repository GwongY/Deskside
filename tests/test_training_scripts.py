"""Offline checks for SCNet training script hardening (no GPU required)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "training"))

from synth_factory import should_route_to_eval  # noqa: E402


def test_should_route_to_eval_guarantees_holdout_for_smoke_and_5pct_at_scale() -> None:
    smoke_evals = [i for i in range(1, 11) if should_route_to_eval(i, 10)]
    assert len(smoke_evals) == 2

    scale_evals = [i for i in range(1, 201) if should_route_to_eval(i, 25000)]
    assert len(scale_evals) == 10
    assert scale_evals[0] == 20


def test_export_gguf_supports_cuda_rocm_and_cpu_fallback() -> None:
    script = (ROOT / "training" / "export_gguf.sh").read_text(encoding="utf-8")
    assert "nvidia-smi" in script
    assert "-DGGML_CUDA=ON" in script
    assert "-DGGML_HIP=ON" in script
    assert "CMAKE_GPU_FLAGS=()" in script
    assert 'cmake -S "$LLAMA_CPP_DIR" -B "$LLAMA_CPP_DIR/build" "${CMAKE_GPU_FLAGS[@]}"' in script
