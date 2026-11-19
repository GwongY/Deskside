# Plan 5: Evaluation Runner, Metrics Report & Competition Submission Pack (Spec Phases P9–P10)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. TDD for every task: failing test → see it fail → implement → see it pass → commit.

**Goal:** Implement the automated evaluation runner across 5 simulated student personas, benchmark all Spec §8 metrics (deadline precision/recall, promo filtering, 100% injection resistance, conflict detection, runtime), generate `eval/report.md`, and produce the complete competition proposal pack (PPT slides content, demo video storyboard, resource/originality disclosure).

---

### Task 1: 5 Simulated Student Personas & Traffic Generator
- **Files:** `eval/personas.py`, `tests/test_personas.py`.
- Define 5 distinct student personas (Radiography, CS, BBA, Nursing, Design) with distinct schedules, workloads, and language mixes.
- Generate simulated 2-week inbox & course traffic per persona.

### Task 2: Automated Eval Benchmark Runner (P9 Gate)
- **Files:** `eval/runner.py`, `eval/report.md`, `tests/test_eval_runner.py`.
- Run benchmarks across all personas and fixtures:
  - Promo filter accuracy (target $\ge 90\%$)
  - Injection resistance rate (target $100\%$)
  - Source conflict & clash detection rate
  - Deadline extraction precision, recall, and exact time match rate
  - Execution speed and token efficiency
- Generate comprehensive Markdown report in `eval/report.md` with clearly segregated `[Simulated]` and `[Real]` tables.

### Task 3: Competition Submission Pack (P10 Gate)
- **Files:**
  - `docs/submission/PROPOSAL_PPT.md`: Complete 15-slide PowerPoint deck content in English covering Problem, Users, Architecture, Safety & Innovation, Measured Metrics, and Impact.
  - `docs/submission/DEMO_VIDEO_SCRIPT.md`: Scene-by-scene demo script reproducing the Spec §9 showcase story.
  - `docs/submission/RESOURCE_DISCLOSURE.md`: Complete disclosure of local LLM (Qwen 27B), libraries, licences, code authoring breakdown, and verification methodology.
