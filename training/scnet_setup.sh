#!/usr/bin/env bash
set -euo pipefail

export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
export HF_HOME="${HF_HOME:-/work/hf_cache}"
mkdir -p "$HF_HOME" training/data_scnet training/outputs

pip install -U pip
pip install "llamafactory[torch,metrics]" "trl>=0.16.0" "datasets>=3.0.0" \
            "peft>=0.14.0" "accelerate>=1.2.0" "pydantic>=2.7.0" "liger-kernel"

if command -v nvidia-smi >/dev/null 2>&1; then
  pip install "unsloth" "vllm"
fi

python - <<'PY'
import torch
print("PyTorch:", torch.__version__, "| CUDA available:", torch.cuda.is_available())
if torch.cuda.is_available():
    print("Device:", torch.cuda.get_device_name(0),
          "| VRAM (GB):", round(torch.cuda.get_device_properties(0).total_memory / 1e9, 1))
PY
