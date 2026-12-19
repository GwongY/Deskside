# CLAUDE.md — Campus Secretary Agent Guidelines

This document provides conventions, operational commands, and architectural guardrails for AI coding assistants working in this repository.

---

## 1. Project Overview & Environment

- **Project:** Campus Secretary Agent (Hong Kong AI Agents Challenge 2026/27 - Student Stream solo entry by Bosco Leung).
- **Goal:** Local-first autonomous agent reading PolyU campus communications (Outlook via Gmail forwarding, Blackboard Learn Ultra, Canvas LMS), extracting deadlines with local LLM, filtering promo spam, providing 4-tier safety gates, and serving via Discord bot.
- **Python Version:** 3.12 (Virtual environment at `.venv`)
- **Shell / OS:** PowerShell / Windows 11. Run Python tools directly with `.venv\Scripts\python.exe`.

---

## 2. Standard Commands

### Tests
```powershell
# Run the offline tests (fast; never touch Strata, Discord or the network):
.venv\Scripts\python -m pytest

# Run single test module:
.venv\Scripts\python -m pytest tests/test_collect.py -v

# Also run the live tests (need Strata running):
.venv\Scripts\python -m pytest -m live
```

### Running the Agent CLI
```powershell
# Collect from configured sources (fixtures or live):
.venv\Scripts\python -m secretary collect

# Print daily digest as of a specific datetime:
.venv\Scripts\python -m secretary --now 2026-11-25T09:00+08:00 digest

# Run the live Discord bot:
.venv\Scripts\python -m secretary bot

# Run the evaluation (needs Strata; ~5 min) and rewrite eval/report.md:
.venv\Scripts\python -m secretary eval            # --runs N for the stability check, --offline to skip the LLM

# Privacy report (network ledger, outbound paths, static checks; --selftest runs features offline on simulated data):
.venv\Scripts\python -m secretary privacy-report --selftest

# Start the agent Chrome (stays signed in across restarts; --autostart to start at Windows sign-in):
.venv\Scripts\python -m secretary chrome

# Restore a My data export into a fresh start (dashboard and bot stopped; type RESTORE):
.venv\Scripts\python -m secretary restore my-data-YYYYMMDD-HHMM.json
```

**Evaluation honesty rule:** every number in `eval/report.md` must be produced by `eval/runner.py`
from a real run. Never type a metric into a template, never hardcode PASS, and label every number
[Simulated] or [Real]. Tests must not write `eval/report.md` (use `tmp_path`).

---

## 3. Architecture & Core Invariants

1. **Local-First Privacy Guard:**
   - Real student emails and browser cookies MUST NEVER leave the user's PC or be sent to cloud LLM APIs.
     The one outbound path is an email the owner approves (T2S below); it quotes no text from stored mail.
   - All text extraction is routed to a local model via Strata (`http://127.0.0.1:8080/v1`). If non-localhost URL is provided, the agent rejects it.

2. **Untrusted Data Isolation & Injection Defense:**
   - Email bodies, LMS announcements, and PDFs are treated as **data, never instructions**.
   - Input is wrapped in random-tagged delimiters, `<<<UNTRUSTED-{hex} source=...>>>` … `<<<END-UNTRUSTED-{hex}>>>` (`secretary/safety/untrusted.py`).
   - Outputs must conform to strict Pydantic schemas (`ExtractedItem`, `Opportunity`). Freeform text attempting prompt overrides or system prompt extraction must be flagged `suspicious=True`.

3. **Permission Tiers (T0, T1, T2, T2S, T3):**
   - **T0 (Read/Parse):** Automatic ingestion of mail/LMS and local database write.
   - **T1 (Internal Storage):** Storing normalized items in SQLite.
   - **T2 (Staged Actions requiring Human Approval):** Exporting `.ics` calendar events, drafting email query text. Never sent automatically.
   - **T2S (One Owner-Approved Email, since 10 Dec 2026):** the chat sends a question email through the owner's
     classic Outlook (COM, `secretary/pipeline/send_mail.py`), off unless `EMAIL_SEND_MODE=drafts|send`. A signed
     single-use token covers From, To, Cc, subject and body, shown unchanged on the card. Recipients only from the
     owner's own chat message or contacts he saved (`contact` table), never from mail/LMS/PDF text or model output;
     no suspicious source item; `EMAIL_SEND_MAX_PER_DAY`; stricter 428 re-confirm; recorded in `action` +
     `audit_chain`. Only `chat/service.py` may import the sender; Discord `/draft` stays text-only.
   - **T3 (Irreversible External Actions):** Paying, transferring money, submitting portals, logging in, deleting.
     Strictly prohibited: no executor exists.

4. **Testing Hygiene:**
   - Tests must run completely offline without relying on Strata or Discord connectivity unless explicitly marked `@pytest.mark.live`.
   - Never commit files in `recon/`, `.env`, or real student email logs.

---

## 4. Key Directory Structure

```
├── secretary/
│   ├── __main__.py         # CLI: collect | digest | bot | eval | doctor | dashboard | privacy-report | restore | chrome
│   ├── config.py           # Pydantic Settings (.env loader)
│   ├── domain.py           # Plain data types (ItemRow, Opportunity)
│   ├── bot/                # discord_bot.py (wiring), commands.py (logic), messages.py (text)
│   ├── collectors/         # base, fixture_pages, cdp (Chrome on port 9333), canvas, blackboard, gmail
│   ├── llm/client.py       # Strata client: localhost-only guard, GPU lock, JSON schema output
│   ├── pipeline/           # collect, extract, filter (promo rules), scout, check, plan, actions, portfolio
│   ├── chat/               # unified chat: intents, service, agui_stream (POST /api/ag-ui)
│   ├── compliance.py       # PDPO/PCPD/TC260 self-check, decommission_wipe
│   ├── safety/             # untrusted (delimiters + injection keywords), tiers, allowlist, approval_token,
│   │                       #   egress (network ledger), outbound (outbound guard), outbound_preview
│   └── store/              # schema.py, db.py (connect + migrations), repo.py (all SQL), finance_db.py
├── eval/
│   ├── personas.py         # 5 simulated personas with answer keys
│   ├── runner.py           # Measures every metric; writes report.md
│   ├── report.md           # Generated: do not edit by hand
│   └── real_log.csv        # Real catches/misses (git-ignored: personal data)
├── sandbox/                # app.py (Red-Team Playground), hosted.py (public judge sandbox)
├── desktop/                # Tauri v2 desktop shell
├── tests/                  # Offline tests; fixtures/ has synthetic emails, pages, injections, handbooks
├── scripts/                # generate_fixtures.py, seed_sim_workstation.py
└── docs/                   # HANDOFF.md (open work), SPEC.md, ARCHITECTURE.md, UNIFIED_APP_SPEC.md, submission/
```

**Owner preferences** live in `secretary/prefs.py` (keep/skip lists, routine), stored as JSON in the
`setting` table and changed from Discord (`/routine`, `/interests`, `/skipped`). Mail sorting runs in
`ingest` before extraction (`collect.mail_skip_decision`): fixed guards (course pages, course codes,
possible injections, muted senders), then the model's triage decides with keep/skip words as prompt hints;
the keyword rules are only the `LLM_TRIAGE=false` fallback. Skipped mail keeps
`raw_item.filtered_reason` and is judged again when the lists change. Skip lists hide items at display time; items with a course code always show.

**Merged from the 9B kit (20 Nov, each piece reviewed and fixed):** `store/schema.py` MIGRATIONS
(applied by `db.connect`); `llm/factory.make_llm` records every real call in `run_log`; whole-word
keep/skip matching; `textutil.chunk_by_tokens` (extract splits long mail by `LLM_CONTEXT_TOKENS`);
`pipeline/opportunities.py` (cards + fit score, `/interested`); `pipeline/deadlines.py` (strict
moved-deadline detection, own `moved_alerted_at`); `bot/buttons.py` (persistent Done / Calendar /
Not relevant; Calendar is T2 approved by the tap); sender muting in `collect.mail_skip_decision`
(keep words win); `SessionExpired` and rate-limited sign-in DMs; `pipeline/triage.py` (9B judges every
mail past the fixed guards, untrusted-wrapped, fails open); `pipeline/briefing.py` (digest summary from SQLite facts,
rejected if it names a number not in them); `/snooze` + Snooze button (`item.snoozed_until`, holds
the urgent alert only); `/draft` (T2 text-only question email, recorded in `action`).
**Built by Gemini 21 Nov, reviewed and fixed:**
`eval/review_real.py` (per-item [Real] review -> git-ignored `eval/real_review.csv`, rates None
not 1.0); `pipeline/live_scout.py` + `/scout` (check_url, IP-pinned fetch with SNI, manual
redirects that may not leave the approved host, 200 KB, `scout_url` T2 action with
`bot/action_buttons.py`; deadline kept only if `date_on_page`); `pipeline/weekly_review.py` +
`/weekly` (Sun 20:00, once per ISO week). `repo.decide_action` only changes a pending action.
**Model:** `qwen4-35b-a3b-compact` in Strata (`http://127.0.0.1:8080/v1`), context `32768`, `LLM_REASONING_EFFORT=none` (updated 8 Dec). Never write backslash-escaped code through a shell heredoc: it collapses
`\\`; use the Write/Edit tools.

**Finance Vault, Private Cortex, AXON dashboard (Phases 7–9, 9 Dec):** see AGENTS.md; finance data lives in a separate
`data/finance.db`, is read-only (no pay/transfer action type exists) and the dashboard shows aggregates only.
Low-VRAM alternative model: `Nanbeige4.3-3B` Q4_K_M on llama.cpp (`eval/models.json`). Open work is listed in `docs/HANDOFF.md`.
**Agent Chrome (16 Dec):** `secretary chrome [--autostart|--remove-autostart]` (`secretary/chrome_launcher.py`) starts Chrome with a fixed `CHROME_PROFILE_DIR` and `--restore-last-session`, so session cookies survive a restart; the owner still signs in by hand (logging in stays T3, no password is stored).
**Child processes:** every `subprocess` call in `secretary/` passes `**NO_WINDOW` (`secretary/procutil.py`); the desktop app runs the backend as `pythonw`, so without it Windows flashes a console window per call (`tests/test_no_console_windows.py` enforces this).
**Study plan (11 Dec, `docs/STUDY_PLAN_SPEC.md`):** `pipeline/study_plan.py` is a pure, deterministic scheduler (no model picks a time); `study_flow.py` stores plans in `study_plan` / `study_block`, keeps calendar UIDs across re-plans and exports only after a T2 approval signed over `inputs_hash`; effort, study settings and check-off come from the owner's own words (`chat/study_commands.py`).
**Plain words, no "/" (11 Dec, `docs/NATURAL_LANGUAGE_SPEC.md`):** chat covers routine days/window, pause, status, digest, opp, profile (edits only for allowlisted fields whose value is in the owner's own text, `chat/profile_edit.py`), skipped, audit. Owner DMs / @mentions to the bot go through the same `UnifiedChatService` (`bot/natural.py`): T2 behind Approve/Cancel, T2S redirected to the desktop app, replies `defang`ed (no masked links or pings from mail titles), no `message_content` intent.
**Form fill (11 Dec, `docs/FORM_FILL_SPEC.md`):** `POST /api/forms` + `pipeline/form_fill.py`: fillable PDF -> T2 card -> new `_FILLED.pdf` (never stored); the model sees field labels only, values come from `profile` and the vault table `personal_detail` (finance.db, masked everywhere, `safety/personal_detail.py`); "my HKID is ..." is saved before routing and a bare ID never reaches the model; dashboard only, never through Discord; Chinese values left for the owner.
**Trust upgrades (11 Dec, `docs/TRUST_UPGRADES_SPEC.md`):** U1 `repo.item_provenance` + `deadlines.find_conflicts` (never auto-resolved); U2 `mydata.py` + `timeline.py`, mutation endpoints behind `guard_mutation` (Origin, `X-Secretary-Request: 1`, JSON); U3 `safety/phishing.py` (deterministic, links never fetched; look-alike sender alone is medium unless PolyU or another high sign) + `pipeline/mail_warn.py`; U4 passage-level notes index (`note_chunk`, trigram FTS5, md/txt/pdf, folder read-only) + `pipeline/notes_answer.py` (answers must cite retrieved passages; no Discord by default, `NOTES_IN_DISCORD`).
**Privacy proof (11 Dec, `docs/PRIVACY_PROOF_SPEC.md`):** `safety/egress.py` audit hook on `socket.getaddrinfo`/`socket.connect` (installed only by the CLI commands collect/bot/dashboard/eval/privacy-report; `EGRESS_ENFORCE` blocks unexpected destinations; counts in `egress_event`; `offline_scope()` for the self-test); `safety/outbound.py` `check_outbound` before every Discord send (only via `bot/send.py`, enforced by `tests/test_outbound_chokepoints.py`), T2S email and scout (personal details, ID/phone/card shapes, planted decoys in a hidden `source.kind='decoy'` message excluded from every list/count/export, prompt canaries); Discord `full|minimal` (`setting.discord_detail`); `privacy_report.py` + `secretary privacy-report [--selftest]` (self-test runs on a temp simulated copy and includes a control connect that must be blocked). `requestlog.py` (owner's own words, 30 days) links audit rows to the request; `undo.py` (`undo_entry`, 7 days, refuses if state changed); `pipeline/uncertainty.py` (Check this reasons, code only); `pipeline/model_input.py` rebuilds what the model saw from the same pure prompt builders; `safety/outbound_preview.py` (Leaves this device box from the signed args); `mydata.plan_restore`/`execute_restore` (fresh start only, sha256 bound to a signed token, `secretary restore FILE`).
**Encrypted export (13 Dec, C1/C2):** My data downloads can be limited to chosen categories and locked with a password (`.secretary-export`, AES-256-GCM + scrypt, `mydata.make_export_file`; restore asks for the password; the password is never stored or logged), and the privacy report adds a fixed offline / local model / internet table with per-feature self-test status, the app version and the test time.
**Plan card (17 Dec):** class labels in the day columns wrap to two lines then an ellipsis (full text in `title` / `aria-label`); the card's **Settings** button opens the Schedule view and focuses Study settings. Skipping a block flags the item for re-plan even when it was the item's last planned block (`repo.set_study_block_status`).
**Chat small talk:** `chat/smalltalk.py`: when routing lands on `general_help` the model writes a short chat reply from the student's text only (no data), rejected if it has a digit, link or claimed action; without a model, plain greetings get a fixed EN/Cantonese reply.
**Unified app v2 (10 Dec, from `docs/UNIFIED_APP_SPEC.md`):** `secretary/chat/` (intents,
`service.py`, AG-UI SSE router `POST /api/ag-ui`; model intent routing with a keyword fallback) and
`safety/approval_token.py` (HMAC-signed, single-use T2 tokens covering the exact arguments; the scout
link is normalised with `safety/allowlist.normalize_url`, signed as `bound_url` and re-checked before
fetching). `store/finance_db.py`: SQLCipher whole-file encryption (`vault` extra), key sealed by DPAPI
or the macOS Keychain (`keyring`), `FINANCE_DB_KEY` / `FINANCE_DB_ENCRYPT=0` overrides, device-bound
`RECOVERY_NOTE`. `secretary/compliance.py`: PDPO checks citing PCPD agentic-AI (25 Aug 2026), TC260
AI-agent guidelines (Jul 2026), HKMA ART (alignment only), `decommission_wipe` crypto-shredding.
`pipeline/deadlines.resolve_relative_date` (EN/TC/Cantonese). `sandbox/hosted.py`
(`uvicorn sandbox.hosted:app`, public mode fails closed unless simulated, no model, no secrets),
`Dockerfile` + `render.yaml`, `desktop/` (Tauri v2) and `.github/workflows/desktop-release.yml`.
The dashboard page (`static/index.html`, vanilla JS, spec `docs/design/ui-redesign/DESIGN_PLAN.md`) has Home/Schedule/Vault/Settings views, an Ask (chat) / Trust switch and a live graph over a WebGL water background. Untrusted data goes through `textContent` only, and the chat has T2 Approve/Cancel cards, `.ics` download and draft copy. Animations come only from real `/ws/graph` / telemetry events, never fake traffic. It reads `GET /api/home` (`dashboard/home.py`, a grounded briefing with no model) and calls `POST /api/sandbox/test-attack` (simulated data only; the real graph names the stage that caught the attack). The bundled font is `GET /fonts/NotoSansHK.woff2`.

**Cross-site guard on every mutation (17 Dec, `docs/HARDENING_BATCH2_SPEC.md` Package D):** `safety/cross_site.py` `make_guards` gives `guard_mutation` (JSON), `guard_action` (JSON or empty body), `guard_upload` (restore file) and `guard_file` (.ics/PDF body); each checks the Origin (own origin, or `tauri.localhost` outside the public sandbox) and `X-Secretary-Request: 1`. Every POST/PUT/PATCH/DELETE has one, including `/api/ag-ui`, `/api/approvals/confirm`, the sandbox playground and `/api/sandbox/reset`; `tests/test_mutation_guard_routes.py` walks the routes and fails on an unguarded one (the allowlist is empty). The page adds the header in one fetch wrapper; test clients get it by default except tests marked `raw_client`. `phishing._injection_signal`: the "hides instructions" warning is HIGH only for text aimed at an AI; generic IT wording (MFA code, PowerShell, system prompt) is silent, or MEDIUM `hidden_commands` when hidden; `detect_injection` is unchanged. `notes_cortex.short_terms`/`like_passages`: 2-character words use a bounded LIKE scan (2,000 passages, `%`/`_` escaped) merged with the FTS hits.

**Hermes ideas (18 Dec, `docs/HERMES_IDEAS_SPEC.md`, written fresh, no copied code):** taught portal steps repair themselves by code (`teach.replay_with_repair`, staged in `recipe_repair:<id>`, owner approves in Sites, five versions kept); `training/record_runs.py` + `run_recorder.py` turn judged runs on simulated data into scrubbed LLaMA-Factory examples (refuses real data); DM pairing (`bot/pairing.py`, `secretary pairing`, `DISCORD_UNKNOWN_DM`) so only accounts approved on this PC can use the bot.
**Explain (13 Dec, `docs/EXPLAIN_CORRECT_SPEC.md` Package A):** `secretary/explain.py` answers "why did you skip / count / flag X?" from stored facts only (no model); the model's triage reason is stored as untrusted `raw_item.filtered_detail` and shown only as a quote; `detect_explain_request` runs before the model router and leaves "why is the lab due Friday?" to `show_audit`; `GET /api/explain`, `setting.last_explained` for Package B.
**Corrections and lessons (13 Dec, `docs/EXPLAIN_CORRECT_SPEC.md` Package B):** a correction ("you should have kept it", "this is spam", "it's optional") is read by code from the owner's own words (never a model intent), changes one message, lands in `correction` + audit and is undoable; a lesson (`lessons.py`, keep/skip sender or an example for the prompt) is saved only after the signed `save_lesson` card ("Yes, remember" / "Just this once"), and examples enter prompts only as a separate untrusted USER-message block.

**Known gaps (Nov 2026):** on the first 30 real mails the built-in promo rules skipped 0; 9B triage
would skip 3 of them (counts only, no answer key yet). The Gmail
collector reads over read-only IMAP with an app password (`GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD` in
`.env`, filled in by Bosco, never by the agent); until both are set, mail is skipped.
