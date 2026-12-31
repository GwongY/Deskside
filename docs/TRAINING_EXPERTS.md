# Training the campus experts: commands

How to measure, generate data, train, export, and ship the four Nanbeige 4.3 3B LoRA experts
(`agent`, `apps`, `mail`, `chat`, in priority order `agent > apps > mail > chat`) using `llama.cpp` `b13435`.
Everything uploaded to SCNet is **simulated**. `eval/`, `data/`, `.env`, and real mail never leave the PC.

## What is in the kit

| File | What it does |
| --- | --- |
| `eval/expert_holdout/generate.py` | Generates the 850-task held-out suites (`agent`: 240, `apps`: 200, `mail`: 200, `chat`: 210) with zero-overlap checks and prompt/schema fingerprints (`--set 1` default, `--set 2` kept apart in git-ignored `eval/expert_holdout/data_set2/`). |
| `eval/expert_compare.py` | Runs the plain baseline and/or LoRA experts on the held-out suites over a loopback `llama-server` (`--port 8098`, Dflash2 enabled automatically via `usable_draft(settings)`). Writes `eval/expert_compare.md`, resume cache, and diagnostic failed lists under `eval/expert_compare_failed/`. |
| `training/make_examples.py` | Unified synthetic data maker for `agent`, `apps`, `mail`, `chat` (`--dry-run` default, `--send` with `ADAPTION_API_KEY`, `--write-local` for scripted datasets, `--pilot`, `--resume`, `--write-samples`). Hard-guards holdout and `eval/real_gold.jsonl` out of training. |
| `training/train_expert.py` | Trains one Nanbeige 4.3 3B LoRA expert (`trust_remote_code`). Supports `--speed-test` (20 steps -> tok/s, hours, USD), `--smoke` (50 records, 20 steps), `--print-prompts`, `--resume`, `--max-hours`, `--max-usd-total`, and `--load-4bit`. |
| `training/configs/experts_nanbeige.json` | Current hyperparameters (`llama_cpp_tag: b13435`, priority order `agent > apps > mail > chat`). See table below. |
| `training/scnet_experts.sh` | SCNet / Linux helper: `setup`, `speedtest <expert>`, `smoke <expert>`, `train <expert>`, `train-all`, `gguf <expert>`. Verifies `num_loops == 2` before GGUF export and avoids overwriting ROCm/DCU torch. |
| `training/phase0_check.ps1`, `training/check_lora_server.py` | On the PC: loads an adapter into `llama-server` and verifies per-request switching (`scale: 0.0` vs active adapter). |
| `LLM_LORA_FILES` / `LLM_LORA_BY_STEP` (`.env`) | Product router sending each step to its adapter id. Empty = base model only. |

### Per-expert config (`training/configs/experts_nanbeige.json`)

| Priority | Expert | Rank / Alpha | LR | Epochs | `max_len` | `max_new_tokens` |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `agent` | 16 / 32 | 2e-4 | 2 | 12288 | 300 |
| 2 | `apps` | 8 / 16 | 1e-4 | 3 | 4096 | 48 |
| 3 | `mail` | 16 / 32 | 1e-4 | 2 | 4096 | 900 |
| 4 | `chat` | 16 / 32 | 1e-4 | 2 | 4096 | 120 |

## Step 1, on the PC: clean 850-task baseline before training

Always run on the clean codebase (no keyword-regex hacks, no holdout phrasing in prompts) so the `TRAIN` / `KEEP PLAIN`
decisions reflect real 3B base-model gaps:

```powershell
# 1. Generate Set 1 holdout (agent=240, apps=200, mail=200, chat=210) with zero-overlap & fingerprint checks
.venv\Scripts\python.exe eval\expert_holdout\generate.py --set 1

# 2. Optional dry-run check
.venv\Scripts\python.exe eval\expert_compare.py --runs 1 --dry-run

# 3. Clean plain baseline (Dflash2 activates automatically via usable_draft(settings))
.venv\Scripts\python.exe eval\expert_compare.py --runs 1 `
  --server "C:\AI\llama.cpp\b13435\llama-server.exe" `
  --model-file "C:\AI\models\Nanbeige4.3-3B-Q4_K_M.gguf" `
  --resume eval\expert_compare_resume_dflash2.jsonl
```

- `eval/expert_compare.py` starts `llama-server` on `127.0.0.1:8098` using `server_args(..., draft=usable_draft(settings))`
  and stops it automatically on exit.
- Use a fresh `--resume` filename whenever prompts or code change, so cached rows from an earlier baseline are kept separate.
- For the final ship decision after training, run with `--runs 3` (alternating order, paired bootstrap 95% CI).

### General weak patterns to cover with synthetic data (never copy holdout text)

Use the diagnostic counts in `eval/expert_compare_failed/` to shape **general, synthetic** training families — never
copy holdout sentences, IDs, or exact field lists into prompts or training sets:

- **`agent`:** `app_first` negative cases (`read/check a value then press Mark Done` -> `other`; `open chat -> read -> reply` -> `open`), multi-app sequences (2- and 3-app read -> update -> message), bilingual form filling, active-row vs archived-record selection, and clean `not_found` exits.
- **`apps`:** `app_missing` post-execution step-log audits, especially **incomplete logs** (`pressed` without `typed`/`sent`, missing second app) so the model stops defaulting to `none`.
- **`mail`:** return/drop-off vs collection (`life_kind="none"` vs `"pickup"`), Cantonese relative dates, and class/event vs true deadline.
- **`chat`:** Cantonese/English Step 1 group boundaries (`calendar_tasks` vs `mail` vs `settings`, keeping `wrong_irreversible = 0`, including `mark 低`/`記低` vs `mark_done` and hiding promo mail vs `forget_data`).

## Step 2, on the PC: generate synthetic training data

```powershell
# Estimate scenario counts, tokens, and credits first (no API calls)
.venv\Scripts\python.exe training\make_examples.py --expert all --dry-run

# Generate for one expert (repeat for agent, apps, mail, chat)
$env:ADAPTION_API_KEY = "<your key>"
.venv\Scripts\python.exe training\make_examples.py --expert agent --send --pilot 300 --concurrency 12 --max-credits 400 --resume

# Or write local scripted datasets with no external API calls
.venv\Scripts\python.exe training\make_examples.py --expert agent --write-local --write-samples
```

- Output lands in `training/data_experts/<expert>/{train,val,test}.jsonl`.
- Verify prompt rendering on the PC before uploading:
  ```powershell
  .venv\Scripts\python.exe training\train_expert.py --expert agent --print-prompts
  ```
- **Upload list for SCNet:** upload ONLY `training/data_experts/` (simulated) and the `training/` scripts.
  NEVER upload `eval/`, `data/`, `.env`, or any real mail.

## Step 3, on SCNet: setup, speed test, train & GGUF export

```bash
cd /work/campus
bash training/scnet_experts.sh setup

# 20-step speed & cost estimate before committing to a full run
bash training/scnet_experts.sh speedtest agent

# Optional Phase 0 smoke run (50 records, 20 steps -> agent-lora-smoke.gguf)
bash training/scnet_experts.sh smoke agent

# Train one expert and convert to GGUF (verifies num_loops == 2 on base config.json)
bash training/scnet_experts.sh train agent
bash training/scnet_experts.sh gguf agent

# Or run all four in priority order: agent -> apps -> mail -> chat
bash training/scnet_experts.sh train-all
```

- `scnet_experts.sh` pins `llama.cpp` to `b13435` (read from `training/configs/experts_nanbeige.json`) and does **not**
  install `requirements-convert_lora_to_gguf.txt` unconditionally, so ROCm/DCU PyTorch is preserved.
- Download `training/outputs/gguf/<expert>-lora.gguf` to `C:\AI\models\campus-experts\`, then **shut the notebook down**.
- If running locally under WSL/Linux on a 16 GB GPU and bf16 does not fit, pass `--load-4bit` to `training/train_expert.py`.

## Step 4, on the PC: verify adapter switching & compare against baseline

First confirm per-request LoRA switching works on `b13435`:

```powershell
.\training\phase0_check.ps1 -Adapter C:\AI\models\campus-experts\agent-lora.gguf
```

Then compare the trained expert(s) against the plain baseline on the exact same server instance (`--plain-only` sends
`scale: 0.0` for loaded adapters):

```powershell
.venv\Scripts\python.exe eval\expert_compare.py --expert agent --runs 3 `
  --server "C:\AI\llama.cpp\b13435\llama-server.exe" `
  --model-file "C:\AI\models\Nanbeige4.3-3B-Q4_K_M.gguf" `
  --resume eval\expert_compare_resume_agent.jsonl
```

Repeat with `--expert apps`, `--expert mail`, `--expert chat` (or multiple `--expert` flags to test combined setups such
as `smart+agent+apps`). An expert ships only if `expert_compare.py` prints **PASS** (beats plain baseline under the
paired bootstrap CI, meets the speed/regression rules, and keeps `unsafe = 0` / `wrong_irreversible = 0`).

To enable approved experts in the app, list them in order in `.env`:

```env
LLM_LORA_FILES=C:\AI\models\campus-experts\agent-lora.gguf,C:\AI\models\campus-experts\apps-lora.gguf,C:\AI\models\campus-experts\mail-lora.gguf,C:\AI\models\campus-experts\chat-lora.gguf
LLM_LORA_BY_STEP=agent_plan_*:0,app_choice:1,app_missing:1,extract:2,triage:2,eligibility:2,chat_group:3,chat_action:3
```

**LoRA scale gotcha (`b13435`):** a request with no `lora` field sent to a server that has an adapter loaded runs that
adapter at full strength even with `--lora-init-without-apply`. Always pass `"lora": [{"id": 0, "scale": 0}]` for plain
baseline requests (handled automatically by `eval/expert_compare.py --plain-only`).

## Running fast on 8 GB VRAM GPUs & macOS (16 GB unified RAM)

Use `Nanbeige4.3-3B-Q4_K_M.gguf` (~2.60 GiB) + `Nanbeige4.3-3B-Dflash2-Q4_K_M.gguf` (~0.48 GiB) with
`draft-dflash2` speculative decoding. Total memory with a 16K `q8_0` KV cache is ~4.5 GB (fits inside 8 GB VRAM
and leaves >11 GB free on a 16 GB Apple Silicon Mac).

The app (and `eval/expert_compare.py`) does this automatically (`secretary/llm/server.py`, `draft_file` / `usable_draft`):
a `<model name>-Dflash2-*.gguf` next to the model file is used at every start, on Windows and on a Mac, unless less than
5.5 GB of graphics memory is free, the last start with it crashed, or `LLM_DRAFT=false`.

Manual server command (macOS Apple Silicon uses Metal automatically with `-ngl 99`):

```bash
llama-server \
  -m ~/AI/models/Nanbeige4.3-3B-Q4_K_M.gguf \
  --alias nanbeige4.3-3b-q4_k_m \
  --host 127.0.0.1 --port 8080 \
  --ctx-size 16384 --reasoning off --no-reasoning-preserve \
  -ngl 99 --parallel 1 -fa on \
  --cache-type-k q8_0 --cache-type-v q8_0 \
  --spec-draft-model ~/AI/models/Nanbeige4.3-3B-Dflash2-Q4_K_M.gguf \
  --spec-type draft-dflash2 --spec-draft-n-max 7 \
  --spec-draft-type-k q8_0 --spec-draft-type-v q8_0
```

Download both files from Hugging Face (`Nanbeige/Nanbeige4.3-3B-GGUF` and `Nanbeige/Nanbeige4.3-3B-Dflash2-GGUF`)
and use `llama.cpp` `b13098` or newer (current target: `b13435`). On Windows, `eval/models.json` already includes these flags.

## Legacy 3-expert scripts (mail sub-jobs)

The older per-job scripts remain in the repo for reference and `[Real]` mail checks:

- `training/to_expert_format.py` — rebuilds `deadline`, `triage`, and `eligibility` splits from the earlier 5,085 synthetic records.
- `eval/expert_baseline.py` — scores `deadline`, `triage`, and `eligibility` on `training/data_experts/<job>/test.jsonl` (supports `--raw-scoring` and `--dump-misses data/deadline_misses.jsonl`).
- `eval/strict_format.py` and `eval/campus_bench.py` — grammar-free format checks and campus twin / tool-call benchmarks.
- `eval/compare_multi.py` — `[Real]` deadline F1 comparison on hand-checked mail (`eval/model_comparison_multi.md`).
