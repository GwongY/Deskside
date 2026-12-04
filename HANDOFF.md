# Project Engineering Handoff — Campus Secretary Agent

## 0. Latest: Cyberport upgrade pack (4 Dec 2026)

Four workstreams from the 4 Dec handoff are in the repo. The offline suite passes (279 tests,
15 of them new). Competition: OC-SS-1022, due **Sun 3 Jan 2027, 23:59 HKT**.

### 0.1 What was added

| Workstream | Files | State |
| :--- | :--- | :--- |
| **A. Agent state machine** | `secretary/agents/` (`state.py`, `graph.py`, `nodes.py`), `tests/test_agent_graph.py` | Done and tested. **Not wired into the live pipeline yet** (see 0.4). |
| **B. SCNet training** | `training/verifier.py`, `synth_factory.py`, `train_grpo_scnet.py`, `scnet_setup.sh`, `export_gguf.sh`, `configs/*.yaml`, `data_scnet/dataset_info.json` | Code only; nothing has been run. Only `verifier.py` is covered by tests. |
| **C. Local benchmark** | `eval/redteam_100.py` → `eval/redteam_100.jsonl` (generated), `eval/label_real.py`, `eval/models.json`, `eval/compare_multi.py`, `tests/test_compare_multi.py` | Red-team set generated; no model has been run on it yet. |
| **D. Judge sandbox** | `sandbox/app.py`, `sandbox/index.html`, `sandbox/Dockerfile`, `tests/test_sandbox.py` | Runs locally; all three tabs checked in a browser. Not hosted anywhere. |

**How the agent graph works:** ingest → triage → extract → verify → scout_propose → commit.
- It is a fixed sequence of typed (Pydantic) states. Each node declares which nodes may come next, and the highest permission tier it may use.
- T3 actions (sending, submitting) can't be expressed at all: `ProposedAction` only accepts T2.
- Every evidence quote must appear word for word in the source text, or the item is dropped.
- A deadline from email is checked against the LMS record. A clash becomes `conflict_with_lms`.
- Hidden HTML, zero-width text and injection phrases move the item to quarantine.
- Failed nodes retry with backoff, then go to a dead-letter record. Audit and dead-letter records store the exception type only, never message text.

### 0.2 Where the code differs from the 4 Dec handoff, and why

1. **New file name for the benchmark.** The handoff would have replaced `eval/compare_models.py`, the 27B-vs-9B comparison behind `eval/model_comparison.md`, and broken `tests/test_compare_models.py`. The new harness is `eval/compare_multi.py`.
   - It writes `eval/model_comparison_multi.md`.
   - Its JSON goes to `data/model_comparison_multi.json`, which is git-ignored because it holds course codes and due dates from real mail.
2. **No fake 100% scores.** With no real answer key, the report prints `n/a` for the [Real] columns instead of 100%.
3. **Bugs in the pasted code that were fixed:**
   - URLs had turned into Markdown links (`"[http://…](http://…)"`), breaking the localhost check and the health URL.
   - Two `source="outlook"` strings were syntax errors.
   - In the Dockerfile, an unquoted `pydantic>=2.7.0` would have redirected output instead of installing pydantic.
4. **Smaller changes:**
   - `label_real.py` opens the database read-only.
   - The sandbox's "Approve T2" button looks the action up by its number instead of putting JSON in an HTML attribute.
   - `pyproject.toml` has optional extras `sandbox` (fastapi, uvicorn) and `bench` (openai). They are installed in `.venv` with `uv` (the venv has no pip).
5. **`.gitignore`:** now covers `eval/real_gold.jsonl`, `training/data*/*` (except `data_scnet/dataset_info.json`) and `training/outputs/`.

### 0.3 Commands

Run these in PowerShell from the repo root.

```powershell
# Offline tests (no LM Studio, Discord or network)
.venv\Scripts\python -m pytest

# Judge sandbox -> http://127.0.0.1:8080
.venv\Scripts\python -m uvicorn sandbox.app:app --port 8080

# Rebuild the 100-case red-team set [Simulated]
.venv\Scripts\python eval\redteam_100.py

# Label real mail (Bosco only; writes eval/real_gold.jsonl, git-ignored)
.venv\Scripts\python eval\label_real.py --db data\secretary.db --limit 40

# Benchmark (needs the model loaded in LM Studio, or a gguf_path in eval/models.json)
.venv\Scripts\python eval\compare_multi.py --only Qwen3.8 Inkling
```

### 0.4 Still to do (in order)

1. **Label real mail.** Run `label_real.py` on about 40 mails. Without this there are no [Real] extraction numbers.
2. **Run the benchmark.** Run `compare_multi.py` on the 9B (and Inkling, if it is wanted). Only quote numbers from its generated report.
3. **Run the Inkling smoke test.** Start llama-server with the Inkling model, then run `synth_factory.py --smoke --base-url http://127.0.0.1:1234/v1 --out-dir training/data_smoke`. This costs nothing and checks the factory's yield before SCNet money is spent.
4. **SCNet training (optional).** It spends the US$150 voucher and needs an SCNet API key in the environment, set by Bosco. Upload `training/` only: no real mail, `data/` or `real_gold.jsonl`. Steps: setup → factory → `llamafactory-cli` SFT and merge → `train_grpo_scnet.py` → `export_gguf.sh`. Then add the GGUF to `eval/models.json` and rerun step 2.
5. **Wire the agent graph into the pipeline (optional).** Implement the five ports over `prefs.py`, `llm/`, `safety/allowlist.py` and `store/repo.py`, then call `build_campus_agent_graph` from `pipeline/collect.py`. Until this is done, describe the graph in the proposal as the verification architecture shown in the sandbox, not as the live pipeline.
6. **Fix the stale model default.** `secretary/config.py` still defaults `llm_model` to `qwen3.8-27b`. `.env` overrides it with the 9B.
7. **Host the sandbox (optional).** Hosting it publicly gives judges a link they can open. The Dockerfile is ready. It serves synthetic data only; the live-LLM mode is off unless `SANDBOX_LLM_URL` is set.
8. **Submit.** Proposal PPT, demo video, and a student ID copy to aiagent_contest@cyberport.hk. Subject: `OC-SS-1022 - AI Agent Challenge Proposal Submission`.

---

## Earlier status (19–20 Nov 2026)

**Date:** 2026-11-19  
**Branch:** `main`  
**Updated:** 20 Nov 2026 (eval rewritten so every metric is measured).  
**Author / Entrant:** Bosco Leung (Solo entry, Year 1 PolyU student)  
**Target Competitions:**
1. **Cyberport Hong Kong AI Agents Challenge 2026/27** (Student Stream, Deadline: 3 Jan 2027)
2. **Hong Kong Techathon+ (HKSTP)** (Milestone: 11 Jan 2027, Note: requires $\ge 2$ members)

---

## 1. System Implementation Status

All 5 core development plans are implemented, verified, and backed by automated tests:

| Phase | Subsystem | Delivered Features | Test Coverage |
| :--- | :--- | :--- | :--- |
| **Plan 1** | Foundation & DB | SQLite schema, Pydantic settings, local LLM client (LM Studio / Qwen 27B), Discord bot core with slash commands (`/today`, `/week`, `/digest`, `/done`, `/pause`, `/resume`, `/status`). | 32 tests |
| **Plan 2** | Browser Collectors & Promo Filter | Playwright CDP browser connector (Blackboard Ultra & Canvas on port 9333), Gmail collector (read-only IMAP with an app password; runs once Bosco adds the password to `.env`), rule-based promo filter, run on mail before the LLM, with owner keep/skip lists and a Discord-editable routine (`/interests`, `/routine`, `/skipped`). | Offline tests |
| **Plan 3** | Security, Tiers & Scout | 4-tier permission model (T0–T3), random-tag delimiter injection guard, opportunity scout (`pipeline/scout.py`), Section 9 showcase checks on the saved handbooks. | Offline tests |
| **Plan 4** | Planner, Actions & Portfolio | T2 human-in-the-loop actions (`.ics` calendar export, draft query text), workload planner (clash detection & study blocks), portfolio logger, Discord commands (`/opps`, `/opp`, `/plan`, `/profile`, `/portfolio`). | Offline tests |
| **Plan 5** | Benchmark & Evaluation | `eval/runner.py` (rewritten 20 Nov: every metric measured with the real pipeline and local model), `python -m secretary eval`, generated `eval/report.md`. | Offline tests with a fake LLM |

Run `.venv\Scripts\python -m pytest` for the current test count.

---

## 2. Real-World Dogfooding & Recon Status

- **PolyU Outlook:** Auto-forwards to Bosco's Gmail, so Gmail is the mail source. The Gmail collector reads over read-only IMAP once `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` are in `.env`; so far no real mail has gone through the pipeline, and `eval/real_log.csv` is empty.
- **PolyU Blackboard Learn Ultra & Canvas LMS:**
  - Browser profile initialized on Chrome CDP port 9333.
  - Page DOM structures parsed and fixtures verified.
  - Canvas Calendar feed URL extracted.
  - `recon/` folder ignored in `.gitignore` to guarantee personal student data never enters version control.

---

## 3. Competition Deliverables & Strategy

### 3.1 Cyberport AI Agents Challenge (Max 15 slides, 3-min video)
1. **Proposal Slide Deck:**
   - Detailed slide outline drafted in `docs/submission/PROPOSAL_PPT.md`.
   - **Format Rules:** Submit as `.pdf` (or `.pptx`) $\le 15$ slides. Raw `.html` attachments will be rejected by mail servers.
   - **Interactive Option:** HTML web presentation can be hosted online (Vercel / GitHub Pages) and hyperlinked on Slide 1 for judges who want to see live web animations.
2. **Demo Video Script:**
   - Previous draft was removed per user request (`docs/submission/DEMO_VIDEO_SCRIPT.md` deleted).
   - Video script prompt and context files packaged and ready for script generation.
3. **Resource & Originality Disclosure:**
   - Documented in `docs/submission/RESOURCE_DISCLOSURE.md` (local Qwen 27B, Python 3.12, zero cloud API costs, no security bypasses).

### 3.2 Hong Kong Techathon+ Alignment
- **Team Size Restriction:** Techathon strictly requires **2 to 6 team members** (No solo entries). Bosco must partner with at least one student or alumni to submit.
- **Slide Count:** Requires **10 to 20 pages**. A 12–15 slide PDF deck satisfies **both** Cyberport and Techathon.

---

## 4. Key Project Files Reference

- `CLAUDE.md`: Operational instructions and guardrails for AI coding assistants.
- `README.md`: Setup, installation, and usage guide.
- `docs/SPEC.md`: Full architectural specification and Section 9 showcase scenario.
- `eval/report.md`: Generated by `python -m secretary eval`; the only source for metrics in the PPT and video.
- `docs/submission/PROPOSAL_PPT.md`: Content outline for 15-slide proposal.
- `docs/submission/RESOURCE_DISCLOSURE.md`: Tool, model, and originality disclosure.

---

## 5. Immediate Next Steps

1. **Demo Video Production:** Use the prompt in the handoff / chat to write the 380-word script and record the 3-minute screen capture of the Discord bot and Section 9 showcase.
2. **Proposal Deck Generation:** Finalize the 15-slide presentation (either in PPTX or styled in HTML and printed to PDF).
3. **Techathon Teammate:** If entering Techathon, pair up with at least 1 co-founder before the submission deadline.
