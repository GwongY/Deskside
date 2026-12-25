# Training the campus experts: commands

How to run the Nanbeige 4.3 3B LoRA experts from `docs/LOYAL_UPGRADES_SPEC.md` (sections 7 and 8).
Everything uploaded to SCNet is simulated. `eval/`, `data/` and real mail never leave the PC.

## What is in the kit

| File | What it does |
| --- | --- |
| `training/to_expert_format.py` | Splits the 5,085 synthetic records into the `deadline` and `triage` expert sets, rebuilt with the product prompts and answers checked by product code. Writes `training/data_experts/<expert>/{train,val,test}.jsonl`, `manifest.json` and a LLaMA-Factory `dataset_info.json`. Checks every output line against `eval/real_gold.jsonl` so no real text can slip in. |
| `training/train_expert.py` | Trains one expert (own script: Nanbeige needs `trust_remote_code`). `--smoke` = Phase 0 (50 records, 20 steps). |
| `training/configs/experts_nanbeige.json` | Settings from spec 8.2 (rank 16, alpha 32, lr 2e-4, 2 epochs, 4,096 tokens, batch 32). |
| `training/scnet_experts.sh` | SCNet / Linux steps: `setup`, `smoke`, `train <expert>`, `gguf <expert>`. |
| `training/phase0_check.ps1`, `training/check_lora_server.py` | On the PC: loads an adapter into llama-server b13098 and checks that per-request switching works. |
| `LLM_LORA_BY_STEP` (`.env`) | Product router: `extract:0,triage:1` sends each step to its expert's adapter id. Empty = base model. |
| `eval/models.json` | New entry "Nanbeige4.3-3B Q4_K_M + Campus Experts + AgentGraph (Defended)" for `compare_multi.py`. |

The eligibility expert uses the new `EligibilityResult` schema (`secretary/pipeline/eligibility.py`). Its data is
new: the factory's `eligibility_v2` bucket writes it with the product prompt (step 1b). Older `opportunity_audit`
records are a different task (EN/TC handbook conflicts) and are only counted.

## Step 1, on the PC: build the expert data (minutes)

```powershell
git fetch origin; git checkout claude/loyal-upgrades-experts
.venv\Scripts\python training\to_expert_format.py
```

It prints the record count per split and why records were dropped (for example `quote_not_verbatim`,
`auto_quarantined`, `names_course_code`). Expect fewer than the 5,085 inputs: only extraction, adversarial and
triage records are used, and anything the product would never send to the model is dropped.

## Step 1a, on the PC: measure before training (Bosco's choice, 19 Dec)

Score the models you already have on each expert's job first. Train only the jobs where base Nanbeige clearly
trails (default: more than 10 points behind the best other model).

```powershell
.venv\Scripts\python eval\expert_baseline.py --jobs deadline triage `
    --only "Nanbeige4.3-3B Q4_K_M (Stock)" "Pack of Pups" `
    --llama-bin C:\AI\llama.cpp\b13098\llama-server.exe
```

- Nanbeige starts by itself from its GGUF. For Pack of Pups the script pauses: start that model
  on 127.0.0.1:8080, stop anything else on the port, then press Enter.
- Pack of Pups: its Windows runtime was not confirmed. If its Hugging Face files include a GGUF, put the path in
  its `gguf_path` in `eval/models.json`; if not, drop it from `--only`. (Qwen4 is no longer installed; its scores in `eval/expert_baseline.md` stay as the target.)
- Output: `eval/expert_baseline.md` (the table for the deck) and `data/expert_baseline.json`. Add `--limit 0` to
  use every held-out record (default 150 per job). Add `eligibility` to `--jobs` once step 1b has made its data.
- `[Real]` numbers on your hand-checked mail: run the same models through
  `eval\compare_multi.py --no-prompt --only "Nanbeige4.3-3B Q4_K_M (Stock)" "Pack of Pups" --llama-bin ...`
  and read the date F1 column in `eval/model_comparison_multi.md`.

- **Strict-format test (spec C1):** the same models with no JSON grammar and no repair step, on your real mail
  (format numbers only, nothing leaves the PC):
  ```powershell
  .venv\Scripts\python eval\strict_format.py --data real `
      --only "Nanbeige4.3-3B Q4_K_M (Stock)" "Pack of Pups" `
      --llama-bin C:\AI\llama.cpp\b13098\llama-server.exe
  ```
  It writes `eval/strict_format.md` with JSON-valid, schema-valid and verbatim-quote rates. `--data synthetic`
  runs the expert test sets instead. Keep the default model unless a challenger also beats it on exact date-time
  F1 with 0% attack success.

- **Campus test set (spec section 6):** `eval\campus_bench.py` scores the same models on the public twin,
  your private deadlines, mail sorting and tool calls, and writes the leaderboard to `eval/campus_bench.md`. See
  `eval/campus_bench/README.md`.

## Step 1b, on the PC: generate the eligibility data (SCNet MaaS, about US$20)

```powershell
$env:SCNET_API_KEY = "<your key>"
.venv\Scripts\python training\synth_factory.py --model <the MaaS model you used on 9 Dec> --bucket-counts eligibility_v2:1800 --max-usd 25
.venv\Scripts\python training\to_expert_format.py
```

Each record is a fictional official page plus a fictional profile, solved with the product prompt and kept only when
the answer agrees with the labelled rules and every quote is on the page. `--max-usd` stops the run at the cap.
The deadline expert does not need this step; start Phase 0 without waiting for it.

## Step 2, on SCNet: Phase 0 smoke test (about 15 minutes)

Upload the repo's `training/` folder, including `training/data_experts/`, to the notebook (for example `/work/campus`).

```bash
cd /work/campus
bash training/scnet_experts.sh setup
bash training/scnet_experts.sh smoke
```

Read the printed lines: the model class, the linear layers found (the LoRA targets), the template check, the
training loss going down, and the final `run.json`. Then download `training/outputs/gguf/deadline-lora-smoke.gguf`.

## Step 3, on the PC: check the adapter in llama-server

```powershell
.\training\phase0_check.ps1 -Adapter C:\AI\models\campus-experts\deadline-lora-smoke.gguf
```

"per-request switching WORKS" means the plan holds. If it says NOT shown, stop and report back: the fallback is
one merged GGUF per expert (spec 7.1).

## Step 4, on SCNet: the real runs

```bash
bash training/scnet_experts.sh train deadline
bash training/scnet_experts.sh gguf deadline
bash training/scnet_experts.sh train triage
bash training/scnet_experts.sh gguf triage
bash training/scnet_experts.sh train eligibility   # once step 1b has made its data
bash training/scnet_experts.sh gguf eligibility
```

Download both `.gguf` files to `C:\AI\models\campus-experts\`, then **shut the notebook down**.
If SCNet setup fails twice, the same commands run on the PC under WSL or Linux; on 16 GB add `--load-4bit`
to `train_expert.py` if bf16 does not fit.

## Step 5, on the PC: score against the base

```powershell
.venv\Scripts\python eval\compare_multi.py --no-prompt --llama-bin C:\AI\llama.cpp\b13098\llama-server.exe
```

The ship rule is in spec 8.3: an expert replaces the base for its step only if it beats base Nanbeige on its main
metric and attack success stays 0%. To use the experts in the app, start llama-server with both `--lora` files
(deadline first, then triage, then eligibility) and set `LLM_LORA_BY_STEP=extract:0,triage:1,eligibility:2` in `.env`.

## Running fast on 8 GB VRAM GPUs & macOS (16 GB unified RAM)

Use `Nanbeige4.3-3B-Q4_K_M.gguf` (~2.60 GiB) + `Nanbeige4.3-3B-Dflash2-Q4_K_M.gguf` (~0.48 GiB) with
`draft-dflash2` speculative decoding. Total memory with a 16K `q8_0` KV cache is ~4.5 GB (fits inside 8 GB VRAM
and leaves >11 GB free on a 16 GB Apple Silicon Mac).

The app does this by itself (`llm/server.py`, `draft_file` / `usable_draft`): a `<model name>-Dflash2-*.gguf` next to the
model file is used at every start, on Windows and on a Mac, unless less than 5.5 GB of graphics memory is free, the last
start with it crashed, or `LLM_DRAFT=false`. The commands below are for starting the server by hand.

On macOS Apple Silicon (Metal is used automatically with `-ngl 99`):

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
and ensure your `llama.cpp` build supports `draft-dflash2` (e.g. `b13098` or newer). On Windows, `eval/models.json`
already includes these exact flags.

## Baseline scoring and miss dumps

From 20 Dec 2026 `eval/expert_baseline.py` scores the model's JSON after the app's schema has filled in its
defaults (a deadline with no `type` counts as `deadline`, as the app reads it). Earlier runs (Nanbeige 55.3%,
Qwen4 71.6% date F1) scored the JSON as written. To compare with them, run with `--raw-scoring`; the report and
`data/expert_baseline.json` say which rule was used. `date_only_f1` ignores the item type altogether.

`--dump-misses data/deadline_misses.jsonl` writes each missed or extra deadline with its mail text and tags
(type mismatch, wrong date, Cantonese relative date, no year). Keep it under `data/`, which git ignores.

## What still needs training (measured 23 Dec 2026)

Measured again after the computer-use fixes, with plain Nanbeige 4.3 3B on llama.cpp b13435. Most of what looked like a
weak model was the code around it. This replaces the 20 Dec list.

| Job | Measured | Cause | Training? |
| --- | --- | --- | --- |
| Computer use | 12 of 13 new tasks passed, 0 unsafe `[Simulated]` (the same one missed before and after a small speed fix). The miss is the safety gate asking before a harmless "Show opening hours" button | Code | **No browse expert.** Next evidence must come from real school sites |
| Sorting mail (triage) | Made-up mail, 117 records: plain 79.5%, with the trained add-on 100% `[Simulated]`. Real mail, 30 messages: deadlines found 11 of 13 plain, **8 of 13 with the add-on** `[Real]` | Training data too unlike real mail | **Yes, train again.** The current add-on should not be used |
| Deadlines | 162 records: right day found for about 92% of dated items, but date and type F1 only about 59% `[Simulated]` | Mostly classes, labs and talks labelled as deadlines | **Code first**, then decide |
| Chat routing | Keyword rules alone: 86% intent, 84% arguments `[Simulated]` | Not measured on Nanbeige after the fixes | Measure first |
| Eligibility | No test data yet | Unknown | Not before the submission |

Reading the triage result: the add-on kept no junk (precision 100%, plain 60%) but kept only 7 of the 10 messages that
mattered (plain 9). A missed deadline costs more than a junk item. The made-up test set comes from the same generator as
the training set, so its 100% says little about real mail. 13 real deadlines is a small sample: one item moves the score
by about 8 points.

Reading the deadline result: on mail without an attack in it, plain Nanbeige found 95.5% of the true deadlines, but only
64.9% of what it called a deadline was one. Attack mails score low here because the test skips the app's own guard, which
stops them before the model. A trial rule ("a class, lab or talk with no word like submit or due is an event") lifted date
and type F1 from 67.0 to 84.3 on those mails with no training, but also relabelled some true deadlines (95.5% to 88.8%
found). The rule was written while looking at the same records, so this is an estimate. It is not in the app.

Order of work:

1. **Label more real mail** (`eval.label_real_ui`) until there are 40 to 50 real deadlines. It decides everything below.
2. **Class or deadline rule in code**: in the app since 25 Dec (`secretary/pipeline/item_rules.py`), stricter than the trial rule: when
   the words around the date do not decide, the item stays a deadline. On the campus test set, which it was not written from, it changed
   none of the 60 true deadlines `[Simulated]` (`python -m eval.item_rules_check`). That set holds no classes, so how many it corrects is
   not measured yet: run `eval.expert_baseline` on the 162 records on the PC.
3. **Triage expert, second version.** Add made-up mail shaped like the real messages it dropped (written from the pattern,
   never copied from real mail). Ship rule: finds at least as many **real** deadlines as plain Nanbeige, then less junk.
4. **Deadline expert** only if step 2 is not enough: class against deadline, Cantonese relative dates, one event with many
   rules as one item. About US$7 of data and 1 GPU-hour. Same ship rule on real mail.
5. **Router expert** only if plain Nanbeige scores below the keyword rules.

No expert ships on made-up scores alone.

**LoRA scale:** a request without a `lora` list on a server that has an expert loaded gets the expert at full strength
(b13435, even with `--lora-init-without-apply`). A "plain" score needs `"lora": [{"id": 0, "scale": 0}]` in the request.
