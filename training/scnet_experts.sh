#!/usr/bin/env bash
# Campus LoRA experts on Nanbeige 4.3 3B: speed test, training (agent > apps > mail > chat), and GGUF export.
#
# Run on the SCNet notebook (Linux, Hygon DCU / ROCm) or any CUDA Linux box, from the repo root.
# UPLOAD LIST: upload ONLY `training/data_experts/` (simulated) and the `training/` scripts.
# NEVER upload `eval/`, `data/`, `.env`, or any real mail.
#
#   bash training/scnet_experts.sh setup          # once: Python packages + base model download
#   bash training/scnet_experts.sh speedtest agent # 20-step speed test -> tok/s, hours, USD
#   bash training/scnet_experts.sh train agent     # train one expert (agent | apps | mail | chat)
#   bash training/scnet_experts.sh train-all       # train in priority order: agent -> apps -> mail -> chat
#   bash training/scnet_experts.sh gguf agent      # adapter -> training/outputs/gguf/agent-lora.gguf
#
# Shut the notebook down right after the last gguf step (billing runs while it is up).
set -euo pipefail

export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
export HF_HOME="${HF_HOME:-/work/hf_cache}"
BASE_REPO="${BASE_REPO:-Nanbeige/Nanbeige4.3-3B}"
BASE_DIR="${BASE_DIR:-/work/models/Nanbeige4.3-3B}"
LLAMA_CPP_DIR="${LLAMA_CPP_DIR:-/work/llama.cpp}"
# Read llama.cpp tag from training/configs/experts_nanbeige.json (default b13435)
DEFAULT_LLAMA_TAG="$(python -c 'import json; print(json.load(open("training/configs/experts_nanbeige.json"))["defaults"].get("llama_cpp_tag", "b13435"))' 2>/dev/null || echo b13435)"
LLAMA_CPP_TAG="${LLAMA_CPP_TAG:-$DEFAULT_LLAMA_TAG}"
MAX_HOURS="${MAX_HOURS:-9}"
MAX_USD_TOTAL="${MAX_USD_TOTAL:-100}"
USD_PER_CARD_HOUR="${USD_PER_CARD_HOUR:-2.50}"
NUM_CARDS="${NUM_CARDS:-1}"
OUT=training/outputs

cmd="${1:-help}"

need_data() {
  local expert="$1"
  if [ ! -s "training/data_experts/$expert/train.jsonl" ]; then
    echo "Missing training/data_experts/$expert/train.jsonl. Generate on the PC first:" >&2
    echo "  python training/make_examples.py --expert $expert --send" >&2
    exit 1
  fi
}

check_num_loops() {
  python - "$BASE_DIR" <<'PY'
import json, sys
from pathlib import Path
cfg = Path(sys.argv[1]) / "config.json"
if not cfg.exists():
    sys.exit(f"ERROR: base model config.json not found at {cfg}; refusing GGUF conversion.")
val = json.loads(cfg.read_text(encoding="utf-8")).get("num_loops")
if val != 2:
    sys.exit(f"ERROR: Nanbeige base config must have num_loops == 2 (got {val!r}); refusing GGUF conversion.")
print(f"[gguf] verified num_loops == {val} in {cfg}")
PY
}

to_gguf() {
  local adapter_dir="$1" out_file="$2"
  check_num_loops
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
    check_num_loops
    python - <<'PY'
import torch
print("PyTorch:", torch.__version__, "| GPU available:", torch.cuda.is_available())
if torch.cuda.is_available():
    print("Device:", torch.cuda.get_device_name(0),
          "| memory (GB):", round(torch.cuda.get_device_properties(0).total_memory / 1e9, 1))
PY
    ;;
  speedtest)
    expert="${2:-agent}"
    need_data "$expert"
    python training/train_expert.py --expert "$expert" --speed-test --base "$BASE_DIR" \
      --usd-per-card-hour "$USD_PER_CARD_HOUR" --num-cards "$NUM_CARDS"
    ;;
  smoke)
    expert="${2:-agent}"
    need_data "$expert"
    python training/train_expert.py --expert "$expert" --smoke --base "$BASE_DIR"
    to_gguf "$OUT/$expert-lora-smoke" "$OUT/gguf/$expert-lora-smoke.gguf"
    ;;
  train)
    expert="${2:?expert name: agent | apps | mail | chat}"
    need_data "$expert"
    python training/train_expert.py --expert "$expert" --base "$BASE_DIR" \
      --max-hours "$MAX_HOURS" --max-usd-total "$MAX_USD_TOTAL" \
      --usd-per-card-hour "$USD_PER_CARD_HOUR" --num-cards "$NUM_CARDS" --resume
    ;;
  train-all)
    # Priority order: agent first in full, then apps; mail and then chat get what is left.
    for expert in agent apps mail chat; do
      need_data "$expert"
      python training/train_expert.py --expert "$expert" --base "$BASE_DIR" \
        --max-hours "$MAX_HOURS" --max-usd-total "$MAX_USD_TOTAL" \
        --usd-per-card-hour "$USD_PER_CARD_HOUR" --num-cards "$NUM_CARDS" --resume
      to_gguf "$OUT/$expert-lora" "$OUT/gguf/$expert-lora.gguf"
    done
    ;;
  gguf)
    expert="${2:?expert name: agent | apps | mail | chat}"
    to_gguf "$OUT/$expert-lora" "$OUT/gguf/$expert-lora.gguf"
    ;;
  *)
    sed -n '2,16p' "$0"
    ;;
esac
