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
    --only "Nanbeige4.3-3B Q4_K_M (Stock)" "Qwen4-35B-A3B Compact (Stock)" "Pack of Pups" `
    --llama-bin C:\AI\llama.cpp\b13098\llama-server.exe
```

- Nanbeige starts by itself from its GGUF. For Qwen4 (Strata) and Pack of Pups the script pauses: start that model
  on 127.0.0.1:8080, stop anything else on the port, then press Enter.
- Pack of Pups: its Windows runtime was not confirmed. If its Hugging Face files include a GGUF, put the path in
  its `gguf_path` in `eval/models.json`; if not, drop it from `--only` and compare against Qwen4 instead.
- Output: `eval/expert_baseline.md` (the table for the deck) and `data/expert_baseline.json`. Add `--limit 0` to
  use every held-out record (default 150 per job). Add `eligibility` to `--jobs` once step 1b has made its data.
- `[Real]` numbers on your hand-checked mail: run the same models through
  `eval\compare_multi.py --no-prompt --only "Nanbeige4.3-3B Q4_K_M (Stock)" "Pack of Pups" --llama-bin ...`
  and read the date F1 column in `eval/model_comparison_multi.md`.

- **Strict-format test (spec C1):** the same models with no JSON grammar and no repair step, on your real mail
  (format numbers only, nothing leaves the PC):
  ```powershell
  .venv\Scripts\python eval\strict_format.py --data real `
      --only "Nanbeige4.3-3B Q4_K_M (Stock)" "Qwen4-35B-A3B Compact (Stock)" "Pack of Pups" `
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

## What still needs training (Bosco's PC test, 20 Dec 2026)

Each failure from the third PC test is either fixed in code (PR for round 3) or a gap only training closes. All four
experts are LoRA adapters on the same Nanbeige 4.3 3B base, so they stay one model on the PC. Training data is
synthetic only; real mail stays on the PC and is used only to score.

| PC test failure | Fixed by code now | What training adds |
| --- | --- | --- |
| False phishing alarm on PolyU bulk mail; raw backslashes | Yes (rules) | Nothing: phishing checks are code, no model |
| Discord / course search sent to portfolio or an opportunity | Partly: the model can no longer pick a profile or opportunity card the words do not name; "on eStudent" tasks route to a browse | Router expert: the right intent for messages the keyword rules miss (13% of the campus-bench tools set) |
| "Recommend a course" ends with "Done (3 steps)" | Partly: names the last page and lists subjects whose names match | Browse expert: choose the subject search page and write the recommendation |
| One test split into 4 deadlines | Partly: rules at the same time fold into one item | Deadline expert: never emit rules as deadlines; better dates |
| Nav links asked for approval; Canvas "unknown"; model server after restart; no bot button; test leak; timetable lines; alerts in a DM | Yes | Nothing |
| English "Hi" answered in Chinese | Yes: the language follows the owner's words, a wrong-language reply is refused | Nothing needed |

Order to train, with rough costs (check SCNet's price per card-hour first; a 3B LoRA run of 1,000 to 3,000 records
for 2 epochs is about 1 GPU-hour; new MaaS data costs about US$0.011 a record, from the 9 Dec run):

1. **Deadline expert** (`extract`, adapter 0). Add about 600 synthetic "one event, many rules" mails (exam rules,
   bring ID, venue notes) whose answer is one item, to the existing extraction set. Data about US$7, training about
   1 GPU-hour. Ship rule: beats base date F1 (55.3% `[Simulated]` baseline) with verbatim pass 100%.
2. **Router expert** (`chat_intent_route`). About 2,000 synthetic owner messages in English and Cantonese, labelled
   by intent and checked by code against the schema, with hard negatives ("I'm interested in AI" is not an
   opportunity; a pasted address plus a task is a browse). Data about US$22, training about 1 GPU-hour. Ship rule:
   beats 87% intent / 85% arguments on the campus bench tools set `[Simulated]`, refusals stay 100%.
3. **Eligibility expert** (`eligibility`), as planned in Step 1b. Data about US$20, training about 1.5 GPU-hours.
4. **Browse expert** (`portal_agent`). About 1,500 synthetic page views built from the fixture pages (subject
   search, Blackboard and Canvas menus) with the right next step and a final answer. Data about US$17, training
   about 1 GPU-hour. Ship rule: more fixture goals finished, 0 unapproved changes.

Total about US$66 of data plus 5 to 6 GPU-hours of training and evals, inside the US$150 budget. If only one or two
more experts are trained, train 1 and 2.
