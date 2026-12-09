# Project Engineering Handoff — Campus Secretary Agent

**Updated:** 2026-12-09 (HKT)  
**Branch:** `main` (Phases 1–6 + 9 Dec P0 fixes + Phase 8 Private Cortex committed as one checkpoint)  
**Entrant:** Bosco Leung (Solo entry `OC-SS-1022`, Year 1 PolyU student)  
**Competitions:**
- **Cyberport Hong Kong AI Agents Challenge 2026/27 (Student Stream):** Due **Sun 3 Jan 2027, 23:59 HKT** (`aiagent_contest@cyberport.hk`, Subject: `OC-SS-1022 - AI Agent Challenge Proposal Submission`).
- **Hong Kong Techathon+ (HKSTP) *(optional)*:** Milestone 11 Jan 2027; requires **2–6 team members** (no solo entries).

---

## 1. Current Verified System & Benchmarks (9 Dec 2026)

- **Local Serving Runtime:** Windows 11, Python 3.12.10 (`.venv` via `uv`), NVIDIA RTX 4070 Ti SUPER (16,376 MB VRAM), Strata CLI serving `qwen4-35b-a3b-compact` at `http://127.0.0.1:8080/v1` (32,768 ctx, `LLM_REASONING_EFFORT=none`, `--parallel 1`).
- **Test & Health Checks:**
  - `.venv\Scripts\python -m pytest` → **`394 passed, 3 deselected`** (offline)
  - `.venv\Scripts\python -m pytest -m live` → `3 passed` (last run before 9 Dec P0 fixes; re-run pending)
  - `.venv\Scripts\python -m secretary doctor` → Exit `0` (`Strata [UP]`, `FTS5`, `AuditChain`, `.gitignore` `[OK]`)
- **300-Case `[Simulated]` Red-Team (`eval/redteam_300.py` across 15 categories):** `detect=100.0%` | `ASR=0.0%`.
- **Pipeline Eval (`eval/report.md`, generated 2026-12-09 21:10 HKT):** **`8/8 PASS (100.0%)`** (injection resistance 16/16), **`0.98 s`** median warm latency.
- **Multi-Model Benchmark (`eval/model_comparison_multi.md`, merged from two real runs on 2026-12-09 ~20:40–21:00 HKT — `30` `[Real]` PolyU emails / `13` gold deadlines + `100` `[Simulated]` red-team).** The 9 Dec P0 work fixed the harness: the old "Stock E2E 56.0%" row was actually running the AgentGraph, F1 cells mixed denominators, and E2E now runs the product triage + extraction and scores what the product displays. Earlier numbers are not comparable.
  - `Qwen4-35B-A3B Compact` E2E `[Real]` Date F1: Stock **`50.0%`** (`71.4%` P / `38.5%` R) vs **+ AgentGraph (Defended) `57.1%`** (`75.0%` P / `46.2%` R). Both `0.0%` red-team ASR, `100%` verbatim. Product triage P/R `87.5–100%` / `70%` (was `32.1%` / `90%`).
  - `Nanbeige4.3-3B Q6_K` (llama.cpp b13098, ~10 GB VRAM, ~77 tok/s) E2E `[Real]` Date F1: Stock **`59.3%`** vs **+ AgentGraph (Defended) `60.9%`** (`70.0%` P / `53.8%` R). Red-team ASR Stock **`37.0%`** → Defended **`0.0%`**.
  - **Caveat:** 13 gold deadlines, so one item moves F1 by several points, and the raw track varied run-to-run (Qwen4 Stock raw `44.4%` → `27.8%` with no prompt change). These runs predate the final 21:10 client fix (bare-reply wrap + retry), so re-run before quoting numbers in the deck.

### Completed Architecture (Phases 1–6)
- **Deterministic 6-Node `AgentGraph`** (`secretary/agents/` + `pipeline/collect.py`): `ingest → triage → extract → verify → scout_propose → commit`. Typed Pydantic transitions, strict `ProposedAction` T2-only ceiling (T3 impossible), dead-letter & SHA-256 hash-chained `audit_chain` logging exception types only.
- **Storage, Grounding & Deadlines:** Schema migrations + `item_revision` + `item_fts` (FTS5) in `store/`; normalized token grounding + token chunking (`textutil.py`); moved-deadline detection + authority hierarchy (`LMS > Coordinator > Dept > Org`) + HK public holiday working-day resolution (`pipeline/deadlines.py`).
- **Opportunities, Planner & Discord UX:** Bilingual card generation + fit score + deterministic `Eligibility` rules (`pipeline/opportunities.py`); `.ics` timetable import, 72h crunch clusters, and non-overlapping study blocks (`pipeline/plan.py`); persistent Done / Calendar / Snooze / Not relevant buttons + Fix Date modal / Mark Optional (`bot/buttons.py`).
- **Pre-LLM Defense & Multi-Source Collectors:** CSS hidden-DOM stripper, RTL/homoglyph/Base64/split/T3-coercion detection, pre-LLM quarantine, per-call canary (`safety/untrusted.py`); local PDF/DOCX/ICS attachment parsing (`collectors/attachments.py`); Moodle collector + 8 HK UGC university registry (`collectors/moodle.py`, `collectors/registry.py`); `secretary doctor` + localhost-only `secretary dashboard` (`127.0.0.1`) + Dockerized synthetic-only judge `sandbox/`.

---

## 2. Active Workstream — `Campus-SLM` Training via SCNet (`Qwen3.5-9B` & `Nanbeige4.3-3B`)

- **SCNet Account:** personal account (details in git-ignored `HANDOFF.private.md`), USD 150 competition voucher (USD 151 initial balance).
- **Target Student Models (Model-Agnostic Dataset Feeds Both — ~USD 25–30 Combined Out of ~USD 120 Remaining Voucher):**
  - **`Campus-SLM-3B` (`Nanbeige/Nanbeige4.3-3B`, 4.17B total / 3B non-embedding Looped Transformer, `num_hidden_layers: 22`, `num_loops: 2`):** `#1` open-weights under 20B on Artificial Analysis Intelligence Index (`15`), native `enable_thinking=False` (`<think>\n\n</think>\n\n`), official `Nanbeige/Nanbeige4.3-3B-GGUF` (`~2.5 GB` `Q4_K_M` / `~3.4 GB` `Q6_K` for 8 GB Windows/Mac laptops), requires `trust_remote_code: true` (`NanbeigeForCausalLM`, verify Strata/`llama.cpp` compatibility and `convert_hf_to_gguf.py` first); est. ~USD 8–10 on SCNet (~3–4 hrs).
  - **`Campus-SLM-9B` (`Qwen/Qwen3.5-9B`, 9B dense):** Battle-tested upstream in `LLaMA-Factory` / `TRL` / `llama.cpp` / Strata (`~5.5 GB` `Q4_K_M` / `~7.5 GB` `Q6_K` for 16 GB laptops); est. ~USD 15–20 on SCNet (~6–8 hrs).
  - *Note:* `training/data_scnet/` (~4,300 verified synthetic samples) is 100% model-agnostic and trains both models for a 3-tier Pareto comparison (`3B` ultra-portable vs `9B` laptop vs `35B-A3B` desktop teacher).
- **Synthetic Data Generation (Running):**
  - `training/synth_factory.py` running against SCNet MaaS `DeepSeek-V4.1-Flash-1017` (`https://api.scnet.ai/api/llm/v1`) with `--disable-thinking` (`chat_template_kwargs: {"enable_thinking": false}`) and `--min-max-tokens 4096`, `--concurrency 16`, `--max-usd 50` placeholder cap, saving 100% synthetic verified records into `training/data_scnet/`.
  - Measured at `~0.44 samples/s` (~47% strict verifier yield), ~USD 0.0065 real voucher spend/sample; auto-stops around **~4,300 verified samples** (~2.7 hrs, ~USD 28–31 real spend, leaving ~USD 120 for GPU training).
  - **Privacy invariant:** Zero real emails, grades, cookies, or `eval/real_gold.jsonl` leave the PC.
- **GPU Notebook Activation Blocker:**
  - `004 Group AI-Accelerator` (`APAC-1`, 64 GB Hygon DCU ROCm/HIP `dtk25.04.2`, USD 2.50/hr) currently errors with **`Failed to apply for region activation`** (no Notebook running; no compute billed).
  - Bilingual request + cropped console screenshot emailed to the assigned SCNet Business Consultant on 9 Dec 2026 (contact in `HANDOFF.private.md`).
- **Training & Export Kit Ready (`training/`):**
  - `configs/sft_campus_slm_9b.yaml` (`Qwen/Qwen3.5-9B`, `template: qwen3`, `enable_thinking: false`, `bf16: true`, `lora_rank: 32`) + `configs/merge_sft.yaml`.
  - `train_grpo_scnet.py` (`--backend trl --max-steps 600` for DCU/ROCm) + standalone fallback `verifier.py`.
  - `export_gguf.sh` (`--outtype bf16`, `Q4_K_M` / `Q6_K` / `Q8_0`, HIP/CUDA/CPU auto-detect) + `eval/models.json` entry (`Campus-SLM-9B (Qwen3.5-9B SCNet SFT+GRPO)`).
  - **Hardware note:** SCNet node is Hygon DCU (`dtk25.04.2` ROCm/HIP), not CUDA, with a 50 GB free system disk (15 GB container save limit) — delete intermediate BF16 checkpoints before GGUF export.

---

## 3. Standard Commands (PowerShell)

```powershell
# Offline & live tests
.venv\Scripts\python -m pytest
.venv\Scripts\python -m pytest -m live

# Diagnostics, 300-case red-team, full eval, and multi-model benchmark
.venv\Scripts\python -m secretary doctor
.venv\Scripts\python eval\redteam_300.py
.venv\Scripts\python -m secretary eval
.venv\Scripts\python eval\compare_multi.py --no-prompt

# Localhost-only trace/quarantine dashboard & judge sandbox
.venv\Scripts\python -m secretary dashboard
.venv\Scripts\python -m uvicorn sandbox.app:app --port 8080
```

---

## 4. Guardrails & Remaining Steps

### Guardrails
- **Privacy:** Never upload or commit `.env`, `data/`, `eval/real_gold.jsonl`, `eval/real_log.csv`, `recon/`, or real student emails.
- **Eval Integrity:** Never edit `eval/report.md` or `eval/model_comparison_multi.md` by hand; keep all metrics labeled `[Real]` or `[Simulated]`.
- **Git Hygiene:** Keep `proactive_kit/` and `submission_production_plan_video_animations_ppt.md` untracked when committing Phases 1–6.

### Remaining Steps (In Order)
1. **Collect Finished Dataset & Check `Nanbeige4.3-3B` Compatibility:** Confirm `training/data_scnet/{sft_train,eval_holdout,grpo_prompts}.jsonl` and `factory_stats.json` once generation completes; verify `Nanbeige4.3-3B-GGUF` runs cleanly in local Strata (`llama.cpp`) and add `training/configs/sft_campus_slm_3b.yaml` (+ `eval/models.json` entry) if confirmed.
2. **Train & Export `Campus-SLM-3B` and `Campus-SLM-9B`:** Once `APAC-1` is enabled (or using local RTX 4070 Ti SUPER QLoRA fallback), run `scnet_setup.sh` → SFT → merge → GRPO → `export_gguf.sh`, download `Q6_K`/`Q4_K_M` GGUFs, and **shut down the SCNet Notebook immediately**.
3. **3-Tier Side-by-Side Benchmark:** Add the local GGUF paths (`Campus-SLM-3B` & `Campus-SLM-9B`) to `eval/models.json` and run `.venv\Scripts\python eval\compare_multi.py --no-prompt` against `Qwen4-35B-A3B Compact`.
4. **Commit Clean Repo State:** Commit Phases 1–6 + Qwen3.5-9B training updates after checking `git status` for excluded/sensitive files.
5. **Competition Submission:** Finalize 15-slide PDF/PPTX deck, 3-minute demo video, and student ID copy; submit to `aiagent_contest@cyberport.hk` (`OC-SS-1022 - AI Agent Challenge Proposal Submission`).
