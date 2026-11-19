# Project Engineering Handoff — Campus Secretary Agent

**Date:** 2026-11-19  
**Branch:** `main`  
**Git Commit:** Clean tree, all unit tests passing (150/150).  
**Author / Entrant:** Bosco Leung (Solo entry, Year 3 PolyU student)  
**Target Competitions:**
1. **Cyberport Hong Kong AI Agents Challenge 2026/27** (Student Stream, Deadline: 3 Jan 2027)
2. **Hong Kong Techathon+ (HKSTP)** (Milestone: 11 Jan 2027, Note: requires $\ge 2$ members)

---

## 1. System Implementation Status

All 5 core development plans are implemented, verified, and backed by automated tests:

| Phase | Subsystem | Delivered Features | Test Coverage |
| :--- | :--- | :--- | :--- |
| **Plan 1** | Foundation & DB | SQLite schema, Pydantic settings, local LLM client (LM Studio / Qwen 27B), Discord bot core with slash commands (`/today`, `/week`, `/digest`, `/done`, `/pause`, `/resume`, `/status`). | 32 tests |
| **Plan 2** | Browser Collectors & Promo Filter | Playwright CDP browser connector (Blackboard Ultra & Canvas on port 9333), Gmail/Outlook collector via Gmail CLI, 2-tier promo noise filter. | 38 tests (160 synthetic email fixtures, 100% accuracy) |
| **Plan 3** | Security, Tiers & Scout | 4-tier permission model (T0–T3), cryptographic delimiter injection guard, opportunity scout (`scout.py`), Section 9 showcase reproduction (Cyberport EN/TC discrepancy & Techathon clash). | 35 tests (16 injection fixtures, 100% defense) |
| **Plan 4** | Planner, Actions & Portfolio | T2 human-in-the-loop actions (1-click `.ics` calendar export, draft query text), workload planner (clash detection & study blocks), student portfolio logger, Discord commands (`/opps`, `/opp`, `/plan`, `/profile`, `/portfolio`). | 25 tests |
| **Plan 5** | Benchmark & Evaluation | Automated evaluation runner (`secretary/eval_runner.py`), multi-persona evaluation (5 students × 2 weeks), `eval/report.md` generation. | 20 tests |

**Total Offline Tests:** **150 passing** (`.venv\Scripts\python -m pytest`).

---

## 2. Real-World Dogfooding & Recon Status

- **PolyU Outlook:** Forwarded to `gwongying@gmail.com`. Connected via official Google Workspace / Gmail CLI plugin. Real notices parsed.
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
- `eval/report.md`: Verified benchmark results (100% promo accuracy, 100% injection defense, sub-3s local latency).
- `docs/submission/PROPOSAL_PPT.md`: Content outline for 15-slide proposal.
- `docs/submission/RESOURCE_DISCLOSURE.md`: Tool, model, and originality disclosure.

---

## 5. Immediate Next Steps

1. **Demo Video Production:** Use the prompt in the handoff / chat to write the 380-word script and record the 3-minute screen capture of the Discord bot and Section 9 showcase.
2. **Proposal Deck Generation:** Finalize the 15-slide presentation (either in PPTX or styled in HTML and printed to PDF).
3. **Techathon Teammate:** If entering Techathon, pair up with at least 1 co-founder before the submission deadline.
