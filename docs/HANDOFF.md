# Handoff — Campus Secretary Agent

**Current state as of 2026-12-22 (HKT).** This file is rewritten after each batch of work, not appended to: it
holds the current state and the open work only. For what exists and how it works, read `README.md`, `CLAUDE.md`
(same text as `AGENTS.md`) and `docs/ARCHITECTURE.md`. Feature specs that the code still cites live in `docs/`
(`*_SPEC.md`); git history has the older plans.

**Entrant:** Bosco Leung (solo entry `OC-SS-1022`, Year 1 PolyU student).
**Deadline:** Cyberport HK AI Agents Challenge 2026/27 (Student Stream), **Sun 3 Jan 2027, 23:59 HKT**. Submit to
`aiagent_contest@cyberport.hk`, subject `OC-SS-1022 - AI Agent Challenge Proposal Submission`.

---

## Current state

Everything in `README.md` is built and on `main`, plus the 22 Dec work below (branch `feat/reliable-computer-use-background`). The full
offline suite passes (2311 passed, 22 Dec, final code). Default model: `qwen4-35b-a3b-compact` in Strata; low-VRAM benchmark option:
Nanbeige4.3-3B Q4_K_M on llama.cpp b13098 (`eval/models.json`). Hardware: RTX 4070 Ti SUPER 16 GB.

**22 Dec, computer use made reliable on small tasks:** goal is a capable 3-4B model with Qwen4 as
fallback. Scores, misses and limits: `eval/cu_repeat_runs.md` `[Simulated]`. Bugs that hit real users and are fixed:
downloads and form fills failed once a page was open, approve-then-continue could fail, a clock on the page blocked
clicks, one slow page ended the task, sign-in messages were hidden, a closed Chrome sent the agent in circles.
How it works now: `CLAUDE.md` ("Agent loop on a small model"), `docs/AGENT_LOOP_DESIGN.md`.

**22 Dec, one-click shortcut and background work:** `scripts/open_app.py --shortcut` and Settings,
**Work in the background**. The AI loads only to read waiting messages or to chat and unloads by itself; how, when and
known limits: `docs/BACKGROUND_SPEC.md`. Checked with the real model on simulated mail (load, read, unload). Not checked
yet: the switch turned on for real (the Startup file after a Windows sign-in, a whole day with real mail and Discord).

**22 Dec, Strata updated:** Control and the Qwen4 engine are 0.1.89 (from 0.1.84; `strata components rollback` goes back).
The start files in `%LOCALAPPDATA%\Strata\install` name the Control version, so they need editing after each update
(done; old copies end in `.bak-20261222`).

**21 Dec batch:**
- **Simpler dashboard:** readable chat replies (`rich()`, DOM-built markdown, tap-to-ask examples), Settings shows
  the basics (AI helper, setup checklist, Mail account, Moving background) and hides the rest under **Show
  advanced settings**, plainer words (Privacy tab, Check for new updates), no "your PolyU" in user-facing text.
- **Sites for any school:** `sites.find_portal` knows each Hong Kong university's learning site plus PolyU eStudent
  and Outlook; it never assumes a school. A new student gets no sites seeded.
- **Outlook on the web reader, checked live on Bosco's Agent Chrome:** Settings, Mail account offers **Use Outlook**
  first; Gmail forwarding is the fallback. Live run (21 Dec, signed in, school account): 14 rows seen, messages read
  with subject, sender, links and received time. Only Outlook read actions passed (FindFolder, GetFolder,
  FindConversation, FindItem, GetConversationItems, GetItem, startupdata); everything else was aborted, including
  `ApplyConversationAction` (mark as read), telemetry, search suggestions and token refreshes.
  Found and fixed live: Outlook now redirects to `outlook.cloud.microsoft` (added to the hosts); the reading pane
  fills after the click returns (the reader re-reads for up to 6 s); dates look like `Sun 2026-12-21 10:32`.
- **Fixed a bug that stopped every live portal read:** `ReadOnlyPage` gave Playwright a bound method as the route
  handler, and Playwright's attribute write on it raised `ReadOnlyViolation`. The generic reader (eStudent),
  teach replay and the Outlook reader all failed at start before this. Handlers are now plain functions.

---

## Open work (priority order)

### 1. Live checks on this PC
- **Outlook in a full collect:** add Outlook in Settings, run `secretary collect`, check the site's line in Settings,
  Sites (`rows_seen`, `messages`, `read_posts`, `blocked_non_get`), that the mail went through sorting and
  extraction, and in Outlook that nothing turned read. Watch whether the blocked token refresh signs the tab out
  after an hour; if so, note it (do not allow the token POST without a decision).
- **School sites, now that the route bug is fixed:** collect with Agent Chrome signed in to Canvas, Blackboard and
  eStudent; read each site's line in Settings, Sites and `secretary doctor`. Then try **Teach** on eStudent once.
  If a portal reads too little because it needs a background POST, note the aborted request before loosening.
- **`secretary chrome`:** sign in, close Chrome, start it again and check you are still signed in; reboot with
  `--autostart` and check again.
- **Desktop (Tauri) window:** click through chat (Approve/Cancel), Schedule, Vault, the new basic and advanced
  Settings, My data export/restore. A 403 "Missing X-Secretary-Request header" means a call bypasses the wrapper.
- **Network block on Windows:** run bot, dashboard and collect with real Discord, Gmail/Outlook; `secretary
  privacy-report` should show 0 unexpected destinations.
- **Discord:** minimal mode, plain-words DMs, Approve/Cancel cards, pairing from a second account.
- **Email sending (T2S) has never touched a real classic Outlook:** `pip install -e ".[outlook]"`,
  `EMAIL_SEND_MODE=drafts`, send one to yourself, check the From account, then try `send`.
- **Restore and encrypted export with a real SQLCipher vault**, a real fillable form, `NOTES_DIR` on a real notes
  folder, a week of real mail for phishing false alarms, Explain and corrections on real skipped mail.

### 2. Make the numbers defensible (before the deck)
- Label more real mail with `.venv\Scripts\python -m eval.label_real_ui` until there are 40–50 gold deadlines
  (13 today, so one item moves F1 by 4–8 points).
- Re-run `eval\compare_multi.py --no-prompt` for Qwen4 and Nanbeige (predates the 9 Dec fixes).
- `pytest -m live` (22 Dec, Strata 0.1.89): 5 pass. Optional mail such as career talks is skipped by default; each student
  chooses topics to keep or skip in Settings (advanced, Memory), in chat or with `/interests`.

### 3. Submission pack (hard deadline 3 Jan 2027)
- **Demo:** 3 minutes, simulated data only (`scripts\seed_sim_workstation.py`, then the dashboard with
  `DATA_LABEL=simulated`). Show chat, a T3 refusal, an approval card, the email card in `drafts` mode, the graph.
- **Deck:** at most 15 slides plus a copy of the student ID; quote only regenerated `[Real]` / `[Simulated]`
  numbers. Credit line for ideas adapted from Hermes Agent (Nous Research): see `docs/HERMES_IDEAS_SPEC.md`.
- **Disclosure:** finalise `docs/submission/RESOURCE_DISCLOSURE.md` after the numbers.
- **Email:** Bosco sends it himself.

### 4. Product gaps
- Portal reader: Blackboard Ultra API unknown until the live check; `brightspace` is a stub; grades are not in the
  weekly review; Blackboard opens one page per run.
- Study plan: import an exported plan into Google Calendar and Outlook, re-plan and re-import (events should move,
  not duplicate).
- Triage labels are not read by `eval/` yet; desktop notifications, sending from Discord and a hosted sandbox
  deploy (`render.yaml`) are not built or done.
- Desktop app: no single-instance guard in the window, the CI workflow has never run, macOS not built, unsigned.
- Known limits: look-alike sender alone is a medium warning; Chinese values are left blank in form fill; PDF
  statements are cut at 12,000 characters; low-VRAM mode is benchmark-only (no launcher).

### 5. Campus experts on Nanbeige 4.3 3B
- Spec `docs/LOYAL_UPGRADES_SPEC.md` (sections 7 and 8), commands `docs/TRAINING_EXPERTS.md`, kit on branch
  `claude/loyal-upgrades-experts`. Phase 0 (llama.cpp conversion and adapter switching) not run. SCNet cap US$60;
  check the price per card-hour first. The old 9B fine-tune plan is shelved (configs kept, do not run).

### 5b. Computer use
- Finish the Qwen4 round that was cut short (`eval/cu_repeat_runs.md` says which sets are missing).
- Links named "Book ..." or "Register ..." keep asking for approval (Bosco, 22 Dec).
- **Try it on real school sites** in Agent Chrome, signed in: a mark, a due date, one file download. Only made-up pages so far.
- Write new tasks the fixes have never seen before quoting a score in the deck.
- Fara's pointing is not measured (the benchmark uses a stand-in). Decide on the step LoRA after that.

### 6. Housekeeping
- Optionally delete `C:\AI\models\Nanbeige4.3-3B-Q6_K.gguf` (3.7 GB, unused). Keep `proactive_kit/` untracked.
- After each batch: rewrite this file, refresh README / CLAUDE / AGENTS, and remove specs and plans that are fully
  built and no longer cited.

---

## Guardrails
- **Privacy:** never upload or commit `.env`, `data/`, `eval/real_gold.jsonl`, `eval/real_log.csv`, `recon/`,
  `docs/HANDOFF.private.md` or real student mail. Real mail, grades, cookies and gold labels never leave the PC.
  `GMAIL_*` credentials and every sign-in are done by Bosco only.
- **Eval integrity:** never edit `eval/report.md`, `eval/model_comparison*.md`, `eval/campus_bench.md` or
  `eval/expert_baseline.md` by hand; regenerate them. Label every number `[Real]` or `[Simulated]`.
- **Safety:** T3 (pay, transfer, submit, log in, delete) has no executor; finance is read-only. Email leaves only
  through T2S (one signed approval per message, recipients from the owner). Readers only read: a POST passes only
  through a reader's named read rule (today only Outlook's `READ_ACTIONS`). The hosted sandbox runs simulated
  data only.

## Standard commands (PowerShell)

```powershell
.venv\Scripts\python -m pytest                 # offline
.venv\Scripts\python -m pytest -m live         # needs Strata
.venv\Scripts\python -m secretary doctor
.venv\Scripts\python -m secretary chrome       # Agent Chrome on port 9333
.venv\Scripts\python -m secretary collect
.venv\Scripts\python -m secretary dashboard    # http://127.0.0.1:8765/
.venv\Scripts\python -m uvicorn sandbox.hosted:app --port 8000   # simulated judge sandbox
.venv\Scripts\python eval\redteam_300.py       # 340 cases [Simulated]
.venv\Scripts\python -m secretary eval         # -> eval/report.md
```

Desktop (from `desktop/`): `cargo tauri dev`.
