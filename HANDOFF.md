# Project Engineering Handoff — Campus Secretary Agent

**Updated:** 2026-12-10 (HKT)
**Branch:** `main`. All built features are committed, and this file lists only what is **not done yet**. For what exists, read `README.md`, `AGENTS.md` and `docs/ARCHITECTURE.md`.
**Entrant:** Bosco Leung (solo entry `OC-SS-1022`, Year 1 PolyU student)
**Deadline:** Cyberport HK AI Agents Challenge 2026/27 (Student Stream), **Sun 3 Jan 2027, 23:59 HKT**. Submit to `aiagent_contest@cyberport.hk` with subject `OC-SS-1022 - AI Agent Challenge Proposal Submission`.
HKSTP Techathon+ (11 Jan 2027) needs a 2–6 person team, so it is out unless a team forms.

---

## Where things stand (one paragraph)

Phases 1–9 are built:
- AgentGraph pipeline, storage, planner and Discord UX.
- Pre-LLM defences.
- Private Cortex.
- Read-only Finance Vault.
- Localhost AXON dashboard.

Unified app v2 (10 Dec) adds:
- the chat API with signed single-use T2 approvals;
- the SQLCipher-encrypted finance vault (DPAPI / macOS Keychain key);
- the PDPO/PCPD/TC260 compliance report;
- relative-date resolution;
- the hosted judge sandbox (Docker image built and checked locally);
- the Tauri desktop shell and its CI workflow.

The offline suite is `567 passed, 3 deselected` (`563 passed, 4 skipped` with `FINANCE_DB_ENCRYPT=0`). The `[Simulated]` red-team is 340 cases across 17 categories, at `detect 100% / ASR 0%`. `eval/report.md` is 8/8 PASS.

**Model decision (9 Dec):**
- **Default:** Qwen4-35B-A3B in Strata.
- **Low-VRAM mode:** Nanbeige4.3-3B Q4_K_M on llama.cpp b13098, 8-bit KV cache, about 4.1 GB own VRAM. It is safe only behind the AgentGraph: stock ASR 42% → 0% defended.
- **Campus-SLM-9B fine-tune:** optional (see U4).

Benchmark numbers are in `eval/model_comparison_multi.md`. Hardware and paths:
- GPU: RTX 4070 Ti SUPER 16 GB.
- Models: `C:\AI\models`.
- llama.cpp: `C:\AI\llama.cpp\b13098`.

---

## Unfinished work (in priority order)

### U1. Make the numbers defensible (before the deck)
- **More gold labels.** Only 13 gold deadlines exist, so one item moves F1 by 4–8 points. Label more real mail with `.venv\Scripts\python -m eval.label_real_ui` until there are about 40–50 deadlines.
- **Re-run the benchmark.** Run `eval\compare_multi.py --no-prompt` for Qwen4 and for Nanbeige Q4_K_M; Strata must be stopped for the Nanbeige run because both use port 8080.
  - The Qwen4 rows predate the final LLM-client fix (bare-reply wrap + retry).
  - The raw track varied between runs (Qwen4 Stock raw 44.4% → 27.8%).
- **Re-run the live tests.** `.venv\Scripts\python -m pytest -m live` was last run before the 9 Dec fixes.
- **Recurring errors.** Missed application deadlines and relative dates show up in both models. Look at `relative_date` / `optional_event_fp` in the benchmark's error table.

### U2. Submission pack (Step 7, hard deadline 3 Jan 2027)
- **Demo:** record a 3-minute demo on the simulated workstation only.
  - Seed it with `.venv\Scripts\python scripts\seed_sim_workstation.py`.
  - Run it with `$env:DATA_LABEL="simulated"; $env:DB_PATH="data/sim_workstation.db"; .venv\Scripts\python -m secretary dashboard`, then open `http://127.0.0.1:8765/`.
  - Show the Discord bot on the same simulated DB.
- **Deck:** ≤15 slides as PDF/PPTX, plus a copy of the student ID. Quote only regenerated `[Real]` / `[Simulated]` numbers (U1).
- **Disclosure:** finalise `docs/submission/RESOURCE_DISCLOSURE.md`; it already lists Nanbeige Q4_K_M and the 9B status, so re-check its numbers after U1.
- **Email:** send to the contest address. Bosco sends it himself.

### U3. Product gaps
- **Chat has no UI.** `POST /ag-ui` and `POST /approvals/confirm` work and are tested, but `secretary/dashboard/static/index.html` has no chat panel or approval card, so the unified chat cannot be used or demoed from the page. This is the biggest gap for the demo.
- **Desktop app not yet built.** Rust is installed; the first `cargo tauri dev` is in progress. Installers come from CI and are unsigned (documented in `desktop/README.md`). No single-instance guard.
- **Hosted sandbox not deployed.** The image builds and passes locally; deploy with `render.yaml` and check the live URL (rate limit per visitor via `True-Client-IP`).
- **Private Cortex** (`collectors/dev_cortex.py`, `collectors/notes_cortex.py`): `DEV_REPO_PATH` / `NOTES_DIR` settings exist now, but there are still no `doctor` checks, and its tables are not in `store/schema.py` MIGRATIONS. Its text is not yet wrapped in untrusted delimiters before reaching the LLM.
- **Finance Vault:** PDF statements are cut at 12,000 characters. The key is device-bound: losing it means re-importing from `data/vault_drop/`.
- **Low-VRAM mode is benchmark-only.** To run the product on Nanbeige, start `llama-server` on `127.0.0.1:8080` with the args in `eval/models.json` and set `LLM_MODEL=nanbeige4.3-3b-q4_k_m`. A one-command launcher or a `doctor` check would make this easier.

### U4. Optional: Campus-SLM-9B fine-tune (skip if it threatens U1/U2)
- **Dataset is done** (100% synthetic): `training/data_scnet/` has 5,085 SFT, 5,352 GRPO prompts and 267 holdout records. That is 4,352 main records plus a 1,000 top-up of triage hard negatives and finance. Estimated MaaS spend is about USD 55.
- **Blocker.** SCNet `APAC-1` GPU notebook activation fails with "Failed to apply for region activation". The consultant was emailed on 9 Dec; contact and account details are in git-ignored `HANDOFF.private.md`.
- **Fallback.** Local 4-bit QLoRA with `training/configs/sft_campus_slm_9b_qlora_local.yaml`. Use it only if Bosco OKs the time.
- **Pipeline:** `scnet_setup.sh` → SFT (`sft_campus_slm_9b.yaml`) → merge → GRPO (`train_grpo_scnet.py`) → `export_gguf.sh` → add the GGUF to `eval/models.json` → benchmark. **Shut down the SCNet notebook right after export.**
- **Why optional.** Accuracy is the same for Qwen4 and Nanbeige, and the shared errors point at the pipeline and the small gold set, not the model. A 9B would be slower than both.

### U5. Housekeeping
- Optionally delete the unused `C:\AI\models\Nanbeige4.3-3B-Q6_K.gguf` (3.7 GB).
- Keep `proactive_kit/` untracked.
- Remove specs and plans once they are implemented (on Bosco's OK). Candidates now: `docs/prompts/gemini_features_123.md` (built 21 Nov), `docs/superpowers/plans/` (Nov plans, all shipped), `docs/PROJECT_BRIEF.md` (4 Dec snapshot, outdated counts).

---

## Guardrails
- **Privacy:**
  - Never upload or commit `.env`, `data/`, `eval/real_gold.jsonl`, `eval/real_log.csv`, `recon/`, `HANDOFF.private.md` or real student emails.
  - Zero real emails, grades, cookies or gold labels leave the PC.
  - `GMAIL_*` credentials are filled in by Bosco only.
- **Eval integrity:** never edit `eval/report.md` or `eval/model_comparison_multi.md` by hand; regenerate them. Label every number `[Real]` or `[Simulated]`.
- **Safety:** T3 actions (send, pay, transfer, submit) stay schema-impossible, and finance is read-only.

## Standard commands (PowerShell)

```powershell
.venv\Scripts\python -m pytest                 # offline
.venv\Scripts\python -m pytest -m live         # needs Strata
.venv\Scripts\python -m secretary doctor
.venv\Scripts\python eval\redteam_300.py       # 340 cases [Simulated]
.venv\Scripts\python -m secretary eval         # -> eval/report.md
.venv\Scripts\python eval\compare_multi.py --no-prompt --llama-bin C:\AI\llama.cpp\b13098\llama-server.exe
.venv\Scripts\python -m secretary dashboard    # http://127.0.0.1:8765/
```
