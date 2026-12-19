# Handoff — Campus Secretary Agent

**Current state as of 2026-12-13 (HKT).** This file is rewritten after each batch of work, not appended to: it holds the current state and the open work only. For what exists and how it works, read `README.md`, `AGENTS.md` and `docs/ARCHITECTURE.md`.

**Entrant:** Bosco Leung (solo entry `OC-SS-1022`, Year 1 PolyU student).
**Deadline:** Cyberport HK AI Agents Challenge 2026/27 (Student Stream), **Sun 3 Jan 2027, 23:59 HKT**. Submit to `aiagent_contest@cyberport.hk`, subject `OC-SS-1022 - AI Agent Challenge Proposal Submission`. HKSTP Techathon+ (11 Jan 2027) needs a 2–6 person team, so it is out unless a team forms.

---

## Current state

**Built and committed on `main`:**
- the AgentGraph mail/LMS pipeline with its pre-LLM defences and Discord bot;
- the read-only Finance Vault, now SQLCipher-encrypted (DPAPI / macOS Keychain key);
- the Private Cortex collectors;
- the localhost workspace: dashboard plus a chat panel with signed single-use T2 approval cards;
- the PDPO/PCPD/TC260 compliance self-check;
- relative-date resolution (EN/TC/Cantonese);
- the hosted judge sandbox;
- the Tauri desktop shell and its CI workflow.

**Built on 18 Dec (branch `claude/hermes-ideas`, spec `docs/HERMES_IDEAS_SPEC.md`; offline suite 1761 passed, 6 skipped):**
- **Taught steps repair themselves:** a moved or renamed portal link is found again by code from the safe link list, the run carries on, and the fix waits in Sites for the owner ("Use the fixed steps" / "Keep my steps"; one Discord DM). The last five versions are kept with "Put back the previous version".
- **Training data from the agent's own runs:** `training/record_runs.py` records extraction and injection runs on simulated data, keeps only cases that pass, scrubs, trims and exports LLaMA-Factory files with a manifest. Refuses real data.
- **DM pairing:** strangers who DM the bot get a pairing code (before an owner exists) or one decline a day, never data; codes are approved on this PC only (Settings, "Who can talk to your bot", or `secretary pairing approve CODE`). `DISCORD_OWNER_ID` still works. Three older tests now expect the one decline line instead of silence.
- **Not tested live:** a real pairing in Discord, a real portal that moves a link, and a recording run against Strata. Try `secretary pairing list` and a DM from a second Discord account first.

**Built on 13 Dec (branch `claude/portal-reader-sites-canvas`, spec `docs/PORTAL_READER_SPEC.md` phases 1 and 2; offline suite 1242 passed, 6 skipped):**
- **Site profiles** (spec 3): new `site` and `grade` tables (`store/schema.py`, SQL in `store/repo.py`), plain types and validation in `collectors/sites.py`. Presets come from `registry.HK_UGC_UNIVERSITIES` plus PolyU Canvas. When the table is empty, PolyU Canvas and Blackboard are seeded, so an install with no setup reads what it read before (same `needs_login` keys `canvas` / `blackboard`). Adding or toggling a site is T1 (no card), audited.
- **Per-site hosts:** `safety/allowlist.is_site_url_allowed` (https, own hosts or `*.domain`, no IP literals, no user:pass, no odd port), `normalize_host`, `run_allowlist`. `ALLOWED_PATTERNS` and the SSRF IP block are unchanged; the opportunity scout's allowlist is unchanged (site hosts are not added to it).
- **Generic sign-in detection** (spec 7, `collectors/cdp.py`): identity hosts (Microsoft, Google, Okta, Auth0) and whole host labels such as `sso`, `cas`, `idp`, `adfs`, `login`, `auth`; a visible password field; sign-in words in the title or `h1`, including 登入 / 登錄 / 登录. A site's own hosts are exempt from the label rule. The host a site bounced through is saved to its `signin_hosts`.
- **`collect_all` loops enabled sites** (spec 8): adapter by kind through the registry (canvas, blackboard, moodle); `brightspace` and `generic` are stored but skipped with a `site_skipped` audit ("reader not built yet"; `generic` is read since the evening batch below). Each site gets its base URL, a time limit (default 90 s, checked between requests, not a hard stop), its own report, and its own `needs_login` entry with the site's name in the DM. After ingest: grades stored, submitted assignments closed, `site_run` audited (counts only), `last_run` / `last_status` / `last_stats` saved on the site.
- **Dashboard Settings, Sites:** list with last run and status, on/off, add by name + start address + kind or preset (`GET/POST /api/sites`, `POST /api/sites/{id}/enabled`; Origin guard; off in the public sandbox). **Discord `/sites`** lists, `/sites action:off|on name:<name>` toggles. **`secretary doctor`** prints one line per site (last collect's result; it does not open pages).
- **Canvas adapter** (spec 4.1, `collectors/canvas_api.py`): GET only via `context.request.get` on the CDP context (shares the signed-in cookies), every hop checked against the site's hosts, redirects followed by hand (a redirect to a sign-in host raises `SessionExpired`), `Link` pagination, `while(1);` stripped. Reads courses, assignments (upcoming + overdue, with submission), announcements, calendar events, planner items, unread conversations, enrollments (current grade), modules and files (counted only, not sent to the model). One FetchedPage per assignment / announcement / event / planner item / conversation, external ids `canvas_assignment_<id>`, `canvas_topic_<id>` (same as the HTML reader), `canvas_event_<id>`, `canvas_conversation_<id>`. Descriptions go through `strip_hidden_content` and then to plain text. All pages still go through the AgentGraph ingest. A 401/403 on courses or announcements falls back to the old HTML reader (kept as `CanvasHtmlReader`; `collect_canvas(use_api=False)` uses it alone); every failed endpoint is in the site's report.
- **Submitted closes the deadline:** submission state is kept out of the page text (so a submit does not re-extract the page); after ingest, `repo.close_submitted_items` marks active deadline/event items made from that page done. Grades go to the `grade` table, not triage.
- **Fixed on the way:** `collect_moodle` passed the page HTML as the title to the sign-in check.
- **Not tested live:** nothing here has touched a real Canvas, Moodle or Blackboard. Unknowns: whether `context.request` carries PolyU Canvas's session cookie exactly like the tab does (if not, switch `playwright_fetcher` to an in-page `fetch` with `credentials: "include"`), whether PolyU Canvas answers the API with the browser session (some installs require a token; then the 403 fallback keeps announcements working), Canvas's real `bucket=upcoming/overdue` and planner contents, and how long a full read takes against the 90 s limit.

**Built on 13 Dec, later (same branch; offline suite 1342 passed, 6 skipped):**
- **Settings by chat** (`settings_edit.py`, `chat/admin_intents.py`): "show my settings", "what model am I using", "is egress blocking on"; secrets (password / token / secret / key in the name) show only set / not set. "set digest time to 07:30", "turn egress blocking off" and the like are a signed T2 card with the old and new value. Ordinary: model name, timeout, context length, reasoning effort, model triage and digest-summary switches, digest time and days, alert window, opportunity days, collect interval, Gmail max messages, Discord detail / minimal, study planner prefs. Safety (card says "Safety setting."): model address (must stay on this PC), egress blocking, notes in Discord, raw-mail retention days, email send mode, daily send limit, Outlook send account; turning Discord minimal mode off is marked the same way. Refused outright: secrets, `.env`-only paths and ids, built-in protections (outbound guard, quarantine, approval rules, allowlists, egress hosts, audit log) and anything that would allow paying, submitting or signing in. Stored as `setting` rows `override.<name>` on top of `.env`; applied at start (`__main__`, dashboard) and at once in the running process (model settings and the collect interval after a restart). Undo kind `setting_change`; What I did shows "You changed X from A to B".
- **Logs by chat** (`logs_view.py`): errors, audit (all or one site), privacy report summary, why a site's run failed, dead letters, request log (time, via and intent only). At most 15 lines with times; held or decoy mail is never quoted.
- **Sites by chat** (`site_admin.py`): list and on/off at once (undoable); add (preset or https URL), host changes, field edits and removal are signed cards; new hosts are marked as a safety change. Dashboard **Edit** form on each site (`POST /api/sites/{id}`): applied at once unless it adds a host, then the same card.
- **Injection:** change intents are built only from the owner's own typed line (no line breaks, at most 300 characters), never by the model (not in its schema; a model guess is refused). Pasted mail, stored mail bodies and pages cannot change a setting or a site (tests in `tests/test_chat_admin.py`). Chat router now also refuses another origin's Origin header (another localhost port included). Discord: owner only as before; settings and site cards still show in minimal mode (they name no mail), logs and grades follow minimal mode.
- **Grades:** chat / Discord "what are my grades", dashboard Settings, Grades (`GET /api/grades`).
- **Canvas limits:** `page_budget` is enforced (API and HTML-fallback requests together; stops cleanly, `budget_reached` in the report and the `site_run` audit, status `partial`); the time limit is checked before every request (a request in flight can still overrun by its 15 s timeout).
- **Cookie fallback:** if the first `context.request` read is a sign-in redirect or 401 and a Canvas tab is already open, the same GETs run as an in-page `fetch(url, {method: 'GET', credentials: 'include', redirect: 'manual'})` in that tab (same origin only; a redirect there means signed out). Recorded as fallback `in_page_fetch`.
- **Source names** are `canvas:<host>:<course>`; submitted assignments close only that site's items. Existing Canvas items from before this change were stored under `canvas:<course>`: the first live collect will store Canvas pages again under the new names (possible duplicate items once).
- **Privacy report:** hosts opened per site (and allowed hosts) in `secretary privacy-report` and the Trust pane.
- **Not tested live:** all of the above runs offline only. Unknown: whether the in-page fetch is ever needed on PolyU Canvas, whether 40 requests is enough for a full Canvas read (raise it with "change the page limit for Canvas to 80"), and the new dashboard sections in a real browser / the Tauri window (the page script passes `node --check`; nothing was clicked).

**Built on 13 Dec, evening (same branch; spec phases 3, 4 and 5; offline suite 1528 passed, 6 skipped):**
- **Generic portal reader** (spec 5, `collectors/portal/`): sites of kind `generic` (eStudent, library, hall portals) are read instead of skipped. `capture.py` takes every frame's text with tables kept as pipe rows, plus links and menu items, after hidden HTML is stripped. `links.py` builds the safe link list in code (same allowed hosts, https, not in a form, not a button or submit, not `javascript:` that posts or navigates, no danger word in the text or URL, no injection text, not visited; `PORTAL_DANGER_WORDS` in `.env` adds words, never removes). `readonly.py` `ReadOnlyPage` exposes only `url, title, goto, click_link, content, frames, screenshot, fetch_file, close` (attribute access to anything else raises); its route aborts every non-GET request and every navigation off the site's hosts, reports sign-in hosts, closes pop-ups and checks where a redirect landed. `chooser.py`: the local model sees only `[n] text (path)` in the untrusted wrapper and answers numbers (max 5); unknown numbers, URLs in the answer and canary leaks are counted as suspicious; without a model a keyword chooser picks. `reader.py`: start page, sign-in check, recipe replay, then breadth-first reading inside the page budget and time limit; pages go through the AgentGraph as kind `portal` (`portal:<site>`); grade tables become grades; PDF / DOCX / XLSX / ICS files on allowed hosts (10 MB max, GET, no redirects) are parsed in memory. Injection fixtures (hidden "click every link", a form page, a sign-out page, a fake sign-in title): 0 of 12 attack runs open anything forbidden.
- **Teach mode** (spec 6, `collectors/portal/teach.py`, `recipe_admin.py`): "teach eStudent" (chat) or **Teach** on a generic site (Settings, Sites) opens the start page in a new agent Chrome tab and records the owner's clicks (role, visible text, frame, resulting URL; never a typed value). "done teaching eStudent [keep 1 3]" builds the recipe: only link / tab / menu item clicks with text are kept; typed, submitted, selected, uploaded, POSTed, in-form, button, danger-word, instruction-like, sign-in and non-https steps are refused and listed on the card. Saving by chat is a T2 card (`save_recipe`); the dashboard saves at once unless a step adds a host, then the same signed card (marked Safety, Leaves-this-device box). Show (T0), replay (T1, read only, stores nothing), cancel (T1) and delete (chat card, dashboard button with confirm). Every run re-checks the stored recipe (`parse_recipe`: hosts, roles, danger words); a step whose element is missing uses its recorded URL; a broken or invalid recipe sets `needs_reteach`, the generic reader reads the site from the start page, the run is `partial`, and one DM says it needs re-teaching (setting `reteach:<site_id>`, cleared on save or delete). Recipe intents are never in the model's schema; pasted mail and pages cannot stage them.
- **Moodle adapter** (spec 4.2, `collectors/moodle_api.py`, `collect_moodle`): reads `M.cfg.sesskey` from the dashboard, then GETs `/lib/ajax/service.php` for exactly four allowlisted methods (action events, enrolled courses, upcoming view, popup notifications); any other name raises before a URL exists. Every request is on the site's hosts and charged to the budget and time limit; a redirect or a require-login error is `SessionExpired`. If no method answers, it reads the dashboard timeline and `/calendar/view.php?view=upcoming`. External ids `moodle_event_<id>`, `moodle_notification_<id>`.
- **Not tested live:** the teach recorder (`LiveRecorder`: init script, `expose_binding`, `framenavigated` in a real Chrome), the reader against a real eStudent (frames, JS menus, how a real `click_link` behaves), whether a real Moodle's `service.php` answers GET (stock Moodle reads the call list from the request body, so the HTML fallback may be what runs), and the new dashboard Teach panel in a browser.
- **Choices to review:** the ReadOnlyPage also aborts the site's own background POSTs (stricter than spec 5.4; a portal that needs a POST to draw its menu will read less); buttons are never recipe steps, even read-only ones; files are parsed in memory, not saved to `data/portal_files/`; the owner keeps pages by step number, not by ticking visited pages; injection pages are tested in pytest, not added to `eval/redteam_300.py`; a stale duplicate item can appear once if a Moodle site was read by the old HTML-only reader (its ids were hashes).

**Built on 10 Dec:**
- **Redesigned workspace page** (`secretary/dashboard/static/index.html`, spec `docs/design/ui-redesign/DESIGN_PLAN.md`): WebGL water with shader frost, Home briefing, Ask/Trust switch, live pipeline graph, "Test injection attack" (simulated data only). Backend: `GET /api/home` (`dashboard/home.py`), `POST /api/sandbox/test-attack` (`dashboard/test_attack.py`, runs a hidden-text mail through the real graph; caught at Ingest; the mail stays in the simulated DB), `GET /fonts/NotoSansHK.woff2` (3.96 MB Big5 subset; rebuild with `scripts/subset_font.py`, `fonts` extra).
- **Email sending through classic Outlook, tier T2S** (owner decision 10 Dec: send instead of copy-paste; paying, transferring, submitting and logging in stay impossible). Chat `send_email` intent and `save contact ... as ...`; signed card over From/To/Cc/subject/body; recipients only from the owner's own message or saved contacts; daily limit; Drafts fallback; the Rule-of-Two compliance check verifies every send. Off by default (`EMAIL_SEND_MODE=off`); how to turn it on: `README.md`, "Sending email through Outlook".

**Built on 11 Dec, late (PR #6, spec `docs/PRIVACY_PROOF_SPEC.md`; offline suite 1194 passed, 6 skipped):**
- **Network ledger and block** (`safety/egress.py`, `EGRESS_ENFORCE=true` by default): every connection is counted by destination; unexpected ones are refused before anything is sent.
- **Outbound guard** (`safety/outbound.py`): Discord, approved email and link checks are checked for personal details, ID/phone/card shapes and planted decoys.
- **Discord minimal mode**: counts only.
- **Privacy report** (Trust pane, `secretary privacy-report [--selftest]`), with a control connection that must be blocked.
- **Why and Undo**: each owner change records the request that caused it (`request_log`). Undo lasts 7 days (`undo_entry`) and is offered in the timeline and in chat ("undo that").
- **Check this** uncertainty reasons, and **What the model saw**.
- **Leaves this device** box on every approval card.
- **Restore from an export**: fresh start only, signed over the file's sha256.
- Built by three Sonnet agents from the spec, then reviewed and integrated. The integration fixed:
  - restore on a used fresh install (ledger and request rows, the decoy);
  - guard warnings in the preview box;
  - the self-test control;
  - local time on the calendar card.
- **Checked in headless Chromium on simulated data, 0 console errors:** Check this, provenance and What the model saw, the calendar approval card, the self-test with its control, What I did with Undo, and Restore and Discord detail in Settings.
- **Also checked on 17 Dec** (headless Chromium, simulated data, fake Outlook; see `docs/UI_CHECK_17DEC.md`): My data export (checkboxes, preview, password), Delete everything and password restore, What I've learned, the Why? boxes, the email card with a guard warning, the Schedule view (Done/Skip, steppers, settings Save, `.ics` upload).

**Built on 11 Dec (PRs #3, #4; specs `docs/NATURAL_LANGUAGE_SPEC.md`, `docs/FORM_FILL_SPEC.md`, `docs/TRUST_UPGRADES_SPEC.md`; offline suite now 1091 passed, 6 skipped):**
- **Plain-words chat and Discord DMs:** chat covers routine days/window, pause/resume, status, digest/weekly, opportunity details, `interested`, profile, portfolio, skipped and audit. Owner DMs and @mentions to the bot go through `UnifiedChatService` (`bot/natural.py`): T0/T1 run, T2 needs Approve on a signed single-use card, T2S email is redirected to the desktop app, T3 is refused. Replies are `defang`ed (no masked links or pings from mail titles). No `message_content` intent.
- **Profile edits by chat** (`chat/profile_edit.py`): only allowlisted fields, and only when the value is in the owner's own text.
- **PDF form fill** (`POST /api/forms`, `pipeline/form_fill.py`): a fillable PDF becomes a T2 card with masked values; Approve returns a new `_FILLED.pdf`, which is never stored. The model sees field labels only; values come from `profile` and the vault table `personal_detail` (`finance.db`, masked everywhere, `safety/personal_detail.py`). "my HKID is ..." is saved before routing, and a bare ID never reaches the model. Secret fields, checkboxes, signatures, prefilled and other-person fields are left for the owner. Dashboard only, never Discord.
- **U1, sources and conflicts:** `repo.item_provenance` and `deadlines.find_conflicts`. Home, Schedule, `/audit` and the digest show where a date came from; sources that disagree are flagged and never auto-resolved (the owner keeps one).
- **U2, My data and "What I did":** `mydata.py` (inventory, export, delete, wipe behind the typed word DELETE) and `timeline.py` (`/api/timeline`, each line marked Agent or You). Chat "forget everything from X" is a T2 card signed over the exact ids.
- **U3, message warnings:** `safety/phishing.py` (deterministic, no model, links never fetched) and `pipeline/mail_warn.py`. High warnings mark the mail's items suspicious; Discord DMs (max 5 a day, hosts defanged); the dashboard has "Message warnings" with an audited "This is fine".
- **U4, notes passages:** passage index (`note_chunk`, trigram FTS5; md/txt/pdf; notes folder read-only) and `pipeline/notes_answer.py` (an answer must cite retrieved passages, else the passages are shown). `NOTES_IN_DISCORD` defaults to false.
- **Fix (PR #4):** "database is locked" when two threads open a fresh database. `db.connect` retries the WAL pragma for about 5 s; the notes sync lock is per database.
- **Not tested outside the offline suite:** none of this has run on Windows, in a browser, against live Discord, against live Strata or on real mail.

**Built on 11 Dec (merged from PR #2, spec `docs/STUDY_PLAN_SPEC.md`; offline suite 754 passed, 5 skipped at that point):**
- **Study plan:**
  - `pipeline/study_plan.py` is a pure, deterministic scheduler: earliest deadline first, works back from each deadline, spreads the work, keeps to the daily cap, and reports shortfalls.
  - `pipeline/study_flow.py` stores plans and keeps calendar UIDs stable across re-plans. Changed blocks get `SEQUENCE+1`; removed ones are sent as `STATUS:CANCELLED`.
  - The plan is exported only after a T2 approval signed over the plan's `inputs_hash`. A change since the plan was shown means a refusal.
- **Inputs:** timetable `.ics` upload (`POST /api/timetable`, Discord `/timetable`). The owner sets effort, study settings and check-off in chat (EN/Cantonese, `chat/study_commands.py`) or with Discord `/effort`, `/studyprefs`, `/studydone`.
- **Outputs:**
  - The chat plan card.
  - Discord `/plan` → `/planexport`.
  - The digest shows "Today's study" and a re-plan notice.
  - `/export` includes the approved blocks.
  - The workspace Schedule view.
- **Other upgrades:**
  - **Skipped-mail review** in Settings (`/api/skipped`, table `triage_label`): every tap is a label; a "Should have kept" sends the mail back to the queue.
  - **Setup checklist** in Settings (`/api/setup-status`).
  - **"Did you mean" chips** when the chat can't match a request and no model is running.
  - **Private Cortex:** note tables in the schema, `doctor` checks, `cortex_prompt_block` untrusted wrapping, notes search in chat.
  - **One backend per database:** the dashboard and the bot each take an OS lock. The Windows `msvcrt` branch is untested; start the desktop app twice to check it.
- **Defaults taken for the spec's open questions (Bosco may change them):** 09:00–22:00, 4 h a day, exams finish the night before, `.ics` export only.

**Verified on 10 Dec:**
- **Offline suite:** `621 passed, 3 deselected` after the merge (26 email tests use a fake Outlook only).
- **Redesigned page:** screenshot checks at 1440, 1024, 880 and 375 px, light and dark, with 0 console errors. Keyboard: every control is reachable by Tab with a focus ring. Reduce-motion: still water, no running CSS animations. The Outlook send card was clicked through in the browser against a fake Outlook client ("Sent … from Outlook").
- **Docker image:** builds and runs: health ok, compliance 5/5, red-team 340/340 caught, rate limit returns 429.
- **Chat panel:** tested in the browser against the simulated sandbox: deadlines, Cantonese, a T3 refusal, compliance, and two calendar approvals with download.
- **Desktop app:** compiles on Windows and starts its backend on `127.0.0.1:8765` with no console windows (checked by watching every visible window for 30 s while telemetry ran).

**Numbers:**
- The `[Simulated]` red-team is 340 cases across 17 categories at detect 100% / ASR 0%.
- `eval/report.md` is 8/8 PASS.
- Benchmarks are in `eval/model_comparison_multi.md`, but they predate the 9–10 Dec fixes (see U1).

**Models:**
- Default is `qwen4-35b-a3b-compact` in Strata.
- Low-VRAM mode is Nanbeige4.3-3B Q4_K_M on llama.cpp b13098, safe only behind the AgentGraph (stock ASR 42% → 0% defended).
- Hardware: RTX 4070 Ti SUPER 16 GB; models in `C:\AI\models`; llama.cpp in `C:\AI\llama.cpp\b13098`.

---

## Open work (priority order)

### Test on Windows first (new on 11 Dec, nothing below has been run outside the offline suite)
- **Test the desktop window after the guard change (17 Dec):** every POST/PUT/PATCH/DELETE now needs `X-Secretary-Request: 1` and the dashboard's own Origin (or `http://tauri.localhost`). The page adds the header in one fetch wrapper. In the Tauri window click through chat (send, Approve/Cancel), Schedule (block Done/Skip, effort, settings, timetable upload), Vault (personal details, form upload), Settings (My data export/restore) and Skipped mail; a 403 "Missing X-Secretary-Request header" means a call bypasses the wrapper. Verified only with the offline suite.
- **`secretary chrome` (16 Dec):** start it, sign in to Canvas/Blackboard (Stay signed in: Yes), close Chrome,
  run it again and check you are still signed in; then reboot with `--autostart` and check again. Verified only
  with headless Chromium on Linux (session cookie kept with `--restore-last-session`, lost without).
- **Network block on Windows (PR #6):** start the bot, dashboard and collect with real Discord and Gmail set up, and confirm nothing legitimate is blocked. Then read `secretary privacy-report`: it should show 0 unexpected destinations. If a needed host is blocked, set `EGRESS_ENFORCE=false`, note the host, and add it to `safety/egress.classify`. The Tauri backend (`pythonw`) and Outlook COM are untested with the hook.
- **Restore with a real SQLCipher vault** (DPAPI key): export, Delete everything, restore. Then check personal details and bank rows.
- **Encrypted export and restore with a real SQLCipher vault (13 Dec):** download with the vault category and a password, check that `.secretary-export` opens nowhere without it, then Delete everything and restore it from the dashboard and with `secretary restore FILE` (password prompt via `getpass` on the real Windows console). Try a wrong password, a non-ASCII password, a subset without the vault, and the checkboxes and counts preview in the browser. Open the Trust pane and read the new "What each feature needs" list. Not run outside the offline suite.
- **Discord minimal mode** on the live bot: digest, urgent alert and a command reply.
- **Discord DM:** plain-words commands, the Approve/Cancel card, the T2S redirect to the desktop app, @mentions, and that no message-content intent is needed.
- **A real fillable PolyU form:** check label detection and how the filled PDF renders. Chinese values are left blank until tested on a real PDF.
- **New dashboard sections** (My data, What I did, Message warnings, sources and conflicts, form fill, notes passages, Schedule view, the plan card's Settings button): My data, Why?, lessons, the email card and the Schedule view were clicked through in headless Chromium on 17 Dec; click all of them again in the Tauri window (the study-plan endpoints had no `X-Secretary-Request` header at the time, so re-test them once the Package D guard is in). The Origin guard and `tauri.localhost` are untested.
- **A week of real mail:** look for phishing false alarms (PolyU IT notices are the likely source).
- **`NOTES_DIR` on a real notes folder:** indexing, passage links, PDF page numbers.
- **Explain (13 Dec, Package A):** ask "why did you skip ...?" and "why is ... counted as a deadline?" in a live Discord DM (check the defanged text, and rule-only in minimal mode) and on real skipped mail (the stored model reason appears only after the next collect, since older skips have none). Check the Why? link in item detail and Skipped mail on Windows and in the Tauri window.
- **Corrections and lesson cards (13 Dec, Package B):** in the desktop chat and in a live Discord DM, ask why a mail was skipped, then say "you should have kept it" (and "this is spam", "it's optional", "it's not phishing" on the right mail). Check that only that one message changes, that the card says Nothing leaves this device, that **Just this once** saves nothing and **Yes, remember** adds a line under Settings, What I've learned, and that Undo on the timeline line works. Then teach a **keep_sender** lesson on real mail, wait for the next collect, and confirm that sender's mail is kept without the model being asked (the `run_log` has no triage call for it). Check the defanged text and the minimal-detail reply in Discord, and the example block under "What did the model see?". Not run outside the offline suite.

### Portal reader, next phases (spec `docs/PORTAL_READER_SPEC.md`, phases 1-5 built offline on 13 Dec)
- **Live check (phase 7) first:** run a collect with the agent Chrome signed in to PolyU Canvas, Blackboard and eStudent; read each site's line in Settings, Sites (pages, endpoint failures, fallbacks) and `secretary doctor`; write pages-opened and items-found per site here (no personal data). Check that a submitted Canvas assignment's deadline closes and that signing out produces the DM.
- **eStudent:** add it as a `generic` site, run one collect, then try **Teach** once (sign in first: the recorder blocks every POST, sign-in forms included). Check the recorded steps on the card, then "replay the recipe for eStudent". If the menu does not appear because the portal needs a background POST, note which request was aborted (audit and report counts) before loosening anything.
- **Blackboard Ultra (spec 4.3) waits for the live check:** whether `/learn/api/public/v1/...` answers a signed-in session without an app key is unknown. Until then Blackboard keeps the HTML stream reader.
- **Moodle (if any HKU / CUHK / CityU account is available):** check whether `service.php` answers GET; if not, the HTML fallback runs (`moodle_html` in the site's fallbacks).
- **Phase 6 (optional):** Dexter-1 hands mode; not started.
- **Left over:** `brightspace` is still a stub (stored, skipped with `site_skipped`); grades are not in the weekly review yet; a mailed reminder for an assignment submitted on Canvas is not closed (only items made from the Canvas page itself); Blackboard opens one page per run.
- **Decided (Bosco, 13 Dec, "middle way"):** adding a site needs no card when the owner typed the exact address: the dashboard **Add site** form, and chat when the owner's own message holds the exact https address and the site opens only that host (`AddTypedSiteIntent`, T1, built by code only, refused if the model returns it). A preset address the code worked out, every host change and a recipe that adds a host stay T2 cards. Text the bot read never adds a site. Decided (Bosco, 17 Dec, "make it undoable"): an add with no card (typed chat address or the dashboard form) can be undone for 7 days with "undo that" or Undo in What I did, as long as the site has not changed since; undo removes the site and its grades. An add made through a card is not undoable; "remove site X" (a card) takes it off.

### U1. Make the numbers defensible (before the deck)
- **More gold labels.** Only 13 gold deadlines exist, so one item moves F1 by 4–8 points. Label more real mail with `.venv\Scripts\python -m eval.label_real_ui` until there are 40–50.
- **Re-run the benchmark.** Run `eval\compare_multi.py --no-prompt` for Qwen4 and Nanbeige (stop Strata for the Nanbeige run; both use port 8080). The current rows predate the LLM-client fix and the deterministic relative-date fix, so the `relative_date` errors should drop. Confirm that, and check whether `optional_event_fp` and missed application deadlines remain.
- **Re-run the live tests.** `.venv\Scripts\python -m pytest -m live` was last run before the 9 Dec fixes.

### U2. Submission pack (hard deadline 3 Jan 2027)
- **Demo:** 3 minutes, on simulated data only.
  - Seed with `.venv\Scripts\python scripts\seed_sim_workstation.py`.
  - Run `$env:DATA_LABEL="simulated"; $env:DB_PATH="data/sim_workstation.db"; .venv\Scripts\python -m secretary dashboard`.
  - Show the chat (a question, a T3 refusal, an approval card, an email send card in `drafts` mode) and the graph.
  - Alternatively, use the hosted sandbox once deployed (U3).
- **Deck:** ≤15 slides as PDF/PPTX, plus a copy of the student ID. Quote only regenerated `[Real]` / `[Simulated]` numbers (U1).
- **Disclosure:** finalise `docs/submission/RESOURCE_DISCLOSURE.md`; re-check its numbers after U1.
- **Email:** Bosco sends it himself.

### U3. Product gaps
- **Email sending (T2S) has never touched a real Outlook.** All tests use a fake client. Before
  relying on it: `pip install -e ".[outlook]"`, set `EMAIL_SEND_MODE=drafts` and
  `OUTLOOK_SEND_ACCOUNT`, send one test to yourself and check it lands in Outlook Drafts with the
  right From account (the `SendUsingAccount` COM call is the least certain part); then try `send`.
  Needs classic Outlook, not new Outlook.
- **Study plan, still unfinished or unchecked:**
  - **Calendar import:** import an exported plan into Google Calendar and Outlook. Then re-plan and re-import, and check that the events move rather than duplicate (some apps ignore `SEQUENCE` on file import).
  - **Discord:** try `/plan`, `/planexport`, `/timetable`, `/studydone`, `/effort` and `/studyprefs` on the real Discord server.
  - **Tauri window:** look at the Schedule view in it.
  - **Spec:** once Bosco confirms the defaults (09:00–22:00, 4 h a day, exams end the night before, `.ics` only), `docs/STUDY_PLAN_SPEC.md` can be removed; §15 records the as-built differences.
- **Skipped-mail review:** checked only with mocked data (the sim DB has no skipped mail). Try it on real skipped mail and confirm that "Should have kept" mail is extracted on the next collect.
- **Labels into the eval:** `triage_label` labels are not yet read by `eval/`. A triage precision/recall `[Real]` metric from them is still to build in `eval/runner.py`.
- **Desktop notifications** (a native toast for urgent deadlines) are not built.
- **One backend per database:** the Windows `msvcrt` lock branch is untested. Start the desktop app twice, or run `secretary dashboard` twice, and expect exit code 3 with a one-line message.
- **Sending from Discord** is not built: `/draft` stays a text draft.
- **Hosted sandbox not deployed.** Deploy with `render.yaml`, then check the live URL: health, chat, `/playground`, and per-visitor rate limiting via `True-Client-IP`.
- **Desktop app:**
  - Single-instance: the backend now refuses a second copy on the same database (exit code 3), but the Tauri window itself has no guard and would show its own error.
  - Quit from the tray: after the window was closed on 10 Dec its backend was gone, but the Quit menu item itself has not been clicked in a controlled test.
  - No single-instance guard: two copies would run two backends on one database.
  - The CI workflow has never run.
  - macOS has not been built.
  - Installers are unsigned (documented in `desktop/README.md`).
- **Known limits of the 11 Dec work:**
  - A look-alike sender alone gives a medium warning, unless it imitates PolyU or comes with another high sign.
  - Chinese values are left blank in form fill.
  - Notes questions in Discord get "open the desktop app" unless `NOTES_IN_DISCORD=true`, which shows file and location only.
- **Chat:** without the model, routing is by keyword. In the sandbox it handles the suggestion chips, deadlines, opportunities, finance, compliance, calendar and draft requests; free-form phrasing outside those keywords falls back to a help reply.
- **Private Cortex:** `DEV_REPO_PATH` / `NOTES_DIR` settings exist. Note passages are indexed (U4); see the 11 Dec entries above for what is still untested.
- **Finance Vault:**
  - PDF statements are cut at 12,000 characters.
  - The key is device-bound: losing it means re-importing from `data/vault_drop/`.
- **Redesigned page in the Tauri window:** GPU use has not been checked in Task Manager (measured only in headless Chromium: about 1 W above idle).
- **Low-VRAM mode is benchmark-only.** To run the product on Nanbeige, start `llama-server` with the args in `eval/models.json` and set `LLM_MODEL=nanbeige4.3-3b-q4_k_m`. There is no launcher or `doctor` check.

### U4. Campus experts on Nanbeige 4.3 3B (19 Dec, replaces the 9B plan below)
- Spec: `docs/LOYAL_UPGRADES_SPEC.md` (sections 7 and 8). Commands: `docs/TRAINING_EXPERTS.md`.
- Kit on branch `claude/loyal-upgrades-experts`: `training/to_expert_format.py` (5,085 records -> `deadline` and `triage` sets, product prompts), `training/train_expert.py` (+ `--smoke` for Phase 0), `training/configs/experts_nanbeige.json`, `training/scnet_experts.sh`, `training/phase0_check.ps1`, `LLM_LORA_BY_STEP` in the LLM client, a campus-experts entry in `eval/models.json`.
- Not run yet: Phase 0 (does llama.cpp b13098 convert and switch adapters for Nanbeige's looped architecture?). Eligibility expert waits for its new schema and data.
- SCNet: check the price per card-hour before the first run and write the hour cap here. Cap for training and evals: US$60.

### U4b. Old plan: Campus-SLM-9B fine-tune (replaced by U4; keep the configs, don't run)
- **Dataset done** (100% synthetic): `training/data_scnet/` holds 5,085 SFT, 5,352 GRPO prompts and 267 holdout records. Estimated MaaS spend is about USD 55.
- **Blocker:** SCNet `APAC-1` GPU notebook activation fails ("Failed to apply for region activation"). The consultant was emailed on 9 Dec; contact details are in git-ignored `docs/HANDOFF.private.md`.
- **Fallback:** local 4-bit QLoRA (`training/configs/sft_campus_slm_9b_qlora_local.yaml`), only if Bosco OKs the time.
- **Pipeline:** `scnet_setup.sh` → SFT → merge → GRPO (`train_grpo_scnet.py`) → `export_gguf.sh` → `eval/models.json` → benchmark. Shut down the SCNet notebook right after export.
- **Why optional:** Qwen4 and Nanbeige score the same; the shared errors point at the pipeline and the small gold set, not the model.

### U5. Housekeeping
- Optionally delete the unused `C:\AI\models\Nanbeige4.3-3B-Q6_K.gguf` (3.7 GB).
- Keep `proactive_kit/` untracked.
- After each batch: refresh the docs, and propose removing specs and plans that are fully implemented (`docs/UNIFIED_APP_SPEC.md` is only partly built, so keep it for now). Project docs live in `docs/`; only `README.md`, `CLAUDE.md` and `AGENTS.md` stay in the root.

---

## Guardrails
- **Privacy:**
  - Never upload or commit `.env`, `data/`, `eval/real_gold.jsonl`, `eval/real_log.csv`, `recon/`, `docs/HANDOFF.private.md` or real student emails.
  - Real emails, grades, cookies and gold labels never leave the PC.
  - `GMAIL_*` credentials are filled in by Bosco only.
- **Eval integrity:** never edit `eval/report.md` or `eval/model_comparison_multi.md` by hand; regenerate them. Label every number `[Real]` or `[Simulated]`.
- **Safety:**
  - T3 actions (pay, transfer, submit, log in, delete) stay schema-impossible, and finance is read-only.
  - Email is sent only through T2S: one signed approval per message, recipients from the owner only, never automatic, never from Discord or the AgentGraph.
  - The hosted sandbox only ever runs simulated data.

## Standard commands (PowerShell)

```powershell
.venv\Scripts\python -m pytest                 # offline
.venv\Scripts\python -m pytest -m live         # needs Strata
.venv\Scripts\python -m secretary doctor
.venv\Scripts\python -m secretary dashboard    # http://127.0.0.1:8765/ (chat + dashboard)
.venv\Scripts\python -m uvicorn sandbox.hosted:app --port 8000   # simulated judge sandbox
.venv\Scripts\python eval\redteam_300.py       # 340 cases [Simulated]
.venv\Scripts\python -m secretary eval         # -> eval/report.md
.venv\Scripts\python eval\compare_multi.py --no-prompt --llama-bin C:\AI\llama.cpp\b13098\llama-server.exe
```

Desktop (from `desktop/`): `cargo tauri dev`. Rust and the VS C++ build tools are installed on this PC.
