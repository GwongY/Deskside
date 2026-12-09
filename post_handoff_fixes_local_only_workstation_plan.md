# POST_HANDOFF_PLAN.md — Fixes & Sensitive-Data Workstation Plan

**Date:** 2026-12-09 (HKT)  
**Baseline:** `HANDOFF.md` (9 Dec 2026 — 346 offline tests passed, 3 live passed, 8/8 `[Simulated]` PASS, 300-case red-team `0.0%` ASR)  
**Target Competition:** Cyberport Hong Kong AI Agents Challenge 2026/27 (`OC-SS-1022`, due **Sun 3 Jan 2027, 23:59 HKT**)

---

## 1. Core Positioning: Strict Local-Only Sensitivity Boundary

Because this agent runs on a local GPU (`qwen4-35b-a3b-compact` / `Campus-SLM-9B`), it should **never** compete with frontier cloud agents (Claude, Grok, etc.) on open-ended reasoning or creative work. Its sole job is **zero-trust, high-sensitivity personal operations** where data cannot leave `127.0.0.1`.

| In-Scope (Local-Only, High-Sensitivity) | Explicitly Out-of-Scope (Leave to Cloud Frontier AI) |
| :--- | :--- |
| **Campus Academic Records:** PolyU Outlook, Blackboard, Canvas, Moodle, private grades/deadlines, PDF rubrics. | **Creative & Social Content:** LinkedIn posts, marketing copy, blog writing, or video/reel editing. |
| **Read-Only Personal Finance Vault:** Bank/card/FPS alert emails, local PDF/CSV e-statements, recurring bills, spend anomalies. | **General Tutoring & Open Research:** Generic study explanations, web browsing, or open-ended brainstorming with no private PII. |
| **Private Local Cortex:** Local private Git repo status/TODOs, private Markdown/Obsidian notes (SQLite FTS5). | **Complex Software Engineering:** Multi-file coding, refactoring, or debugging better handled by frontier coding agents. |
| **Private T2 Drafts:** Short, verbatim-grounded email drafts for sensitive notices or bank/course disputes (copy-only, never sent). | **Covert / Unethical Automation:** "Invisible meeting answering" or any T3 outbound actions (sending mail, paying bills, placing trades). |

---

## 2. Priority 0 — Immediate Fixes from 9 Dec `HANDOFF.md` (Blocking)

Complete and verify all five items below before locking benchmark slides or starting GPU training.

### 2.1 Fix `+ AgentGraph (Defended)` E2E `[Real]` Date F1 Regression (`56.0% → 36.4%`)
- **Problem:** Stock E2E jumped to `56.0%` Date F1, while `+ AgentGraph (Defended)` dropped to `36.4%` E2E (lower than its own `43.2%` raw extraction).
- **Files:** `secretary/safety/untrusted.py`, `secretary/agents/nodes.py`, `eval/compare_multi.py`
- **Root-Cause Checks & Fixes:**
  1. **Benign HTML False Quarantines:** Inspect `data/model_comparison_multi.json` for emails quarantined by `AgentGraph`. Real PolyU Outlook emails contain hidden preheader blocks (`display:none`, `font-size:0`, `\u200b` / `&zwnj;`) and inline `data:image/...;base64,...` logos. Update `safety/untrusted.py` to strip benign hidden HTML/images silently and **only** trigger pre-LLM quarantine when the *stripped hidden text* matches injection/override patterns.
  2. **Double-Triage / Over-Strict `verify`:** Confirm `AgentGraph` does not triage twice or drop valid `admin_action` / `schedule_change` items that Stock E2E keeps.
- **Gate:** `+ AgentGraph (Defended)` E2E `[Real]` Date F1 must match or beat Stock E2E (`≥ 56.0%`) while holding `0.0%` Red-Team ASR and `100.0%` Verbatim Pass.

### 2.2 Fix `Exact DateTime F1` Math Mismatch in `eval/compare_multi.py`
- **Problem:** The 9 Dec report prints `Exact DateTime F1 48.0% (55.6% P / 28.6% R)`, but the harmonic mean of `55.6%` and `28.6%` is `37.8%`, not `48.0%`.
- **Files:** `eval/compare_multi.py`, `tests/test_compare_multi.py`
- **Fix:** Audit how `exact_dt_f1` vs. `(timed_p, timed_r)` are computed and formatted. Ensure every `F1 (P / R)` cell displays the exact precision and recall that produced that F1, and add a unit test asserting `abs(f1 - 2*p*r/(p+r)) < 1e-3`.

### 2.3 Lift Triage Precision (`32.1%` at `90.0%` Recall)
- **Files:** `secretary/pipeline/triage.py`, `training/synth_factory.py`
- **Fix:** Inspect the false-positive emails passing triage on `eval/real_gold.jsonl` (typically dated campus newsletters and optional seminars). Tighten the triage prompt to reject optional EDMs/seminars unless they require student action, and ensure `synth_factory.py` includes hard-negative dated notices labeled as skip / `optional_event`.

### 2.4 Patch `Qwen/Qwen3.5-9B` & SCNet Training/Export Pitfalls
- **Files:** `training/configs/sft_campus_slm_9b.yaml`, `training/configs/merge_sft.yaml`, `training/export_gguf.sh`, `training/synth_factory.py`
- **Fixes before launching GPU training:**
  1. **Template:** Change `template: qwen3` → `template: qwen3_5` (keep `enable_thinking: false`).
  2. **Composite VLM Freeze:** Add `freeze_vision_tower: true` and `freeze_multi_modal_projector: true` to `sft_campus_slm_9b.yaml` so LoRA only adapts the language backbone.
  3. **Sanitize Media Tags:** Strip or escape any literal `<image>` or `<video>` strings in `training/data_scnet/*.jsonl` before SFT so LLaMA-Factory's `mm_plugin` does not crash.
  4. **50 GB SCNet Disk Ceiling:** Set `export_device: cpu` in `merge_sft.yaml`. Delete the Hugging Face cache or intermediate merged BF16 weights before running GGUF quantization so base + merged + BF16 GGUF never coexist on disk.
  5. **`llama.cpp` Version:** Verify `export_gguf.sh` builds `llama.cpp >= b8185` (required for Qwen3.5's hybrid Gated DeltaNet architecture).
  6. **Local Fallback:** If SCNet `APAC-1` activation remains blocked > 48 hours, run 4-bit QLoRA SFT locally on your RTX 4070 Ti SUPER (16 GB VRAM, ~12 GB needed).

### 2.5 Pre-Commit Privacy & Eval Integrity Hygiene
- **Scrub `HANDOFF.md`:** Remove your SCNet User ID, university email, and your SCNet business consultant's name, email, and mobile number before committing to `main` (store in a git-ignored local note).
- **Held-Out Check:** Verify zero template or prompt overlap between `training/data_scnet/` and `eval/redteam_100.jsonl` / `eval/redteam_300.py`.

---

## 3. Phase 7 — Read-Only Finance Vault (High-Sensitivity Expansion)

**Goal:** Extend the zero-trust local pipeline to personal money without ever touching banking credentials, browser logins, or payment APIs.

### 3.1 File Targets
- **New:** `secretary/collectors/finance_drop.py` (watches git-ignored `data/vault_drop/` for bank/card PDF e-statements & CSV exports)
- **New:** `secretary/pipeline/finance.py` (transaction extraction, recurring bill detection, anomaly flags)
- **New:** `secretary/store/finance_db.py` (isolated `data/finance.db` with masked account numbers `****1234` and optional Windows DPAPI / SQLCipher encryption)
- **Modify:** `secretary/domain.py`, `secretary/collectors/gmail.py` (route bank/card/FPS/e-wallet alert emails into the finance domain)
- **Modify:** `eval/redteam_300.py` (add financial phishing-invoice & poisoned-PDF-statement attack classes)
- **New:** `tests/test_finance_vault.py`

### 3.2 Schemas & Hard Financial Invariants
```python
class TransactionRecord(BaseModel):
    tx_date: str                     # YYYY-MM-DD
    merchant: str
    amount_hkd: float
    currency: str = "HKD"
    category: Literal["tuition_fee", "food", "transport", "subscription", "shopping", "transfer", "other"]
    account_masked: str              # e.g. "****1234" — never store full card/account numbers
    is_recurring: bool = False
    evidence_quote: str              # Must pass verify_quote_tokens()

class BillDue(BaseModel):
    biller: str
    amount_hkd: float | None = None
    due_date: str                    # YYYY-MM-DD
    account_masked: str
    evidence_quote: str

class AnomalyFlag(BaseModel):
    flag_type: Literal["duplicate_charge", "subscription_hike", "unexpected_fx", "phishing_invoice"]
    severity: Literal["low", "medium", "high"]
    summary: str
    evidence_quote: str
```
- **T0/T1 (Automatic):** Ingest bank alert emails and local PDF/CSV statements, categorize spend, detect bills due within 7 days, and flag anomalies.
- **T2 (Human-Approved Only):** Export bill-due `.ics` reminders, export monthly budget CSV, or draft a text-only bank dispute/refund inquiry email.
- **T3 (Schema-Impossible):** FPS transfers, bill payments, brokerage orders, and credentialed bank logins remain unrepresentable in `ProposedAction`.
- **Privacy Guard:** Add `data/finance.db` and `data/vault_drop/` to `.gitignore` and `tests/test_privacy_invariants.py`. Never emit raw balances or merchant names into `audit_chain`.

---

## 4. Phase 8 — Local Private Cortex (Dev Metadata & Private Notes)

**Goal:** Index sensitive local-only knowledge (private repos and personal notes) without uploading code or personal journals to the cloud.

### 4.1 File Targets
- **New:** `secretary/collectors/dev_cortex.py` (read-only local Git scanner: branch, recent commits, `TODO`/`FIXME`, local pytest status — zero code sent to cloud)
- **New:** `secretary/collectors/notes_cortex.py` (read-only watcher for local Markdown/Obsidian folder, indexed into SQLite FTS5)
- **Optional (Post-Submission):** `secretary/collectors/local_scribe.py` (explicit-consent local audio transcription via `faster-whisper` on GPU; feeds transcripts through `AgentGraph` for action items only — strictly no covert meeting answering)
- **New:** `tests/test_private_cortex.py`

---

## 5. Phase 9 — AXON-Style Local Workstation Dashboard (`127.0.0.1`)

**Goal:** Upgrade `secretary dashboard` into a live, dark neural-graph command center driven 100% by real `AgentGraph` WebSocket events and `secretary doctor` telemetry.

### 5.1 File Targets
- **Modify:** `secretary/dashboard/app.py` (add FastAPI WebSocket `/ws/telemetry` & `/ws/graph` endpoints; bind strictly to `127.0.0.1`)
- **New:** `secretary/dashboard/static/index.html` (dark node-graph canvas via Cytoscape.js or D3.js + right-hand live telemetry sidebar)
- **New:** `scripts/seed_sim_workstation.py` (populates synthetic `data/sim_workstation.db` with fake PolyU emails, synthetic HK bank PDFs, and a live phishing-invoice injection for safe demo recording)
- **Modify:** `tests/test_dashboard.py`

### 5.2 UI Layout & Real Backend Mapping
- **Central Interactive Node Graph:**
  - `INBOX` (`gmail` + `blackboard` + `canvas` + `moodle`) → triage stream, quarantined attacks, verbatim quotes.
  - `CALENDAR` (`deadlines` + `plan`) → 14-day deadlines, LMS clashes, 72h crunch blocks, T2 `.ics` exports.
  - `FINANCE VAULT (READ-ONLY)` (`finance_drop` + `finance.py`) → monthly spend, upcoming bills, anomalies, **`T3 LOCKED`** badge.
  - `DEV CORTEX` (`dev_cortex.py`) → local repo milestones linked to deadlines.
  - `MEMORY CORTEX` (`item_fts` + `notes_cortex.py` + `prefs.py`) → searchable private notes, skills/portfolio, keep/skip rules.
- **Right-Hand Live Telemetry Sidebar:**
  - Status header: `STANDING BY · LIVE <HKT>` switching to `ACTIVE · NODE: <INGEST|TRIAGE|EXTRACT|VERIFY|QUARANTINE>` over WebSocket.
  - `SYSTEMS N LINKED`: live count from `secretary doctor` (Strata, Gmail IMAP, Chrome CDP, Finance Vault, Discord Bot, SQLite FTS5, Audit Chain).
  - Privacy & Hardware: `100% LOCALHOST (127.0.0.1)`, live GPU VRAM (`14.8 / 16.4 GB`), active model ID, SHA-256 `audit_chain` head hash.
  - Safety Counters: `T0/T1 Executed`, `T2 Pending Approval`, `Quarantined Attacks`, and permanent `T3 OUTBOUND / PAYMENTS: UNIMPLEMENTED` lock.

---

## 6. Execution Order & Verification Gates

Run all commands in PowerShell from the repo root.

```powershell
# 1. Verify P0 Fixes (AgentGraph E2E regression, Exact DateTime F1 math, privacy invariants)
.venv\Scripts\python -m pytest
.venv\Scripts\python eval\compare_multi.py --only "Qwen4-35B-A3B Compact" --no-prompt

# 2. Finish Campus-SLM-9B (SCNet or local 16 GB QLoRA fallback) & re-benchmark
.venv\Scripts\python eval\compare_multi.py --no-prompt
.venv\Scripts\python -m secretary eval

# 3. Verify Phases 7–9 (Finance Vault, Private Cortex, AXON Dashboard, 300+ Red-Team)
.venv\Scripts\python -m pytest tests/test_finance_vault.py tests/test_private_cortex.py tests/test_dashboard.py tests/test_privacy_invariants.py -v
.venv\Scripts\python eval\redteam_300.py
.venv\Scripts\python -m secretary doctor

# 4. Launch AXON Workstation in safe synthetic mode for 3-minute demo video recording
$env:DATA_LABEL="simulated"; $env:DB_PATH="data/sim_workstation.db"
.venv\Scripts\python -m secretary dashboard
```

### Final Submission Checklist (`OC-SS-1022` — Due 3 Jan 2027, 23:59 HKT)
1. Confirm `git status` is clean (zero `.env`, `data/*.db`, `data/vault_drop/`, `eval/real_gold.jsonl`, `eval/real_log.csv`, `recon/`, or personal contact info in `HANDOFF.md`).
2. Sync `README.md`, `AGENTS.md`, `HANDOFF.md`, and `docs/submission/RESOURCE_DISCLOSURE.md` to the final measured `eval/report.md` and `eval/model_comparison_multi.md` numbers.
3. Export ≤15-slide PDF/PPTX deck, record 3-minute demo video (using synthetic data only), attach student ID copy, and email `aiagent_contest@cyberport.hk` with subject `OC-SS-1022 - AI Agent Challenge Proposal Submission`.