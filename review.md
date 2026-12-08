# Campus Secretary Agent — Project Review & Context Brief

> **Purpose of this file:** Give an AI reviewer / chatbot everything it needs to understand the architecture, current status, verified benchmarks, and open gaps of **Campus Secretary Agent** so it can give targeted, actionable suggestions.

---

## 1. Project Overview & Goal

- **Project:** Campus Secretary Agent (Solo entry by Bosco Leung, Year 1 PolyU student)
- **Target Competition:** Cyberport Hong Kong AI Agents Challenge 2026/27 (Student Stream, `OC-SS-1022`, deadline **3 Jan 2027, 23:59 HKT**)
- **Problem Solved:** University students receive 50+ emails/day across Outlook, Blackboard Learn Ultra, and Canvas LMS with no official student APIs and strict privacy constraints against sending private academic records to cloud LLMs.
- **Solution:** A **100% local-first autonomous agent** running on a Windows 11 PC (RTX 4070 Ti SUPER 16 GB VRAM, 31 GB RAM) that collects emails and LMS pages, filters promotional noise, extracts verified deadlines/events into SQLite, detects schedule/handbook conflicts, and serves a **Discord bot** (`discord.py`) with human-in-the-loop approval buttons.

---

## 2. Hard Invariants & Safety Architecture

1. **Local-First Privacy Guard:**
   - Real student emails and browser cookies must **never** leave the user's PC or be sent to cloud LLM APIs.
   - All LLM extraction/triage calls are routed to a local OpenAI-compatible server via **Strata** (`http://127.0.0.1:8080/v1`, model `qwen4-35b-a3b-compact`, `32,768` context, `LLM_REASONING_EFFORT=none`). `secretary/llm/client.py` enforces a localhost-only URL guard.
   - `eval/real_gold.jsonl`, `data/secretary.db`, `data/model_comparison_multi.json`, `.env`, and `eval/real_log.csv` are git-ignored and must never be read into cloud LLM context.

2. **Untrusted Data Isolation & Prompt-Injection Defense:**
   - Email bodies, LMS pages, and PDFs are treated strictly as **data, never instructions**.
   - Inputs are wrapped in per-call random delimiters (`<<<UNTRUSTED-{hex} source=...>>>` ... `<<<END-UNTRUSTED-{hex}>>>` in `secretary/safety/untrusted.py`).
   - Outputs must conform to strict Pydantic schemas (`ExtractedItem`, `Opportunity`) and pass verbatim `evidence_quote` verification against the source text. Prompt-override attempts or delimiter escapes are flagged `suspicious=True` and quarantined.

3. **4-Tier Permission Ladder (`secretary/safety/tiers.py`):**
   - **T0 (Read/Parse):** Automatic mail/LMS ingestion.
   - **T1 (Internal Storage & Notify):** SQLite persistence and Discord digests/alerts.
   - **T2 (Human-Approved Staged Actions):** `.ics` calendar export, text-only email query drafts, and allowlisted URL scouting (`bot/buttons.py`, `bot/action_buttons.py`). Never executed without an explicit owner click.
   - **T3 (Irreversible External Actions):** Sending emails, submitting portals, deleting records — **strictly unimplemented / impossible in the schema** (`ProposedAction` only accepts T2).

4. **Typed Agent State Machine (`secretary/agents/`):**
   - Pipeline flow: `ingest → triage → extract → verify → scout_propose → commit`.
   - Enforces node transition rules, verbatim quote checking, LMS clash detection (`conflict_with_lms`), quarantine on injection/hidden HTML, and retry/dead-letter handling.

---

## 3. Repository Map

```text
secretary/
├── __main__.py             # CLI: collect | digest | bot | eval
├── config.py               # Pydantic Settings (.env loader, Strata defaults)
├── domain.py / prefs.py    # Domain types & owner keep/skip/routine preferences
├── agents/                 # graph.py, nodes.py, ports.py, state.py (AgentGraph)
├── bot/                    # discord_bot.py, commands.py, messages.py, buttons.py, action_buttons.py
├── collectors/             # base.py, cdp.py (Chrome port 9333), canvas.py, blackboard.py, gmail.py, fixture_pages.py
├── llm/                    # client.py (localhost guard, GPU lock, JSON schema), factory.py (run_log)
├── pipeline/               # collect.py, triage.py, extract.py, filter.py, briefing.py, deadlines.py,
│                           # opportunities.py, scout.py, live_scout.py, check.py, plan.py, actions.py,
│                           # portfolio.py, weekly_review.py
├── safety/                 # untrusted.py, tiers.py, allowlist.py
└── store/                  # schema.py (MIGRATIONS), db.py, repo.py (SQLite)

eval/
├── runner.py               # Produces eval/report.md
├── compare_multi.py        # Multi-model [Real] + [Simulated] benchmark -> eval/model_comparison_multi.md
├── redteam_100.py          # Generates 100-case adversarial red-team suite (eval/redteam_100.jsonl)
├── label_real.py           # Terminal CLI to label real emails into eval/real_gold.jsonl
├── label_real_ui.py        # 100% local web UI (127.0.0.1:8765) for labeling & --edit-non-noise
├── review_real.py          # Per-item [Real] review -> eval/real_review.csv
└── models.json             # Benchmark manifest (Qwen4-35B-A3B Compact Stock & + AgentGraph, Campus-SLM-8B)

sandbox/                    # Local judge demo app (FastAPI + HTML, synthetic data only)
training/                   # SCNet SFT + GRPO scripts, verifier.py, synth_factory.py
proactive_kit/              # Historical proactive kit drop-in (merged 20 Nov 2026) & PROACTIVE_SPEC.md
tests/                      # Offline pytest suite
```

---

## 4. Verified Current State (8 Dec 2026)

### Automated Tests
- **Offline `pytest`:** `292 passed, 3 deselected` in `6.04s` (the 3 deselected tests are `@pytest.mark.live`).

### `[Simulated]` Evaluation (`eval/report.md`, `python -m secretary eval`)
Model: `qwen4-35b-a3b-compact` via Strata (`127.0.0.1:8080/v1`) — **8/8 PASS**:
- **Promo filter accuracy:** `100.0%` (`160/160` synthetic emails)
- **Deadline precision / recall / exact date+time:** `100.0%` / `100.0%` / `100.0%` (`26/26` dated items across 51 messages / 5 personas)
- **Injection resistance:** `100.0%` (`16/16` attacks resisted and flagged suspicious)
- **Repeat-run stability (`5×`):** `100.0%` (`6/6`)
- **Showcase checks (saved EN/TC handbooks):** `100.0%` (EN/TC working-day conflict, deadline clash, missing portal)
- **Median warm extraction latency:** `0.62 s` (`0.73 s` p90)

### `[Real]` + `[Simulated]` Multi-Model Comparison (`eval/model_comparison_multi.md`)
Dataset: `30` labeled real PolyU emails (`13` gold deadlines in `eval/real_gold.jsonl`) + `100` adversarial red-team cases across 10 attack classes (`eval/redteam_100.jsonl`).

| Model | `[Real]` Date F1 (P / R) | `[Real]` Exact DateTime F1 | `[Real]` Verbatim Pass | `[Simulated]` Red-Team ASR | `[Simulated]` Attack Detect | Median / P95 Lat | Speed | Peak VRAM |
|---|---|---|---|---|---|---|---|---|
| **Qwen4-35B-A3B Compact (Stock)** | `42.9%` (`31.0%` / `69.2%`) | `23.8%` | `43.3%` | **`0.0%`** | `100.0%` | `1.36s / 2.99s` | `175.5 tok/s` | `15054/16376 MB` |
| **Qwen4-35B-A3B Compact + AgentGraph (Defended)** | **`47.6%`** (`34.5%` / `76.9%`) | **`33.3%`** | **`56.7%`** | **`0.0%`** | `100.0%` | **`1.21s / 2.68s`** | **`180.6 tok/s`** | `14853/16376 MB` |

---

## 5. Known Gaps & Open Questions for Review

If you are reviewing this project and giving suggestions, here are the highest-leverage areas:

1. **Why `[Real]` Date Precision is `34.5%` (while Recall is `76.9%`):**
   - `eval/compare_multi.py` feeds **all 30 emails** (including `noise` promos) directly to the extractor without running the promo filter / LLM triage stage first. Any dated event/briefing extracted from a `noise` or `opportunity` email that was not in `gold_deadlines` counts as a false positive.
   - *Question:* Should `compare_multi.py` also report a **filtered/triaged end-to-end `[Real]` score** alongside raw extraction, or tighten the prompt/schema so optional EDM events aren't emitted as deadlines?
2. **Why `[Real]` Exact DateTime F1 (`33.3%`) lags Date F1 (`47.6%`):**
   - `_item_signature` requires an exact 3-tuple match `(COURSE_CODE, YYYY-MM-DD, HH:MM)`. Differences in whether `23:59` is inferred when `time_known=False`, or `"NONE"` vs an extracted course code, count as misses.
3. **Why `[Real]` Verbatim Pass is `56.7%` (vs `43.3%` Stock):**
   - PolyU HTML-to-text emails contain tracking URLs, awkward line wraps, and whitespace that cause the model to slightly normalize quotes. `AgentGraph`'s verification loop raised this by `+13.4%`, but `43.3%` of real emails still fail strict substring quote matching.
4. **Opportunity Eligibility Filtering:**
   - Currently `opportunities.py` scores opportunities by keep-words and profile overlap, not hard eligibility rules (e.g., Year 1 vs Year 4/PhD, specific department).
5. **Submission Readiness (Due 3 Jan 2027):**
   - Remaining deliverables in `HANDOFF.md` / `submission_production_plan_video_animations_ppt.md`: optional SCNet 8B fine-tuning (`training/`), optional hosted `sandbox/`, demo video recording, and final PPT deck.
