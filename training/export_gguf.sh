#!/usr/bin/env bash
set -euo pipefail

MODEL_DIR="${1:-training/outputs/campus-slm-8b-final-bf16}"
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

if [ ! -x "$LLAMA_CPP_DIR/build/bin/llama-quantize" ]; then
  git clone --depth 1 https://github.com/ggml-org/llama.cpp.git "$LLAMA_CPP_DIR"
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

python "$LLAMA_CPP_DIR/convert_hf_to_gguf.py" "$MODEL_DIR" \
  --outfile "$OUT_DIR/campus-slm-8b-f16.gguf" --outtype f16

"$LLAMA_CPP_DIR/build/bin/llama-imatrix" \
  -m "$OUT_DIR/campus-slm-8b-f16.gguf" \
  -f "$OUT_DIR/calib_campus_bilingual.txt" \
  -o "$OUT_DIR/campus-slm-8b.imatrix" \
  -ngl "$NGL" --ctx-size 4096 --chunks 128

for QUANT in Q6_K Q4_K_M IQ4_XS; do
  "$LLAMA_CPP_DIR/build/bin/llama-quantize" \
    --imatrix "$OUT_DIR/campus-slm-8b.imatrix" \
    "$OUT_DIR/campus-slm-8b-f16.gguf" \
    "$OUT_DIR/campus-slm-8b-${QUANT,,}.gguf" \
    "$QUANT"
done

ls -lh "$OUT_DIR"/*.gguf
