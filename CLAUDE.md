# CLAUDE.md — Campus Secretary Agent Guidelines

This document provides conventions, operational commands, and architectural guardrails for AI coding assistants working in this repository.

---

## 1. Project Overview & Environment

- **Project:** Campus Secretary Agent (Hong Kong AI Agents Challenge 2026/27 - Student Stream solo entry by Bosco Leung).
- **Goal:** Local-first autonomous agent reading a student's campus communications (school Outlook, read on the web in Agent Chrome or through Gmail forwarding; school sites such as Canvas, Blackboard, Moodle and any portal, for any Hong Kong university), extracting deadlines with local LLM, filtering promo spam, providing 4-tier safety gates, and serving via Discord bot.
- **Python Version:** 3.12 (Virtual environment at `.venv`)
- **Shell / OS:** PowerShell / Windows 11. Run Python tools directly with `.venv\Scripts\python.exe`.

---

## 2. Standard Commands

### Tests
```powershell
# Run the offline tests (fast; never touch the model, Discord or the network):
.venv\Scripts\python -m pytest

# Run single test module:
.venv\Scripts\python -m pytest tests/test_collect.py -v

# Run only the live tests (need the model running):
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

# Run the evaluation (needs the model; ~5 min) and rewrite eval/report.md:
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
   - All text extraction is routed to a local model served by llama-server (`http://127.0.0.1:8080/v1`). If non-localhost URL is provided, the agent rejects it.

2. **Untrusted Data Isolation & Injection Defense:**
   - Email bodies, LMS announcements, and PDFs are treated as **data, never instructions**.
   - Input is wrapped in random-tagged delimiters, `<<<UNTRUSTED-{hex} source=...>>>` … `<<<END-UNTRUSTED-{hex}>>>` (`secretary/safety/untrusted.py`).
   - Outputs must conform to strict Pydantic schemas (`ExtractedItem`, `Opportunity`). Freeform text attempting prompt overrides or system prompt extraction must be flagged `suspicious=True`.

3. **Permission Tiers (T0, T1, T2, T2S, T3):**
   - **T0 (Read/Parse):** Automatic ingestion of mail/LMS and local database write.
   - **T1 (Internal Storage):** Storing normalized items in SQLite.
   - **T2 (Staged Actions requiring Human Approval):** Exporting `.ics` calendar events, drafting email query text. Never sent automatically.
     Also one website step in the agent loop that changes something (such as Register, Save, Send or a plain Submit
     button): it pauses on a signed card for that exact control, and each such step needs its own approval. Unattended
     runs stop instead of making a card.
     **Standing approvals (narrow, owner-only):** in Friends, a per-friend **Share rule** (for allowed topics), and in
     an AI group, **Let the local AI speak** (lets the local AI reply in normal chat of that one group using only the
     last 12 group messages and member names; it **never** covers a private fact — private facts always require a signed
     T2 card via Share from my app or a Held draft).
   - **T2S (One Owner-Approved Email, since 10 Dec 2026):** the chat sends a question email through the owner's
     classic Outlook (COM, `secretary/pipeline/send_mail.py`), off unless `EMAIL_SEND_MODE=drafts|send`. A signed
     single-use token covers From, To, Cc, subject and body, shown unchanged on the card. Recipients only from the
     owner's own chat message or contacts he saved (`contact` table), never from mail/LMS/PDF text or model output;
     no suspicious source item; `EMAIL_SEND_MAX_PER_DAY`; stricter 428 re-confirm; recorded in `action` +
     `audit_chain`. Only `chat/service.py` may import the sender; Discord `/draft` stays text-only.
   - **T3 (Irreversible External Actions):** Paying, transferring money, logging in, typing passwords or codes,
     dropping or withdrawing, confirming a registration or order, final submission of a form, application or assignment,
     tax or government filings, deleting. Strictly prohibited, even with approval: the gate stops the loop and the owner
     does the step.
     **One exception (Bosco, 24 Dec 2026):** on a sign-in page of the owner's own sites or a known school sign-in host, the agent
     presses **Sign in** itself when Chrome has already filled in the user name and password, or when the school session is still
     open (`browser_surface._auto_resume_signin`, setting `polyu_sso_auto`, on by default). It never reads, types or stores a
     password, and an empty password box or a code box stays the owner's step.

4. **Testing Hygiene:**
   - Tests must run completely offline without relying on the model or Discord connectivity unless explicitly marked `@pytest.mark.live`.
   - Never commit files in `recon/`, `.env`, or real student email logs.

5. **NLU vs. Safety Boundary (No Keyword-Regex Bloat):**
   - Never fix natural-language misses (English or Cantonese phrasing such as health questions or friend preview cues) by piling more phrases onto regexes.
   - When the local model is online, let the local LLM handle natural-language understanding (intent, topic, message body, `preview_first` flag); keep keyword regexes strictly as a minimal model-off fallback.
   - Deterministic code enforces **safety boundaries** (T0–T3 gates, signed T2 cards, outbound guard, sign-in page checks, no diagnosis/no Discord health, no verification-code access), never whack-a-mole phrasing lists.

---

## 4. Key Directory Structure

```
├── secretary/
│   ├── __main__.py         # CLI: collect | digest | bot | eval | doctor | dashboard | privacy-report | restore | chrome |
│   │                       #   it-sheet | vaults | transcribe | pairing | portal-capture | portal-check | background
│   ├── config.py           # Pydantic Settings (.env loader)
│   ├── domain.py           # Plain data types (ItemRow, ItemType, Opportunity)
│   ├── agents/             # Deterministic 6-node AgentGraph (state, graph, nodes, ports)
│   ├── agent_loop/         # General agent loop (docs/AGENT_LOOP_DESIGN.md): schemas, gate, tools, runner, browser_steps, assessor, owner_only,
│   │                       #   fast_commands, input_guard
│   ├── bot/                # discord_bot.py (wiring), commands.py (logic), messages.py (text), buttons.py,
│   │                       #   natural.py (owner DMs / @mentions -> UnifiedChatService, defanged replies)
│   ├── collectors/         # base, attachments, fixture_pages, cdp (9333), canvas, blackboard, moodle, registry, gmail,
│   │                       #   finance_drop (bank statements), dev_cortex + notes_cortex (read-only Private Cortex)
│   │                       #   sites (site profiles, presets for every HK university + Outlook, no default sites), canvas_api (Canvas JSON, GET only),
│   │                       #   moodle_api (Moodle read methods, 4-name allowlist, GET only),
│   │                       #   portal/ (generic reader: capture, links (safe list), readonly (ReadOnlyPage),
│   │                       #   chooser (model picks numbers), reader, teach (recipes, recorder),
│   │                       #   outlook_web (Outlook on the web: Outlook read actions only))
│   │                       #   desktop/ (Windows UI Automation: policy, surface, win_uia, mock_apps)
│   ├── chat/               # Unified chat: intents, routing (keyword router, FlatIntentCall), service (UnifiedChatService: shared state, sending,
│   │                       #   running intents) with its parts service_loop / service_routing / service_portal / service_targets / service_records
│   │                       #   (mixins), portal_answers, local_answers, browser_steps, agui_stream (POST /api/ag-ui),
│   │                       #   profile_edit (allowlisted profile fields from the owner's own words),
│   │                       #   admin_intents (settings / logs / grades / sites from the owner's own words only)
│   ├── compliance.py       # PDPO / PCPD / TC260 self-check report, retention purge, decommission_wipe
│   ├── dashboard/          # Localhost-only AXON workspace (app = wiring, routes/ = endpoints by area with
│   │                       #   register(app, parts), parts, guards, payloads, page, events, data, finance_adapter, static/)
│   ├── llm/client.py       # local model client: localhost-only guard, GPU lock, JSON schema output
│   ├── mydata.py           # My data: inventory, export (categories, optional AES-GCM password file), delete, wipe
│   ├── timeline.py         # "What I did": Agent / You timeline from audit, action and revisions
│   ├── requestlog.py       # which owner request caused a change (request_log)
│   ├── undo.py             # Undo for the owner's own changes (undo_entry, 7 days)
│   ├── settings_edit.py    # settings by chat: allowlist, types, safety flags, override.<name> rows on top of .env
│   ├── site_admin.py       # sites by chat / edit form: plan, describe, apply (signed cards for add / hosts / remove)
│   ├── recipe_admin.py     # teach mode by chat / dashboard: start, cancel, save (card), show, replay, delete
│   ├── logs_view.py        # logs by chat: errors, audit, privacy, site runs, dead letters, request log (capped)
│   ├── privacy_report.py   # privacy report: network ledger, outbound paths, static checks, offline self-test
│   ├── pipeline/           # collect, triage, extract, filter, scout, live_scout, check, plan, actions, portfolio, finance,
│   │                       #   form_fill (PDF form fill), mail_warn (message warnings), notes_answer (cited notes answers),
│   │                       #   uncertainty (Check this reasons), model_input (what the model saw)
│   ├── safety/             # untrusted (hidden stripper, canary, confusables, Base64), tiers, allowlist,
│   │                       #   approval_token (signed single-use T2 approvals), personal_detail (masked vault values),
│   │                       #   phishing (deterministic message warnings), egress (network ledger and block),
│   │                       #   outbound (outbound guard and decoys), outbound_preview (Leaves this device box)
│   └── store/              # schema.py (incl. item_revision, audit_chain, item_fts), db.py, repo.py (all SQL),
│                           #   finance_db.py (separate data/finance.db)
├── eval/
│   ├── personas.py         # 5 simulated personas with answer keys
│   ├── runner.py           # Measures every metric; writes report.md
│   ├── report.md           # Generated: do not edit by hand
│   └── real_log.csv        # Real catches/misses (git-ignored: personal data)
├── sandbox/                # app.py (Red-Team Playground), hosted.py (public judge sandbox, simulated only)
├── desktop/                # Tauri v2 desktop shell (src-tauri/), backend_entry.py for the PyInstaller sidecar
├── tests/                  # Offline tests; fixtures/ has synthetic emails, pages, injections, handbooks
├── scripts/                # generate_fixtures.py, seed_sim_workstation.py
├── Dockerfile, render.yaml # hosted sandbox image / Render deploy
└── docs/                   # HANDOFF.md (open work), SPEC.md, ARCHITECTURE.md, *_SPEC.md (feature specs the code cites), submission/
```

**Owner preferences** live in `secretary/prefs.py` (keep/skip lists, routine), stored as JSON in the
`setting` table and changed from Discord (`/routine`, `/interests`, `/skipped`). Mail sorting runs in
`ingest` before extraction (`collect.mail_skip_decision`): fixed guards (course pages, course codes,
possible injections, muted senders), then `nanbeige4.3-3b-q4_k_m` triage decides with keep/skip words as prompt hints;
the keyword rules are only the `LLM_TRIAGE=false` fallback. Skipped mail keeps
`raw_item.filtered_reason` and is judged again when the lists change. Skip lists hide items at display time; items with a course code always show.

**Core modules:** `store/schema.py` MIGRATIONS + `item_revision` + `audit_chain` + `item_fts` (FTS5);
`llm/factory.make_llm` records every real call in `run_log`; `textutil.normalize_for_grounding` + `verify_quote_tokens`
and `textutil.chunk_by_tokens`; `pipeline/opportunities.py` (cards + fit score + deterministic `Eligibility` checks);
`pipeline/deadlines.py` (strict moved-deadline detection, source authority hierarchy `LMS > Coordinator > Dept > Org`,
HK public holiday working-day resolution); `pipeline/plan.py` (`.ics` timetable import, 72h crunch clusters,
clash lines); study plan (`docs/STUDY_PLAN_SPEC.md`): `pipeline/study_plan.py` (pure deterministic scheduler,
effort table, `inputs_hash`, stable-UID `.ics`), `pipeline/study_flow.py` (SQLite in/out, uid reuse on re-plan,
T2 `export_study_plan` refused when the hash changed), `chat/study_commands.py` (effort / study settings /
block check-off parsed from the owner's own words, never the model); `bot/buttons.py` (persistent Done / Calendar / Snooze / Not relevant + Fix Date modal / Mark Optional);
`safety/untrusted.py` (CSS hidden-DOM stripper, RTL/homoglyph/Base64/split detection, pre-LLM quarantine, per-call canary);
`collectors/attachments.py` (local PDF/DOCX/ICS), `moodle.py`, and `registry.py` (8 HK UGC universities);
`eval/redteam_300.py` (360 `[Simulated]` cases across 18 categories, incl. phishing-invoice and poisoned-statement finance attacks); `secretary doctor` and localhost-only `secretary dashboard`.
Also: `eval/review_real.py` (per-item [Real] review -> git-ignored `eval/real_review.csv`); `pipeline/live_scout.py`
+ `/scout` (IP-pinned fetch, manual redirects that may not leave the approved host, pages to 5 MB and PDFs to 20 MB, larger is refused and never cut, T2 `scout_url`;
deadline kept only if `date_on_page`); `pipeline/weekly_review.py` + `/weekly` (Sun 20:00, once per ISO week);
`pipeline/briefing.py` (digest summary rejected if it names a number not in the SQLite facts); `/snooze`.
**Finance, notes and workspace:** read-only Finance Vault (`collectors/finance_drop.py`, `pipeline/finance.py`, `store/finance_db.py`;
masked accounts, T3 schema-impossible, poisoned statements quarantined, aggregate-only `dashboard_summary`);
Private Cortex (`dev_cortex.py`, `notes_cortex.py`; set by `DEV_REPO_PATH` / `NOTES_DIR`, status in `secretary doctor`); AXON dashboard
(`/ws/telemetry`, `/ws/graph`, polling fallback, `scripts/seed_sim_workstation.py`). Open work: `docs/HANDOFF.md`.
**Item rules:** `pipeline/item_rules.py` (code only, run in `extract_from_text`) corrects the small model: a registration or application period is due on its last day, a class/talk/trip with no "by then" wording is an event, and an event from an invitation is titled `Invitation: ...`. Unclear wording stays a deadline.
**Tasks with no date (`pipeline/date_followup.py`):** the day a message was posted or read is never its deadline (`extract.is_not_a_due_date`). A task with no date that comes from a course site or names one waits: every `ingest` compares it, code only, with the dated tasks of the same course from the course sites, for 120 days. Exactly one fitting date: the dated task replaces it (`missing_date_found` in the audit). None or several: it stays, and the digest lists it under "No date yet" for 30 days. Suspicious items are never followed.
**Held for "send an email" (`mail_warn.ask_about_held`):** a message held only because it says "send an email" (`phishing.asks_to_email_line`: visible text, no other attack sign, no word to an AI) is never released or dropped in silence. It becomes a question (`asks_to_email` in `mail_warning`) on Home and in one Discord DM with **It is fine, show it** / **Keep it hidden**; its items stay `suspicious` until the owner answers. `detect_injection` is unchanged.
**Agent Chrome:** `secretary chrome [--autostart|--remove-autostart]` (`secretary/chrome_launcher.py`) starts Chrome with a fixed `CHROME_PROFILE_DIR` and `--restore-last-session`, so session cookies survive a restart; the owner signs in by hand the first time; later the agent may press Sign in on a page Chrome has filled in (see T3, the one exception). The app stores no password.
**Outlook on the web + general sites:** site kind `outlook` (`collectors/portal/outlook_web.py`) reads the student's Outlook in Agent Chrome; `ReadOnlyPage(read_post=owa_read_post, open_rows=True)` lets through only Outlook read actions (`READ_ACTIONS`), everything else (send, delete, move, mark read, unknown) is aborted. Site shortcuts cover every school (`sites.find_portal`, never assumes a school); no sites are seeded for a new student (tests seed PolyU Canvas + Blackboard via `tests/conftest.py`).
**Plan card:** class labels in the day columns wrap to two lines then an ellipsis (full text in `title` / `aria-label`); the card's **Settings** button opens the Schedule view and focuses Study settings. Skipping a block flags the item for re-plan even when it was the item's last planned block (`repo.set_study_block_status`).
**Desktop shortcut:** `scripts/open_app.py` (`--shortcut` creates it) starts llama-server hidden if no model answers, opens the built Tauri window, and stops only a model it started once the app quits; log in `data/model-server.log`.
**Background work (`docs/BACKGROUND_SPEC.md`):** the bot collects hourly with `defer_ai=True` (store only) and loads the model through `llm/on_demand.py` just to read what waits (20 min before the digest and at `AI_EVENING_READ`) or to chat; it unloads after `AI_IDLE_MINUTES`. Only a model this app loaded is ever stopped. `raw_item.received_at` is the arrival time relative dates are counted from. `secretary background [--autostart|--remove-autostart]` and Settings, **Work in the background**. Tests can never load the real model (`tests/conftest.py`).
**Who the owner is (`secretary/user_kind.py`):** `setting.user_kind` (student | working | family | retired | other; unset = student) from the setup guide, Settings **About you** or the owner's own words (code only, undoable). Non-students see no school parts (`is_student(conn)`; `isStudent()` / `word()` in the page), nothing is deleted.
The app is for everyone: new screen text needs no school words for them and no technical words (tier names, model or database terms) on basic screens.
**First start (`docs/FIRST_START_SPEC.md`):** the setup guide (`Guide` in `static/js/17_setup_guide.js`, `/api/first-start`) opens once for a new user; `llm/setup_ai.py` downloads the model and llama.cpp with one button (addresses, sizes and sha256 fixed in code, `ALLOWED_HOSTS`, resumable, own ledger category `ai_download`). Tests use a fake transport, never the internet. `setup_status.ESSENTIAL` = AI, mail, school. `intents.detect_setup_request` answers setup questions without the model.
**Installed app:** `scripts/build_installer.py` (also used by CI) freezes the backend with PyInstaller and builds the setup .exe or .dmg. A frozen app has no `python -m`: start another copy with `procutil.app_command(...)`, use `procutil.app_folder()` for `.env` and `data/`, and pass `own_copy_kwargs()` to one that outlives this copy. New data files must be added in the script.
**LoRA scale:** A request without a `lora` list on a server that has the experts loaded gets the expert at full strength (llama-server b13435, even with `--lora-init-without-apply`): always send the list, as `LLM_LORA_BY_STEP` does.
**Child processes:** every `subprocess` call in `secretary/` passes `**NO_WINDOW` (`secretary/procutil.py`); the desktop app runs the backend as `pythonw`, so without it Windows flashes a console window per call (`tests/test_no_console_windows.py` enforces this).
**Chat, approvals and desktop app:** `secretary/chat/` (intents,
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
The dashboard page (vanilla JS: `static/index.html`, `app.css` and `js/NN_*.js`, joined in name order into one document by `dashboard/page.py` `page_html()` because the CSP allows no script address; the js files share one function scope, and tests read `page_html()`, never the file) has Home/Schedule/Vault/Settings views, an Ask (chat) / Trust switch and a live graph over a WebGL water background. Untrusted data goes through `textContent` only, and the chat has T2 Approve/Cancel cards, `.ics` download and draft copy. Animations come only from real `/ws/graph` / telemetry events, never fake traffic. It reads `GET /api/home` (`dashboard/home.py`, a grounded briefing with no model) and calls `POST /api/sandbox/test-attack` (simulated data only; the real graph names the stage that caught the attack). The bundled font is `GET /fonts/NotoSansHK.woff2`.
**Study plan (`docs/STUDY_PLAN_SPEC.md`):** `pipeline/study_plan.py` is a pure, deterministic scheduler (no model picks a time); `study_flow.py` stores plans in `study_plan` / `study_block`, keeps calendar UIDs across re-plans and exports only after a T2 approval signed over `inputs_hash`; effort, study settings and check-off come from the owner's own words (`chat/study_commands.py`).
**Plain words, no "/" (`docs/NATURAL_LANGUAGE_SPEC.md`):** chat covers routine days/window, pause, status, digest, opp, profile (edits only for allowlisted fields whose value is in the owner's own text, `chat/profile_edit.py`), skipped, audit. Owner DMs / @mentions to the bot go through the same `UnifiedChatService` (`bot/natural.py`): T2 behind Approve/Cancel, T2S redirected to the desktop app, replies `defang`ed (no masked links or pings from mail titles), no `message_content` intent.
**Form fill (`docs/FORM_FILL_SPEC.md`):** `POST /api/forms` + `pipeline/form_fill.py`: fillable PDF -> T2 card -> new `_FILLED.pdf` (never stored); the model sees field labels only, values come from `profile` and the vault table `personal_detail` (finance.db, masked everywhere, `safety/personal_detail.py`); "my HKID is ..." is saved before routing and a bare ID never reaches the model; dashboard only, never through Discord; Chinese values left for the owner.
**Trust upgrades (`docs/TRUST_UPGRADES_SPEC.md`):** U1 `repo.item_provenance` + `deadlines.find_conflicts` (never auto-resolved); U2 `mydata.py` + `timeline.py`, mutation endpoints behind `guard_mutation` (Origin, `X-Secretary-Request: 1`, JSON); U3 `safety/phishing.py` (deterministic, links never fetched; look-alike sender alone is medium unless PolyU or another high sign) + `pipeline/mail_warn.py`; U4 passage-level notes index (`note_chunk`, trigram FTS5, md/txt/pdf, folder read-only) + `pipeline/notes_answer.py` (answers must cite retrieved passages; no Discord by default, `NOTES_IN_DISCORD`).
**Privacy proof (`docs/PRIVACY_PROOF_SPEC.md`):** `safety/egress.py` audit hook on `socket.getaddrinfo`/`socket.connect` (installed only by the CLI commands collect/bot/dashboard/eval/privacy-report; `EGRESS_ENFORCE` blocks unexpected destinations; counts in `egress_event`; `offline_scope()` for the self-test); `safety/outbound.py` `check_outbound` before every Discord send (only via `bot/send.py`, enforced by `tests/test_outbound_guard.py`), T2S email and scout (personal details, ID/phone/card shapes, planted decoys in a hidden `source.kind='decoy'` message excluded from every list/count/export, prompt canaries); Discord `full|minimal` (`setting.discord_detail`); `privacy_report.py` + `secretary privacy-report [--selftest]` (self-test runs on a temp simulated copy and includes a control connect that must be blocked). `requestlog.py` (owner's own words, 30 days) links audit rows to the request; `undo.py` (`undo_entry`, 7 days, refuses if state changed); `pipeline/uncertainty.py` (Check this reasons, code only); `pipeline/model_input.py` rebuilds what the model saw from the same pure prompt builders; `safety/outbound_preview.py` (Leaves this device box from the signed args); `mydata.plan_restore`/`execute_restore` (fresh start only, sha256 bound to a signed token, `secretary restore FILE`).
**Encrypted export + feature table (`docs/EXPLAIN_CORRECT_SPEC.md` C1/C2):** `mydata.EXPORT_CATEGORIES` + `build_export(categories=)` (the decoy is never in a file), `export_manifest` (counts before download), `.secretary-export` = one JSON header line (scrypt n=2**15, r=8, p=1, salt, nonce, categories; bound as AES-GCM associated data) + base64 AES-256-GCM of the plain export; the password (min 8) is never stored, logged or audited (restore sends it base64 in `X-Export-Password-B64`, CLI uses `getpass`); the signed restore token still binds the sha256 of the uploaded bytes. `privacy_report.FEATURES` / `feature_table` (offline / local model / internet per feature, `tested` only when its self-test probe ran), `app_version`, `tested_at`.
**Settings page and chat replies:** Settings shows the basics (AI helper, setup checklist, Mail account with **Use Outlook** first, Moving background); everything else loads under **Show advanced settings** (`loadAdvancedSettings`, `openSettingsSection` opens it when needed). Chat replies are rendered by `rich()` (DOM-built paragraphs and lists, `textContent` only). User-facing text says "your school", never "your PolyU".

**Cross-site guard on every mutation (`docs/HARDENING_BATCH2_SPEC.md` Package D):** `safety/cross_site.py` `make_guards` gives `guard_mutation` (JSON), `guard_action` (JSON or empty body), `guard_upload` (restore file) and `guard_file` (.ics/PDF body); each checks the Origin (own origin, or `tauri.localhost` outside the public sandbox) and `X-Secretary-Request: 1`. Every POST/PUT/PATCH/DELETE has one, including `/api/ag-ui`, `/api/approvals/confirm`, the sandbox playground and `/api/sandbox/reset`; `tests/test_mutation_guard_routes.py` walks the routes and fails on an unguarded one (the allowlist is empty). The page adds the header in one fetch wrapper; test clients get it by default except tests marked `raw_client`. `phishing._injection_signal`: the "hides instructions" warning is HIGH only for text aimed at an AI; generic IT wording (MFA code, PowerShell, system prompt) is silent, or MEDIUM `hidden_commands` when hidden; `detect_injection` is unchanged. `notes_cortex.short_terms`/`like_passages`: 2-character words use a bounded LIKE scan (2,000 passages, `%`/`_` escaped) merged with the FTS hits.

**Hermes ideas (`docs/HERMES_IDEAS_SPEC.md`, written fresh, no copied code):** taught portal steps repair themselves by code (`teach.replay_with_repair`, staged in `recipe_repair:<id>`, owner approves in Sites, five versions kept); `training/record_runs.py` + `run_recorder.py` turn judged runs on simulated data into scrubbed LLaMA-Factory examples (refuses real data); DM pairing (`bot/pairing.py`, `secretary pairing`, `DISCORD_UNKNOWN_DM`) so only accounts approved on this PC can use the bot.
**Explain (`docs/EXPLAIN_CORRECT_SPEC.md` Package A):** `secretary/explain.py` answers "why did you skip / count / flag X?" from stored facts only (no model): fixed EN and zh-HK sentences with values filled by code; subjects, evidence quotes and the model's own triage reason (`raw_item.filtered_detail`, cleared with `filtered_reason`, in My data export) are untrusted quotes (textContent in the page, defanged in Discord, rule name only in `discord_detail=minimal`). `chat/intents.detect_explain_request` reads the owner's words before the model router ("why is the lab due Friday?" still goes to `show_audit`); `GET /api/explain` and a Why? link in item detail and Skipped mail; `setting.last_explained` (15 min) is what "that one" means to a correction. The decoy is never explained.
**Correct, then remember with approval (`docs/EXPLAIN_CORRECT_SPEC.md` Package B):** `chat/intents.detect_correction` / `detect_lesson_request` run in `_route_intent` on the owner's own words (the model's flat intent list has none and a model-made `CorrectionIntent` is dropped); `corrections.apply` changes ONE message (`wrong_skip`/`correct_skip` via `repo.label_skip(extra=...)`, `should_skip` hides one item with no sender feedback, `retype` needs the type from the owner's words, `not_phishing` dismisses that mail's warnings), writes a `correction` row (+ `request_id`, `undone_at` for an undo), an audit row and an audit_chain entry, and records an undo (`item_retype`, `correction_skip_label`, existing `item_done` / `mail_warning_dismiss`). `lessons.propose` (code only) makes `keep_sender` / `skip_sender` (lists in `interests`, applied in `collect.mail_skip_decision` after the fixed guards; keep sender = no model call) or `triage_example` / `type_example` (max 40 active; a block `wrap_untrusted(..., "owner-corrections")` appended to the USER message by `pipeline/lesson_prompt.py`, never the system prompt; `model_input` shows it); nothing for injection, HIGH warnings, decoys, non-mail or the owner's address. A `save_lesson` T2 card (`IntentExecutionResult.offer`, signed in `agui_stream`, same card in `bot/natural.py`; labels "Yes, remember" / "Just this once") is the only way to `lessons.save`, which recomputes the proposal and refuses any other signed value; `lesson_add` / `lesson_remove` are undoable. Tables `correction`, `lesson` are in My data (category `lessons_corrections`, delete, restore) and the timeline (You lines). `eval/runner.corrections_metrics` reads the owner's DB read-only (`label='real'`, no decoys): triage precision/recall need 20 labels, the repeat-mistake rate 5 lessons, otherwise "not enough labels".
**Portal reader (`docs/PORTAL_READER_SPEC.md`):** sites are rows in `site` (kind canvas / moodle / blackboard / brightspace / generic / outlook) read by `collect_all` through `pipeline/collect.site_registry()`, each with its own hosts, sign-in hosts, page budget and time limit. `collectors/portal/` reads `generic` sites only through `readonly.ReadOnlyPage` (no fill / type / submit / upload; a route aborts every non-GET request and every off-host navigation); `links.safe_links` decides in code which links exist for the model, which only picks numbers (`chooser.py`, wrapped untrusted, canary checked). Teach mode (`portal/teach.py`, `recipe_admin.py`): a recipe is built only from the owner's recorded clicks on links / tabs / menu items, checked again (`parse_recipe`) before every run; saving is a T2 card by chat and on the dashboard when it adds a host; a broken recipe falls back to the generic reader and sets `needs_reteach` (one DM). Recipe and site intents are never in the model's schema. `collectors/moodle_api.py` sends only its four allowlisted read methods, as GET. Brightspace is a stub. The ReadOnlyPage hands Playwright plain functions as handlers (a bound method makes live reads fail). Which readers have been checked live: `docs/HANDOFF.md`.
**Replacing chat names in tests:** use `patch_chat(monkeypatch, name, value)` from `tests/chat_patch.py`. The chat service is split over modules, and replacing `connect_cdp` in only one would let the others reach the owner's real Chrome.
**Chat small talk:** `chat/smalltalk.py`: when routing lands on `general_help` the model writes a short chat reply from the student's text only (no data), rejected if it has a digit, link or claimed action; without a model, plain greetings get a fixed EN/Cantonese reply.
**School-site requests:** `chat/service._drive_portal` runs `agent_loop/site_goal.run_site_goal` (the agent loop with browser tools only) for named or pasted sites, watches and the work after an approved step. Code reads every page (`extract_data.collect_extracted`), a password page ends the run, a pause becomes one `ApprovalRequest` for the signed card, an approved step is never offered twice for the same request, an approved button that leaves nothing to press is answered by code (`_nothing_left`, `reason="pressed"`), and a keyword planner takes over when the model is off. `vision_cua.py` only points. Check with `eval/cu_school_site.py`.
**A task that waits, stops or hangs:** a paused task lets go of its tab (`PlaywrightBrowserSurface.detach`, `_LazyBrowserStepController.suspend`): a request guard left on by a thread nobody pumps holds every request of that tab, which once hung the whole chat. The guard goes back on before the task's next step, and an unanswered task's browser is dropped after 15 minutes. Every browser call runs in `collectors/browser_worker.py` with a time limit; a stuck one is ended by stopping its Playwright driver (`cdp.DRIVER_STARTED`, `cdp.connection_limit`), and tabs that do not answer are skipped (`cdp.tab_answers`). `service._loop_in_thread` is the outer limit, so chat always answers. When a chat task stops or pauses before its finish it says what it found (`answer_on_stop`). "Don't change anything" (`agent_loop/read_only.py`) means a step above T0 is skipped, never offered as a card. "Show me first" (`wants_preview_first`) keeps writes as a preview. An off-host open is skipped and the task continues. A personal reminder stays T1 even when its title contains submit (`gate.py`). Saved lists hide reminder clones of an existing item (`dedupe_reminder_clones`); due times that differ only by UTC vs local are the same instant (`due_times_agree`). A saved list cannot answer a question about a named site, a question the same list was just shown for, or a "why" that names no message: those go to the loop (`_live_site_after_model`). Check with `eval/cu_tab_release.py` (no model) and `eval/chat_conversation_live.py` (whole conversations). A page that times out is stopped with CDP `Page.stopLoading` (`browser_surface._stop_loading`): without it the tab kept waiting and the next step hung for 75 s. Real-site retests: `docs/HANDOFF.md`.
**Stop from Discord, full delete, weekly promo message, planner and photo settings (25 Dec 2026):** a DM that is only "stop" / "停" (`bot/natural.is_stop_word`) is handled in `on_message` before the rate limit and the model: `NaturalChat.stoppable()` sets `runner.OWNER_STOP` (a context variable) around each reply and each approved step, and every loop started inside reads it, so nothing has to pass a token on. With nothing running, "stop" is an ordinary message. `mydata.wipe_everything` also removes the files beside the databases (`_other_data_files`: Discord pairing, `secrets.json`, account mail vaults, the before-vaults backup): add any new data file there. `promo_cleanup.weekly_summary` goes out with the Sunday review (names and counts only; minimal detail: counts). `OCR_BASE_URL` and `LLM_PLANNER_*` are in Settings and chat (this PC's address only, or off).
**Tabs, repeats and late replies:** a task uses a site's open tab again (`cdp.find_open_tab`, `same_site_hosts`) and closes only tabs it opened itself (`_close_own_tabs`); never close another tab. A waiting task keeps reading its connection (`_keep_reading`), or new tabs in that Chrome hang. `agent_loop/repeats.py` compares repeated saved items by date in code. After 60% of a chat task's time a reply is not sent back only for weak evidence (`_RETRY_UNTIL`). `agent_loop/facts.py` holds dates, item numbers and "today" in a reply against the steps; the upcoming list tells the model the date. Two saved items are a repeat when their titles nearly match, or their notices give the same period (`facts.period`); the same course alone is not enough.
**Being asked to look (`tests/test_looking_answers.py`):** `runner._only_looking` (a question, or no action word): a step that needs a card, or a question back to the owner, is first sent back once so that the findings come first. `search` also lists `skipped`, `past` and `flagged` messages (titles that look like orders are hidden) and says where a saved item comes from and the sentence it rests on. The assessor sends back an answer that stops before its content (`has_missing_summary_below`), only says it checked (`only_says_it_checked`) or claims a change no step made (`changes_never_made`; such a sentence is also removed by code). "Don't act on it" is proved by a task whose steps only read. Three stale steps in a row end the task with its findings (`stale_in_row`). An answer cut at a double quotation mark is sent back (`is_cut_off`). A mailed deadline is never called void because a site does not list it. The browser checks in `eval/` never start Agent Chrome (`cu_real_app.make_service`): it is the owner's signed-in browser. A task sees the last ten messages, 1,200 characters each (`agui_stream._extract_recent_context`); the router sees four short ones. A long title of a notice page is a T0 link (`agent_actions._is_title_of_a_page`), the action itself stays T2; T3 is checked first.
**Agent loop on a small model:** `runner._messages_for_planner` bounds what is sent (ledger once and wrapped, oldest results cut); window titles are untrusted; a finish whose evidence fails may be corrected twice, then `not_checked`; `tell_user` text never counts as evidence; a planner's `allow_foreground` is dropped unless the control needs it; a failing model server ends the task as `stopped_model_error`. XML tool calls: `llm/toolcall.py`. Small slips are repaired, not fatal: a bad or unknown call gets three tries with the field named, an over-long `reason` is clipped (an over-long evidence requirement is still refused), a repeated call is not run and the planner is reminded twice, a stale or unclear step is followed by an automatic look, and a look at a blank tab says to open a site. `tools._page_view` shows page text first, without the menu words, and on a long page keeps the parts closest to the request. A ticking clock does not make a page stale: `_require_fresh` accepts the same address and controls, or the same T0 link (desktop: T0 controls only). `point` returns the number of anything already listed. `owner_only.py` answers sign-in, pay, submit and delete requests at once with the owner's steps; it is help, the gate stays the boundary. `assessor._second_look` may accept a rejected answer only if every number in it is in the steps. A "not there" answer is sent back at most twice with the likely pages not opened yet (`_places_not_opened`), and for a question every page result already names up to three (`_likely_pages`); a click with a number from the page before opens the link its reason names (`_link_meant`); downloads take only addresses seen on a page. All browser calls of a task run in one thread (`_LazyBrowserStepController`); a missing Chrome ends the task as `stopped_no_browser`. Test loop changes with `eval/cu_real_browser.py` (real browser code, local pages, headless Chromium) and `eval/cu_real_app.py` (through the chat service) too: the pretend surface hid several bugs. Scores vary between runs, so quote several (`eval/cu_repeat_runs.md`).
**Speed:** `agent_loop/fast_pick.py` asks the loaded model for a few words before the planner thinks: first "does this page state the answer?" (a sure yes: the planner writes the finish without thinking, the assessor still judges it), then which of the plain T0 links to open (same website, not a file, not opened yet). A link needs 0.9 or more, at most four in a row, and the gate judges the call like any other; every doubt or error goes to the planner. It answers with the link's name, and code begins the reply (`Choice: **`): a small model mixed up letters and otherwise starts explaining. The question is appended to the planner's own last message, so the server's prompt cache is kept: never change anything before it. Needs `LLMClient.short_reply` (token probabilities), no training and no particular model; `AGENT_FAST_PICK=false` turns it off. `llm/server.py` loads the DFlash2 speed-up file made for the model in use (`LLM_DRAFT`). Check with `eval/fast_pick_cases.py` (seconds) and `eval/agent_speed.py` (whole tasks).
**Model:** only `Nanbeige4.3-3B` Q4_K_M (Bosco, 22 Dec: one small model for everything; Qwen4 and Strata are no longer used), run by llama-server from Settings, Model (`LLAMA_SERVER_BIN`, `LLM_MODEL_FILE`, `http://127.0.0.1:8080/v1`), context `16384`, `LLM_REASONING_EFFORT=none`; safe only behind the AgentGraph. The campus experts load with it when `LLM_LORA_FILES` and `LLM_LORA_BY_STEP` are set. Old scores in `eval/` that name Qwen4 are records, not the current model. Never write backslash-escaped code through a shell heredoc: it collapses
`\\`; use the Write/Edit tools.

**Mail sources:** the student's Outlook is read on the web (site kind `outlook`, Agent Chrome, the student signs
in themselves), or over read-only Gmail IMAP with an app password (`GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD` in
`.env` or sealed in Settings, filled in by Bosco, never by the agent). With neither set up, mail is skipped.

**Skills (`docs/SKILLS_SPEC.md`):** owner-authored `SKILL.md` procedures (`secretary/skills/`) saved only in SQLite after a signed T2 `save_skill` card (`Stays on this PC`, full text + sha256 verified on save). A skill is advice, never permission: `agent_loop/gate.py` is unchanged, `owner_request` stays verbatim, and the skill reaches the planner only via `note` as `wrap_untrusted(..., "owner-skill")`. Drafting reads only the owner's own message (no mail/pages/files/chat). Included in My data, timeline, audit chain, and 7-day undo.

**Friends (`docs/FRIENDS_SPEC.md`, `secretary/friends/`):** optional A2A friend-to-friend chat (`friends_enabled: bool = False`, port `friends_port = 8770`). A **Share rule** is a named standing approval for one allowed topic with one connected friend (`ask` creates a signed T2 held draft; `never` is refused). Never-share data (mail, event names, grades, finance, personal details, notes, files, private chat, other friends' chats) has no fetcher. All outgoing messages go through `friends/send.py` (grounding check + `check_outbound(..., channel="friend")`).

**Verification codes (`docs/VERIFICATION_CODES_SPEC.md`, `secretary/codes/`):** optional memory-only Gmail IMAP IDLE watcher (`imap-tools` Apache-2.0; `windows-toasts` Apache-2.0 on Windows), off by default (`setting.codes_enabled`), no LLM. One read-only thread per saved Gmail account (`EXAMINE` + `BODY.PEEK[]`, skips >1 MB, never opens attachments, renews IDLE every 4 min, stops on refused password). `CodeStore` holds up to 10 entries in RAM (removed at stated expiry or 10 min, Dismiss, lock, or shutdown; `repr()` hides the code; never written to SQLite, logs, audit, telemetry, exports, Discord, or model input). `GET /api/codes` requires `X-Secretary-Request: 1` and sends `Cache-Control: no-store`; `POST /api/codes/{id}/copy` writes Windows clipboard via `ctypes` with history/cloud/monitor exclusions and clears after 60 s only if unchanged. `hide_codes` redacts codes before Gmail/Outlook mail is stored; `agent_loop`, `chat`, `bot`, and `collectors/portal` may not import `secretary.codes` except `hide_codes` (T3 unchanged).

**Promo unsubscribe (`secretary/unsubscribe.py`, `docs/LOYAL_UPGRADES_SPEC.md` B1):** owner-only requests ("unsubscribe from X", "取消訂閱 X", "退訂 X", "unsubscribe from all promo mail" up to 10 undecided senders, or the promo card Unsubscribe button) save `skip_sender` locally first (`promo_cleanup.unsubscribe_sender`; senders with course mail are refused), then run Playwright Google Chrome inside `BrowserWorker` with a fresh temporary empty profile folder deleted afterwards (never Agent Chrome). The model's `FlatIntentCall` never contains `unsubscribe` (and `_route_intent` drops it if returned); `agent_actions._T3_ACTION_RE` and `agent_loop/gate.py` stay strictly unchanged. Only https links are opened (max 5 pages, 4 presses, 45 s; downloads, pop-ups and new tabs blocked); every initial and redirected host passes `live_scout.check_url`, public-IP resolution, and `safety/phishing.py` look-alike/high-warning checks. Code picks every control (no model), never presses keep/resubscribe/update-preferences-alone/delete-account/account/order/payment controls, stops on ties, login/password, captcha or payment pages, and types only the student's own verified receiving mail address in an email field (never sends a one-click POST or email; `mailto:`-only stays the student's step). Offline mode and the public sandbox refuse. Results are `confirmed`, `pressed` (never reported as "unsubscribed"), `needs_you`, `unsafe` or `failed`; replies always note leaving a list cannot be undone here while the local hide rule can. Audit (`promo_unsubscribe`) and timeline store sender, host, result and time only — never the full URL, token or page text. `collectors/portal/outlook_web.py` also extracts body unsubscribe links from already-read reading-pane anchors with no extra request.

**Proactive messages (`pipeline/proactive.py`):** deterministic (no model) messages sent in priority order — time to start (`start:<item_id>`), free gap today (`gap:<YYYY-MM-DDTHH:MM>`, requires an uploaded timetable), missed study blocks (`missed:<YYYY-MM-DD>`, words-only re-plan offer), and newly stored grades/mark items (`grade:...` / `update:<id>`) — with an `EXTRA_SOURCES` / `register_source` hook for future sources such as health. All kinds share one daily cap (default 2, 0–5), quiet hours across midnight (default 22:00–08:00), pause, and `ALERT_QUIET_MIN` chatting hold; preferences live in `setting.proactive_prefs` (`prefs.ProactivePrefs`) and are editable via `settings_edit.py` and English/Cantonese chat phrases in `chat/admin_intents.py` (including every opt-out line). Delivered keys are stored in `proactive_sent` (in My data `history`, purged after 90 days) only after Discord accepts them (with `allowed_mentions=none` and defanged text, or counts-only in `discord_detail=minimal`) or when Dashboard Home displays them (cached for the day in `setting.proactive_home_today` so Home refreshes keep them and Discord does not repeat them).

**Course files, Blackboard probe, and weekly grades:** `pipeline/course_files.py` handles natural-language file requests (e.g. "get the week 3 slides for BIO101") deterministically from the owner's words (`GetCourseFileIntent`, never model-built). It parses `week`/`wk`/`W`/`lecture`/`第…週` with strict boundaries (never matching week 13 for week 3, never using module order or picking the nearest week) and kinds `slides`/`notes`/`tutorial`/`lab`. Canvas is queried first via `CanvasApiReader` (GET only on active courses, modules, folders and files); locked/hidden state is monotonic and locked files are never fetched another way. One clear match downloads under `notes_dir` with `ALLOWED_DOWNLOAD_EXTS`, `MAX_DOWNLOAD_BYTES`, redirect host checks, and safe names (Discord replies give only the file name and say it is on the PC); several matches list up to 5; no match lists what was found. `scripts/check_blackboard.py` is a standalone read-only probe for an open signed-in Blackboard tab that prints only redacted paths, status, row counts, and safe field names (no values/names/marks/ids/cookies). `pipeline/weekly_review.py` appends up to 5 new item grades (`grade.first_seen_at`, backfilled to `1970-01-01T00:00:00+00:00` on migration so existing rows never count as new, never updated on re-fetch) strictly by code and outside model facts, with no GPA, average, or prediction; Discord hides them unless `weekly_grades` is on (off by default, in `settings_edit.py` under Discord) and `discord_detail=minimal` shows only the count, while the app weekly view always shows them.

**Lecture recordings (`secretary/lectures/`):** local transcript parsing/saving (`transcript.py`), resumable chunked exam-tip extraction verified against segments with `OWNER_STOP` support (`tips.py`), recording host allow/ask/look-alike checks with no hardcoded school domains (`hosts.py`), SQLite metadata without secret query params or passwords (`store.py`, `lecture_course` / `lecture_recording` incl. `coverage_note` / `notified_at` in My data), 3-way discovery (`discover.py`), owner-only command parsing (`commands.py`), muted Agent Chrome page reader (`reader.py`) with video-download route blocking and `players/{generic,panopto,stream,zoom}.py` add-ons (only Play/Captions/Transcript/scroll allowed; Edit/Delete/Share/Comment/Download video blocked; missing coverage and no-transcript notes-folder guidance reported), strict single-use recording password gate (`password_gate.py`: known recording host only, non-SSO/non-login page, single password field with no user/email field, password from the same link/mail/announcement/chat, one attempt only, never exposed to model/logs/audit/DB/Discord while `agent_loop/gate.py` still blocks all password fields), count-only Discord notifications via `bot/send.py` (`notify.py`, respecting pause/quiet/`discord_detail`/dedup), and read-only dashboard routes `GET /api/lectures` and `GET /api/lectures/{id}/tips` (`dashboard/routes/lectures.py`, `date` tips marked `offer_deadline: true`, `auto_saved: false`).

**Health summaries (`collectors/health_drop.py`, `pipeline/health.py`, `dashboard/routes/health.py`, `static/js/17e_health.js`):** imports Apple Health `export.zip`/`export.xml` from an optional drop folder (`health_drop_dir`) or dashboard upload, finding the main XML by its `HealthData` root regardless of language filename. Streams straight from the zip via a hardened `xml.parsers.expat` parser (accepts Apple's internal `HealthData` DTD; refuses external DTDs, all entity declarations/expansion, zip bombs, >4 GB XML, >10 min) in a background worker with progress and Cancel, never unpacking XML to disk and never deleting the student's export file (warns that it is unencrypted). Reads only steps (hourly max across sources, labelled "about"), resting heart rate, heart rate, sleep analysis (overlapping intervals merged, asleep stages assigned to wake-up date; "in bed"-only stored separately as `sleep_in_bed_min`), and workouts, respecting each record's timezone offset and ignoring unknown/clinical/route/ECG records. Stores daily summaries only in the encrypted vault (`data/finance.db`: `health_daily`, `health_meta`), refusing to store anything if SQLCipher is missing or off with the install hint; same/newer exports replace without doubling, older exports never overwrite newer days. Compares only with the student's own usual (28-day median before, >=10 days required), states `up to <export_date>`, never diagnoses or advises treatment (illness/symptom questions get a fixed EN/zh-HK answer directing to a doctor/campus clinic/emergency number), handles chat answers deterministically in code without LLM calls or saving to `_recent_turns`/`request_log`, and returns `"Open the desktop app to see this."` on Discord with zero health words or figures. Optional lighter-day Home suggestion (`health_lighter_day`, off by default) suggests moving today's study blocks when last night is >=90 min under usual; nothing moves until accepted. My data exposes `"Delete my health data"` (scope `health`) and an export category `health` unticked by default (`default_selected: False`).
