#!/usr/bin/env bash
# Merged HF model -> BF16 GGUF -> imatrix -> Q4_K_M / Q6_K / Q8_0.
# Qwen3.5 uses a hybrid Gated DeltaNet architecture: llama.cpp must be >= build b8185.
#
# Env:
#   LLAMA_CPP_DIR       llama.cpp checkout (default /work/llama.cpp)
#   LLAMA_CPP_TAG       tag to clone when missing (default b8185, must be >= MIN_LLAMA_BUILD)
#   CLEAN_INTERMEDIATE  1 (default) = delete the merged HF dir after the BF16 GGUF exists
#   KEEP_BF16           0 (default) = delete the BF16 GGUF after quantizing; 1 = keep it
#   CLEAN_HF_CACHE      0 (default) = leave $HF_HOME alone; 1 = delete $HF_HOME/hub
set -euo pipefail

MIN_LLAMA_BUILD=8185
LLAMA_CPP_TAG="${LLAMA_CPP_TAG:-b8185}"
CLEAN_INTERMEDIATE="${CLEAN_INTERMEDIATE:-1}"
KEEP_BF16="${KEEP_BF16:-0}"
CLEAN_HF_CACHE="${CLEAN_HF_CACHE:-0}"

MODEL_DIR="${1:-training/outputs/campus-slm-9b-final-bf16}"
DATA_JSONL="${2:-training/data_scnet/eval_holdout.jsonl}"
OUT_DIR="${3:-training/outputs/gguf}"
LLAMA_CPP_DIR="${LLAMA_CPP_DIR:-/work/llama.cpp}"

mkdir -p "$OUT_DIR"

CMAKE_GPU_FLAGS=()
NGL=0
if command -v nvidia-smi >/dev/null 2>&1; then
  CMAKE_GPU_FLAGS=(-DGGML_CUDA=ON)
  NGL=99
elif command -v hipcc >/dev/null 2>&1 || command -v rocm-smi >/dev/null 2>&1; then
  CMAKE_GPU_FLAGS=(-DGGML_HIP=ON)
  NGL=99
fi

tag_to_build() {  # "b8185" -> 8185 ; anything else -> 0
  local t="${1#b}"
  case "$t" in ''|*[!0-9]*) echo 0 ;; *) echo "$t" ;; esac
}

if [ "$(tag_to_build "$LLAMA_CPP_TAG")" -lt "$MIN_LLAMA_BUILD" ]; then
  echo "LLAMA_CPP_TAG=$LLAMA_CPP_TAG is older than b$MIN_LLAMA_BUILD (needed for Qwen3.5)" >&2
  exit 1
fi

if [ ! -d "$LLAMA_CPP_DIR/.git" ]; then
  git clone --depth 1 --branch "$LLAMA_CPP_TAG" https://github.com/ggml-org/llama.cpp.git "$LLAMA_CPP_DIR"
fi

# Verify the checkout: nearest tag (or the shallow clone's tag) must be a build >= b8185.
CUR_TAG="$(git -C "$LLAMA_CPP_DIR" describe --tags --abbrev=0 2>/dev/null || true)"
if [ -z "$CUR_TAG" ]; then
  git -C "$LLAMA_CPP_DIR" fetch --depth 1 origin "refs/tags/$LLAMA_CPP_TAG:refs/tags/$LLAMA_CPP_TAG"
  git -C "$LLAMA_CPP_DIR" checkout --quiet "$LLAMA_CPP_TAG"
  CUR_TAG="$LLAMA_CPP_TAG"
fi
CUR_BUILD="$(tag_to_build "$CUR_TAG")"
if [ "$CUR_BUILD" -lt "$MIN_LLAMA_BUILD" ]; then
  echo "llama.cpp at $LLAMA_CPP_DIR is $CUR_TAG (build $CUR_BUILD); need >= b$MIN_LLAMA_BUILD for Qwen3.5." >&2
  echo "Update it: git -C $LLAMA_CPP_DIR fetch --tags && git -C $LLAMA_CPP_DIR checkout $LLAMA_CPP_TAG" >&2
  exit 1
fi
echo "llama.cpp $CUR_TAG (build $CUR_BUILD >= b$MIN_LLAMA_BUILD)"

if [ ! -x "$LLAMA_CPP_DIR/build/bin/llama-quantize" ]; then
  cmake -S "$LLAMA_CPP_DIR" -B "$LLAMA_CPP_DIR/build" "${CMAKE_GPU_FLAGS[@]}"
  cmake --build "$LLAMA_CPP_DIR/build" --target llama-quantize llama-imatrix -j"$(nproc)"
fi

python - "$DATA_JSONL" "$OUT_DIR/calib_campus_bilingual.txt" <<'PY'
import json, sys
src, dst = sys.argv[1], sys.argv[2]
chunks = []
with open(src, encoding="utf-8") as fh:
    for i, line in enumerate(fh):
        if i >= 512:
            break
        msgs = json.loads(line)["messages"]
        chunks.append("\n".join(m["content"] for m in msgs))
with open(dst, "w", encoding="utf-8") as out:
    out.write("\n\n---\n\n".join(chunks))
print(f"Wrote {len(chunks)} calibration samples to {dst}")
PY

BF16_GGUF="$OUT_DIR/campus-slm-9b-bf16.gguf"
python "$LLAMA_CPP_DIR/convert_hf_to_gguf.py" "$MODEL_DIR" \
  --outfile "$BF16_GGUF" --outtype bf16

# Disk-ceiling hygiene (50 GB node): the merged HF weights are no longer needed.
# Only delete directories that live under training/outputs (resolved, no symlink escape).
safe_rm_dir() {
  local target="$1" resolved root
  [ -n "$target" ] || return 0
  [ -d "$target" ] || return 0
  resolved="$(cd "$target" && pwd -P)"
  root="$(cd training/outputs 2>/dev/null && pwd -P)" || return 0
  case "$resolved" in
    "$root"/?*) rm -rf -- "$resolved"; echo "removed $resolved" ;;
    *) echo "refusing to delete $resolved (not under $root)" >&2 ;;
  esac
}
if [ "$CLEAN_INTERMEDIATE" = "1" ] && [ -s "$BF16_GGUF" ]; then
  safe_rm_dir "$MODEL_DIR"
  if [ "$CLEAN_HF_CACHE" = "1" ] && [ -n "${HF_HOME:-}" ] && [ -d "$HF_HOME/hub" ]; then
    rm -rf -- "${HF_HOME:?}/hub"
    echo "removed HF cache $HF_HOME/hub"
  fi
fi

"$LLAMA_CPP_DIR/build/bin/llama-imatrix" \
  -m "$BF16_GGUF" \
  -f "$OUT_DIR/calib_campus_bilingual.txt" \
  -o "$OUT_DIR/campus-slm-9b.imatrix" \
  -ngl "$NGL" --ctx-size 4096 --chunks 128

for QUANT in Q4_K_M Q6_K Q8_0; do
  "$LLAMA_CPP_DIR/build/bin/llama-quantize" \
    --imatrix "$OUT_DIR/campus-slm-9b.imatrix" \
    "$BF16_GGUF" \
    "$OUT_DIR/campus-slm-9b-${QUANT,,}.gguf" \
    "$QUANT"
done

if [ "$KEEP_BF16" != "1" ] && [ -s "$OUT_DIR/campus-slm-9b-q4_k_m.gguf" ]; then
  rm -f -- "$BF16_GGUF"
  echo "removed BF16 GGUF (set KEEP_BF16=1 to keep)"
fi

ls -lh "$OUT_DIR"/*.gguf
