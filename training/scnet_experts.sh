#!/usr/bin/env bash
# Campus LoRA experts on Nanbeige 4.3 3B: Phase 0 smoke test, then the real runs (docs/LOYAL_UPGRADES_SPEC.md 7-8).
#
# Run on the SCNet notebook (Linux, Hygon DCU / ROCm) or any CUDA Linux box, from the repo root.
# Upload ONLY training/data_experts/ (simulated) and the training/ scripts. Never upload eval/ or data/.
#
#   bash training/scnet_experts.sh setup      # once: Python packages + base model download
#   bash training/scnet_experts.sh smoke      # Phase 0: 20 steps, adapter -> GGUF (minutes)
#   bash training/scnet_experts.sh train deadline
#   bash training/scnet_experts.sh train triage
#   bash training/scnet_experts.sh gguf deadline   # adapter -> training/outputs/gguf/deadline-lora.gguf
#
# Shut the notebook down right after the last gguf step (billing runs while it is up).
set -euo pipefail

export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
export HF_HOME="${HF_HOME:-/work/hf_cache}"
BASE_REPO="${BASE_REPO:-Nanbeige/Nanbeige4.3-3B}"
BASE_DIR="${BASE_DIR:-/work/models/Nanbeige4.3-3B}"
LLAMA_CPP_DIR="${LLAMA_CPP_DIR:-/work/llama.cpp}"
LLAMA_CPP_TAG="${LLAMA_CPP_TAG:-b13098}"   # same build as the PC, so the adapter GGUF matches
OUT=training/outputs

cmd="${1:-help}"

need_data() {
  local expert="$1"
  if [ ! -s "training/data_experts/$expert/train.jsonl" ]; then
    echo "Missing training/data_experts/$expert/train.jsonl. Run on the PC first:" >&2
    echo "  python training/to_expert_format.py" >&2
    exit 1
  fi
}

to_gguf() {
  local adapter_dir="$1" out_file="$2"
  if [ ! -d "$LLAMA_CPP_DIR/.git" ]; then
    git clone --depth 1 --branch "$LLAMA_CPP_TAG" https://github.com/ggml-org/llama.cpp.git "$LLAMA_CPP_DIR"
  fi
  # Do NOT install requirements-convert_lora_to_gguf.txt unconditionally:
  # on SCNet Hygon DCU it overwrites torch==2.5.1+das.opt1.dtk25042 with CPU-only torch.
  pip install -q --no-deps gguf || true
  mkdir -p "$OUT/gguf"
  python "$LLAMA_CPP_DIR/convert_lora_to_gguf.py" --base "$BASE_DIR" --outtype f16 \
    --outfile "$out_file" "$adapter_dir"
  ls -lh "$out_file"
}

case "$cmd" in
  setup)
    mkdir -p "$HF_HOME" "$OUT" "$(dirname "$BASE_DIR")"
    pip install -U pip
    pip install "transformers>=4.57" "peft>=0.14.0" "accelerate>=1.2.0" "datasets>=3.0.0" "safetensors" "sentencepiece"
    if command -v hf >/dev/null 2>&1; then hf download "$BASE_REPO" --local-dir "$BASE_DIR"
    else huggingface-cli download "$BASE_REPO" --local-dir "$BASE_DIR"; fi
    python - <<'PY'
import torch
print("PyTorch:", torch.__version__, "| GPU available:", torch.cuda.is_available())
if torch.cuda.is_available():
    print("Device:", torch.cuda.get_device_name(0),
          "| memory (GB):", round(torch.cuda.get_device_properties(0).total_memory / 1e9, 1))
PY
    ;;
  smoke)
    need_data deadline
    python training/train_expert.py --expert deadline --smoke --base "$BASE_DIR"
    to_gguf "$OUT/deadline-lora-smoke" "$OUT/gguf/deadline-lora-smoke.gguf"
    echo
    echo "Phase 0 on this box is done. Next, on the PC: download $OUT/gguf/deadline-lora-smoke.gguf and run"
    echo "  training/phase0_check.ps1   (starts llama-server with the adapter, then check_lora_server.py)"
    ;;
  train)
    expert="${2:?expert name: deadline | triage | eligibility}"
    need_data "$expert"
    python training/train_expert.py --expert "$expert" --base "$BASE_DIR"
    ;;
  gguf)
    expert="${2:?expert name}"
    to_gguf "$OUT/$expert-lora" "$OUT/gguf/$expert-lora.gguf"
    ;;
  *)
    sed -n '2,15p' "$0"
    ;;
esac
