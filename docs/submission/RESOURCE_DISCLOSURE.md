# Campus Secretary Agent — Resource & Originality Disclosure

**Competition:** Hong Kong AI Agents Challenge (Student Stream, Solo Entry)  
**Author:** Bosco Leung (The Hong Kong Polytechnic University)  
**Target:** Submission Pack Requirement (Spec Section 11)  

---

## 1. Models Used

| Model | Provider / Engine | Role | Privacy & Execution Boundary |
|---|---|---|---|
| **Qwen4-35B-A3B Compact** (`qwen4-35b-a3b-compact`) | Local Strata (`http://127.0.0.1:8080/v1`, 32,768 ctx) | Core Information Extraction & Classification | **100% Local GPU Execution** (Nvidia RTX 4070 Ti SUPER 16GB). Zero external network requests; zero student data transmitted to third-party cloud APIs. |
| **Campus-SLM-8B** (SCNet SFT + Dr. GRPO, GGUF Q4_K_M/Q6_K/Q8_0 — training kit ready) | Local `llama-server` / Strata (`127.0.0.1`) | Distilled 8 GB VRAM Student-Laptop Alternative | Trained exclusively on 100% synthetic bilingual scenarios (`training/synth_factory.py`); zero real student mail ever uploaded. |
| **Rule-Based Heuristic Classifiers** | In-house Python algorithms | Promo filtering, hidden-content/canary/homoglyph injection defense, eligibility & date normalization | Deterministic, offline execution with zero latency and zero token cost. |

---

## 2. Software Libraries & Licences

All third-party libraries utilized are open-source and compatible with commercial and contest distribution:

| Library | Version | Licence | Purpose |
|---|---|---|---|
| **Python** | 3.12 | PSF Licence | Core programming runtime |
| **Playwright** | $\ge 1.45$ | Apache 2.0 | Connects over CDP to the student's authenticated Chrome profile |
| **discord.py** | $\ge 2.4$ | MIT Licence | Discord bot interface and interaction tree |
| **pydantic** | $\ge 2.6$ | MIT Licence | Schema validation for structured LLM outputs |
| **pydantic-settings**| $\ge 2.2$ | MIT Licence | Environment and secret configuration |
| **python-dateutil** | $\ge 2.9$ | Apache 2.0 / Dual | Robust ISO and relative date parsing |
| **httpx** | $\ge 0.27$ | BSD 3-Clause | Local REST API client for Strata |
| **SQLite3** | Standard Library | Public Domain | Relational persistence, audit log, and state tracking |
| **pytest** | $\ge 8.0$ | MIT Licence | Unit, integration, and offline evaluation test harness |

---

## 3. Originality, AI Coding Tools & Division of Work

### 3.1 Role of Applicant
* **Sole Author & Architect:** Bosco Leung designed the entire system architecture, data models, permission tiers (T0–T3), verbatim evidence quote validation algorithm, and prompt injection defense mechanism.
* **Domain Problem Definition:** Formulated specifically to resolve the acute academic scheduling pain points of Hong Kong university students juggling clinical placements, labs, and hackathons.

### 3.2 AI Coding Assistance
* **Tools Used:** Anthropic Claude (Opus / Sonnet) & Google DeepMind Antigravity Coding Agents were utilized as autonomous development assistants for drafting tests, generating boilerplate implementations, and verifying TDD tasks.
* **Code Provenance:** All functional code, schemas, collectors, pipeline rules, and tests were written from scratch specifically for this repository during November 2026. No proprietary codebases or university IT scripts were copied.

---

## 4. Verification & Testing Methodology

* **Test-Driven Development (TDD):** Every feature was implemented following the strict TDD cycle: failing unit test $\rightarrow$ implementation $\rightarrow$ passing test $\rightarrow$ git commit.
* **Offline Test Suite & Red-Team Gates:** Over 340 offline unit/integration/security/privacy tests pass without touching external networks or Discord servers, alongside a 300-case `[Simulated]` adversarial red-team suite (`eval/redteam_300.py`, 0.0% ASR / 100.0% detection).
* **Dual-Label Evaluation:** All reported numbers in `eval/report.md` and `eval/model_comparison_multi.md` are strictly segregated and labelled as:
  * `[Simulated]`: Benchmarked on synthetic email/LMS fixtures, 100/300 adversarial attack cases, and 5 diverse student personas.
  * `[Real]`: Benchmarked on 30 real-world PolyU Outlook forwarded messages (`eval/real_gold.jsonl`, 13 gold deadlines) and live Blackboard/Canvas DOM layouts over CDP port 9333.
