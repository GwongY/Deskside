# Deskside — Resource & Originality Disclosure

**Project:** Deskside *(formerly Campus Secretary · OC-SS-1022)*  
**Competition:** Hong Kong AI Agents Challenge (Student Stream, Solo Entry)  
**Author:** Bosco Leung (The Hong Kong Polytechnic University)  
**Target:** Submission Pack Requirement (Spec Section 11)  

---

## 1. Models Used

| Model | Provider / Engine | Role | Privacy & Execution Boundary |
|---|---|---|---|
| **Nanbeige4.3-3B** (`Nanbeige/Nanbeige4.3-3B-GGUF`, Q4_K_M, unmodified) | Local `llama-server` (llama.cpp, `127.0.0.1:8080`, 16,384 ctx) | The one local model, for extraction, sorting, chat and browser steps, always behind the AgentGraph defences | **100% Local GPU Execution** (about 4.1 GB VRAM). Model calls go to localhost only. |
| **Qwen3-ASR 0.6B** | Local `llama-server`, on the processor | Turns the owner's speech into words while the talk key is held | Runs on the PC. Sound and text are not saved. |
| **Fara 1.5 4B** (optional) | Local `llama-server` | Points at a place in a window when an app lists no buttons | Runs on the PC, only when a task needs it. |
| **Qwen4-35B-A3B Compact** (no longer used) | Local Strata | Default model during development, 8 to 22 Dec 2026. Results that name it in `eval/` were measured with it | **100% Local GPU Execution.** |
| **Trained versions of Nanbeige** (not part of this entry) | Planned | Training on made-up examples has not been done; the entry uses the plain model | No real personal or student mail is used for training. |
| **Rule-Based Heuristic Classifiers** | In-house Python algorithms | Promo filtering, hidden-content/canary/homoglyph injection defense, eligibility & date normalization | Deterministic, offline execution with zero latency and zero token cost. |

---

## 2. Software Libraries & Licences

All third-party libraries utilized are open-source and compatible with commercial and contest distribution:

| Library | Version | Licence | Purpose |
|---|---|---|---|
| **Python** | 3.12 | PSF Licence | Core programming runtime |
| **Playwright** | $\ge 1.45$ | Apache 2.0 | Connects over CDP to the owner's authenticated Chrome profile |
| **discord.py** | $\ge 2.4$ | MIT Licence | Discord bot interface and interaction tree |
| **pydantic** | $\ge 2.6$ | MIT Licence | Schema validation for structured LLM outputs |
| **pydantic-settings**| $\ge 2.2$ | MIT Licence | Environment and secret configuration |
| **python-dateutil** | $\ge 2.9$ | Apache 2.0 / Dual | Robust ISO and relative date parsing |
| **httpx** | $\ge 0.27$ | BSD 3-Clause | Local REST API client for the model server |
| **FastAPI / Uvicorn** | — | MIT / BSD 3-Clause | Localhost-only AXON dashboard |
| **llama.cpp** | b13098 | MIT Licence | Local GGUF serving for the local model and benchmarks |
| **SQLite3** | Standard Library | Public Domain | Relational persistence, audit log, and state tracking |
| **mcp** | $\ge 2.0, < 3$ | MIT Licence | Optional local-only MCP server (`/mcp` on `127.0.0.1:8771`) for AI group chat |
| **pytest** | $\ge 8.0$ | MIT Licence | Unit, integration, and offline evaluation test harness |

---

## 3. Originality, AI Coding Tools & Division of Work

### 3.1 Role of Applicant
* **Sole Author & Architect:** Bosco Leung designed the entire system architecture, data models, permission tiers (T0–T3, plus T2S owner-approved email sending), verbatim evidence quote validation algorithm, and prompt injection defense mechanism.
* **Domain Problem Definition:** Formulated to solve everyday personal administration, scheduling, scam protection, and background desktop automation for ordinary people in Hong Kong (adaptive first-start modes for Student, Working, Parent/Family, Retired, and Other).

### 3.2 AI Coding Assistance
* **Tools Used:** Anthropic Claude (Opus / Sonnet) & Google DeepMind Antigravity Coding Agents were utilized as autonomous development assistants for drafting tests, generating boilerplate implementations, and verifying TDD tasks.
* **Code Provenance:** All functional code, schemas, collectors, pipeline rules, and tests were written from scratch specifically for this repository during November and December 2026. No proprietary codebases or university IT scripts were copied.

---

### 3.3 Ideas from others
* Ideas adapted from Hermes Agent by Nous Research (`docs/HERMES_IDEAS_SPEC.md`).
* Ideas for the offline switch, inspectable memory, mail cleaning, approval-ready steps and per-account vaults came from Loyal AI (loyal.ai).
* Clean-room architecture patterns adapted from five open-source repos (`docs/FIVE_REPO_UPGRADES_SPEC.md`): computer-use safety checks, obfuscated command rules, and release checksums/SBOM (`freefall`); `UserInput` abort + `release_all`, frame-staleness checks, two-stage aiming, and T3 highlight cues (`skydive-sdk`, with zero OpenAI binary usage); optional local ONNX document parser adapter (`MinerU`, opt-in only, never bundled or downloaded silently); hybrid SQLite FTS5 + int8 RRF notes search (`kestray`, clean-room); and plain-text CLI status + `docs/SKILL.md` (`tailremote`, clean-room). Optional loopback-only local TTS hook (`VOICE_TTS_URL`) supports open-weight Cantonese/English TTS servers (off by default; falls back to Windows SAPI).
* The code is this project's own; none of theirs was copied.

---

## 4. Verification & Testing Methodology

* **Test-Driven Development (TDD):** Every feature was implemented following the strict TDD cycle: failing unit test $\rightarrow$ implementation $\rightarrow$ passing test $\rightarrow$ git commit.
* **Offline tests:** the whole suite runs without the internet, Discord or a model. Result of the last full run: see `docs/HANDOFF_2026-12-29.md`.
* **Attack tests:** 360 made-up attacks in 18 categories (`eval/redteam_300.py`), report in `docs/submission/TEST_REPORT.md`. Run by the entrant, not an independent audit.
* **Two labels:** numbers in the reports are marked:
  * `[Simulated]`: Benchmarked on made-up mail, pages, apps and attacks, written for testing.
  * `[Real]`: the owner's own mail, sites and apps. Early comparisons used 30 messages with 13 checked deadlines; the set has since grown to 48.
