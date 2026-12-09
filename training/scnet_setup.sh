#!/usr/bin/env bash
# SCNet APAC-1 (Hygon DCU, ROCm/HIP, 50 GB disk) setup for Qwen3.5-9B SFT with LLaMA-Factory.
# Template is qwen3_5; media tags in the data must be neutralised first:
#   python training/sanitize_media_tags.py --in-place --backup
#
# LOCAL FALLBACK: if SCNet APAC-1 activation stays blocked for more than 48 hours, run
# 4-bit QLoRA SFT on the local RTX 4070 Ti SUPER (16 GB) instead:
#   llamafactory-cli train training/configs/sft_campus_slm_9b_qlora_local.yaml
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
