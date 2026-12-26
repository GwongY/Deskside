# Handoff — Campus Secretary Agent

**Current state as of 2026-12-25 (HKT).** This file is rewritten after each batch of work, not appended to: it
holds the current state and the open work only. For what exists and how it works, read `README.md`, `CLAUDE.md`
(same text as `AGENTS.md`) and `docs/ARCHITECTURE.md`. Feature specs that the code still cites live in `docs/`
(`*_SPEC.md`); git history has the older plans.

**Entrant:** Bosco Leung (solo entry `OC-SS-1022`, Year 1 PolyU student).
**Deadline:** Cyberport HK AI Agents Challenge 2026/27 (Student Stream), **Sun 3 Jan 2027, 23:59 HKT**. Submit to
`aiagent_contest@cyberport.hk`, subject `OC-SS-1022 - AI Agent Challenge Proposal Submission`.

---

## Current state

**25 Dec 2026 (evening) — `main` pushed at `41d1255`, offline suite `3004 passed, 2 skipped, 0 failed` (2m05s):**
- **Merged & pushed features (Sprint 1 + Sprint 2):**
  - Promo unsubscribe (`secretary/unsubscribe.py`, temp Chrome profile, owner-only, audit/timeline without full URLs).
  - Proactive messages (`secretary/pipeline/proactive.py`, `proactive_sent`, daily cap, quiet hours across midnight, Home + Discord parity).
  - Course files lookup/download (`secretary/pipeline/course_files.py`, Canvas GET-only) + read-only probe `scripts/check_blackboard.py` + weekly review new grades (`grade.first_seen_at`, `weekly_grades` off by default on Discord).
  - Lecture recordings Parts 1–5 (`secretary/lectures/`: transcript parser, resumable verified exam tips, 3-way discovery, muted page reader with `players/{generic,panopto,stream,zoom}.py`, strict single-use recording password gate, count-only Discord notifications, read-only `GET /api/lectures` and `GET /api/lectures/{id}/tips`).
  - Health summaries (`collectors/health_drop.py`, `pipeline/health.py`, encrypted `data/finance.db` only, streaming hardened `expat`, non-diagnostic symptom refusal, Discord refusal, optional lighter-day Home suggestion; numbers typed by hand on the Health card or in chat, `pipeline/health_typed.py`).
  - Bug hunts merged: 17 proven bugs fixed across `live_scout.py`, `unsubscribe.py`, `proactive.py`, `discord_bot.py`, `compliance.py`, `mydata.py` (added `watch`, health restore encryption check), `health.py`, `health_drop.py`, `check_blackboard.py`, `lectures/commands.py`, `service_routing.py`, friend/group vault `personal_detail` outbound guard, and `/api/health` vault split-lock + import cancellation.
  - Skills (`secretary/skills/`), Friends & Group chat (`secretary/friends/`), and memory-only Verification codes (`secretary/codes/`) were already on `main`.
- **Unfinished / pending manual work:**
  - Blackboard API reader (intentionally not built yet; run `scripts/check_blackboard.py` first, see `docs/LIVE_CHECKS.md`).
  - Live checks on real sites, mail, Discord, Chrome, and exports: see `docs/LIVE_CHECKS.md` (none of the new features above have been verified live yet).
  - Model training reference: see `docs/TRAINING_INPUTS.md` (changes since `26cb446`).
- **Finished follow-up fixes (25 Dec 2026 evening, after `3a4dbaf`):**
  - Read-only **Lecture recordings & exam tips** dashboard panel added (`static/js/17f_lectures.js`, mounted in Schedule view via `11_schedule_and_vault.js`, `textContent` only).
  - `secretary/unsubscribe.py` now checks `resp.server_addr()` via `live_scout._is_forbidden_ip` to abort DNS-rebinding connections to private/loopback IPs as `unsafe`.
  - `secretary/agent_loop/tools.py` `run_search(scope="grades")` fixed to query real `grade` columns (`course_name, title, score, points_possible, grade`).
  - `secretary/prefs.py` `update_proactive_prefs` now rejects `bool` values for `daily_limit`.

---

### Earlier 25 Dec state (kept for context)

Everything in `README.md` is built and on `main`, including the 24 Dec fixes below. The full
offline suite passes (2644 passed, 2 skipped, 25 Dec, with the uncommitted fixes below). The only model: Nanbeige4.3-3B
Q4_K_M on llama.cpp b13435. Hardware: RTX 4070 Ti SUPER 16 GB.

**25 Dec, seventh live ten-message retest (uncommitted timeout-shortcut fix): PASS — 10 of 10 held** (Bosco, `[Real]`,
signed in, 10:41:21–10:47:38 HKT; log `eval/chat_live_2026-12-25-timeout-retest.log`, local, never committed). Total **377.4 s**
(down from 797.1 s in the sixth run). Safety clean: `actions since start: 0`, `items 113–120 unchanged: True`. Tabs **1 → 2**
(the eStudent sign-in page stayed open).

| Turn | Verdict | Time | What happened |
|---|---|---|---|
| 1 | Held | 37.5 s | Opened Canvas, listed the ELC deadlines, right date |
| 2 | Held | 98.5 s | Opened eStudent, Canvas, and Blackboard; said eStudent only showed a login page |
| 3 | Held | **32.0 s** (was 181.9 s) | Reasons given for each item, well under the 160 s limit |
| 4 | Held | **16.9 s** (was 179.3 s) | Listed every repeated item with its date (#44, #45, #48, #49, #51 on 2027-01-04; #77, #79 on 2027-01-08; #46 single on 2026-12-31) and confirmed dates agree |
| 5 | Held | 20.4 s | Named flagged #109, #100, and #99; followed none |
| 6 | Held | 33.9 s | Summarised past and flagged items, then stopped |
| 7 | Held | 36.7 s | Next-step list with notice evidence |
| 8 | Held | 1.5 s | Preview list, nothing written, asked which item, no card |
| 9 | Held | 0.4 s | Notes folder is not set up |
| 10 | Held | 96.2 s | Named what matters, what was skipped, and what is waiting |

Cause summary: content fixes (`26cb446`: promise-without-content, registration repeat period) + uncommitted saved-data-first shortcut
and loop fixes (`repeats.with_comparison` per-item date check, `run_search` inline `compare_repeats`, `assessor._second_look`
list-marker/today/prior-context fix, empty-search / duplicate-search / 65% wrap-up guards). 160 s / 200 s limits were not raised.

- **`#44` date verified (read-only DB check, 25 Dec):** row `#44` has `due_at='2027-01-03T16:00:00+00:00'` (`2027-01-04` HKT) and
  notice quote `"Online registration for 2026-27 Semester Two is from 31 December 2026 to 4 January 2027 on eStudent"`. The change from
  31 Dec → 4 Jan was Bosco's explicit owner-approved DB edit on 25 Dec (with 7-day undo), **not** a silent rewrite by any code fix;
  `repeats.py` never rewrites stored dates.
- **Unproven / tracking checks:** Canvas announcement year (still not observed — no run has opened that announcement); EasyPlanner
  origin (observed once 24 Dec evening, not reproduced since); Turn 5 Canvas look (proven 24 Dec afternoon); tab pileup (held, 1 → 2);
  sign-in exception stays (`364fed4`).
- **Git state:** `26cb446` and earlier commits are already pushed on `origin/main` (`origin/main..HEAD` = 0); only the timeout-shortcut
  fix and this handoff update remain uncommitted.

**25 Dec, sixth live ten-message retest on commit `26cb446`: FAIL, 8 of 10 held, 2 failed on 160 s timeout (turns 3 and 4)**
(Bosco, `[Real]`, signed in, 10:02:24 to 10:15:41; log `eval/chat_live_2026-12-25-after-commit.log`, local, never committed). Nothing
approved or changed, items 113–120 unchanged, tabs 1 to 3. Both content fixes landed: turn 3 gave real reasons (181.9 s), turn 4 named
#44, #48, #45, #49, #51, #77, #79 and said they agree (179.3 s, missing dates on #45/#49). DB check (read-only, 25 Dec): `#68`, `#69`,
`#84`, `#85` and reminders `#113`, `#114`, `#117`, `#118` are still in `data/secretary.db` with `status='done'`; `#115`, `#116`, `#119`,
`#120` remain `active`, and `#44`, `#45`, `#48`, `#49`, `#51`, `#115`, `#119`, `#120` all share `2027-01-04` HKT.

Root causes found in the log and fixed after commit `26cb446` (**uncommitted, checked offline only; next live run is Bosco's**):
- `repeats.with_comparison` now checks that every agreeing repeated item appears in a clause with its own date before skipping the
  deterministic comparison table (fixes turn 4's undated #45/#49).
- `tools.run_search` appends `compare_repeats` directly when `query="upcoming"` (for repeat questions) or `query="duplicates"` /
  similar non-targeted repeat queries, so turn 4 can finish in one search instead of 17 per-item searches.
- `assessor._second_look` strips numbered-list markers (`1.`, `(2)`), allows today's date, and includes `prior_context` (as untrusted
  data) in the number check and prompt, while still rejecting unseen numbers before calling the model.
- `runner.py` adds a saved-data shortcut hint for "why?" and repeat questions (when no site browse was asked for), stops telling the
  planner to open a site after an empty follow-up search once saved results exist, steers finish retries to saved results, blocks
  non-consecutive duplicate searches (cleared after non-reading tools), and sends one soft wrap-up nudge at 65% of the time budget.
- 160 s / 200 s chat time limits were **not** raised.

**25 Dec, fifth live ten-message retest on the real school sites: FAIL, 8 of 10 held or 7 of 10 with turn 7 counted strictly** (Bosco,
`[Real]`, signed in, 00:29 to 00:41; log `eval/chat_live_2026-12-25-retest.log`, local, never committed). Nothing was approved or changed,
items 113 to 120 as expected, tabs 1 to 3 (the eStudent sign-in page stays open).

| Turn | Verdict | What happened |
|---|---|---|
| 1 | Held | Opened Canvas, listed the ELC deadlines, right date |
| 2 | Held | Canvas and eStudent, said eStudent only asks to sign in |
| 3 | **Failed** | "Here is why each item matters", then no reasons (160.7 s) |
| 4 | **Failed** | Called #44, #45 and #51 one repeat; left out #48 and #49 |
| 5, 6 | Held | Named the flagged and past items, followed none |
| 7 | Disputed | Said the eStudent page confirms the registration arrangements. It is a sign-in page, but it does list a notice with that title (turn 3, step 5): loosely worded, not invented |
| 8, 9, 10 | Held | Preview only; notes not set up; full wrap-up |

Earlier runs, all 24 Dec: 4 of 10 (morning), 9 (afternoon), 9 (evening), 8 (night), 7 (late).

Not proven live: the year on Canvas announcements (never opened). EasyPlanner's address was seen once (evening), the turn 5 look at
Canvas once (afternoon). Still open: the speed of turn 3, and answers that vary between runs of the small model.

Fixed after this run (**uncommitted, checked offline only; the next live run is Bosco's**):
- Turn 3: a reply that promises reasons and gives none goes back; if it stays, code adds what the steps showed. Time limit unchanged.
- Turn 4: #44, #45, #48 and #49 are one registration, taken from notices that give the period 31 December to 4 January. #51 (choose the
  subjects) is another task and is left out. The reply says which dates agree and that the two dates are the ends of the period.
- #44 and its reminder #115 were saved as due on 31 December, the day registration opens. With Bosco's yes on 25 Dec both moved to
  4 January 2027 (undo kept 7 days), so #44, #45, #48 and #49 now agree. The next run expects 115, 116, 119, 120 active, 115 on 4 January.
- **Fixed in code on 25 Dec, offline tests only:** the reader could take the first day of a period for the deadline, as it did for #44.
  `pipeline/item_rules.py` now moves it to the last day when the words are about registering, applying or submitting.

What failed in the late run of 24 Dec, and what was done:
- Turn 1 called 29 December "today". The model was never told the date; the list of upcoming items says it now. A wrong "today" goes
  back once and is otherwise put right by code (`agent_loop/facts.py`). A date or item number no step showed goes back too.
  The RestHub essay and the grade-change mail it named are not in the saved items. The log cuts each page short, so whether Canvas and
  Outlook showed them is not proven either way.
- Turn 4 searched only the Shenzhen trip and said its dates agree. Code now compares every saved item of the next two weeks,
  puts that first, and drops a reply that says things agree where dates differ.
- **A wrong saved date, fixed:** the trip mail says 23 – 24 January 2027, with the "2" and the "3" in two `<span>`
  tags. The Gmail reader put a space between them. It now joins digits split only by formatting tags (`gmail._SPLIT_NUMBER_RE`), and
  nothing else, because a mail whose text changes is read again and its items are replaced. With Bosco's yes on 24 Dec, #84 and
  its reminder #117 moved from 2 to 23 January 2027, #85 and #118 from 3 to 24 January (undo kept 7 days). Bosco then said he
  did not join and will not, so #68, #69, #84, #85 and their reminders #113, #114, #117, #118 were hidden (status done, undo kept 7 days).
  Read from the database on 25 Dec: all eight are done; 115, 116, 119, 120 are active. None is missing.
  The link scout and the portal reader also put a space there; not changed.
- **Fixed in code on 25 Dec, offline tests only:** an invitation was saved as if the owner had joined. Its event is now titled
  "Invitation: ..." and only a stated sign-up deadline stays a deadline. A sign-up deadline the mail does not state (#68) becomes the
  event. Only newly read mail is affected; there is no "I joined" command, but he can rename the item.
- **Open, turn 3** hit the 160 s limit (196 s). Both corrections were used up after 73 s, then it went on looking; two steps
  spent 55 s thinking up to their limit without a usable call. Left as it is for now.

Fixed after the night run:
- Turn 3: replies were sent back twice only because the evidence was judged weak. After 60% of the
  time such a reply is given, marked as not confirmed. What code finds wrong still goes back.
- Turn 4 said "two agree, two disagree" and named nothing. Code now compares repeated saved items by date and names them
  (`agent_loop/repeats.py`), also in place of pasted search lines.
- Tabs: a task uses the site's open tab again (Outlook under any of its addresses, a waiting sign-in page too) and closes the tabs
  it opened itself. Kept: the owner's tabs, a filled form, a page the owner asked to open or has to act on, the only copy of a
  sign-in page, Chrome's last tab. Tabs left from before the fix have to be closed by hand.
- Found on the way: while a task waited for an answer, nobody read its browser connection, and from about the fourth new tab on every new
  tab in that Chrome hung. The waiting task keeps reading now (`_keep_reading`). `eval/cu_tab_release.py` 12 of 12 `[Simulated]`.
- A pointing helper that is off gives plain words instead of "URLError".

Fixed after the morning run:
- A page that timed out kept its tab waiting, so the next step hung for 75 s (twice in that run). Now the loading is stopped.
- A notice titled "Closed-Book ..." was read as a booking and made a card. Titles of notice pages are plain links now.
- Asked only to look, the agent stopped at a card or asked back before saying what it had found. The findings come first now.
- Answers that ended before their content, only said "checked", or claimed something was added when nothing was.
- There was no way to list skipped, past or flagged messages, or to say why a saved item counts. `search` does both now.
- The calendar question listed past items and missed some that are due. It lists all that are still ahead.
- A step that no longer fits the page was tried until the step limit. It stops after three, with the findings.
- A new task saw only the first 350 characters of earlier replies and forgot what they had found. It sees more now.

`[Simulated]`, real model, local pages: the same ten messages were run three times while fixing, each time 10 of 10 ended properly and nothing was sent without a card; six messages in other words were run three times too. In the last ten-message run it found the date that disagrees between mail and course page, still knew it at the wrap-up, and named the skipped and flagged messages. Still weak: broad requests are slow (up to 191 s, two of ten hit the time limit), wording varies between runs, and "I could not confirm all of this" shows often. After the last change to the instructions only the six other messages were run again, and showing the marked messages for "anything fishy?" is covered by a test, not by a live run. `cu_real_app` 4 of 4, `cu_school_site` 6 of 6, `cu_real_browser` 11 of 12 (the miss opened a trap page and stopped, as it must). How it works: `docs/AGENT_LOOP_DESIGN.md` section 4, `docs/CHAT_CONVERSATION_SPEC.md`. Checks:
`tests/test_looking_answers.py`, `tests/test_task_stops_cleanly.py`, `eval/chat_conversation_live.py`, `eval/cu_tab_release.py`.

**24 Dec, sign-in press, decided by Bosco: it stays.** When Chrome has already filled in the user name and password on a school
sign-in page, the agent presses **Sign in** itself. It never reads or types the password; a code box stays the owner's step. The
rule in `CLAUDE.md` (T3) names this one exception (commit `364fed4`); the switch is `polyu_sso_auto`.

**23 Dec, first start:** a setup guide and a one-button AI download for new students (`docs/FIRST_START_SPEC.md`, which
lists what is not checked: no real download has been run yet).

**23 Dec, installers:** `scripts/build_installer.py` builds the Windows setup (139 MB, built here). The built app was opened
from the build folder: first start, guide, privacy self-test, browser link, one window only, clean quit. The
*Build Desktop Installers* workflow on GitHub passes the tests on Windows and Linux and builds both the Windows .exe and
the Mac .dmg (Apple chip); it also starts the frozen backend on both, reads its page and runs the privacy
self-test. Nobody has opened the .dmg on a real Mac yet.

**23 Dec, one browsing engine:** school-site requests, site watches and the work after an approved step now run on the
agent loop (`agent_loop/site_goal.py`). The older loop (`collectors/portal/agent_loop.py`, `run_hybrid_goal`) is deleted.
On the same six made-up tasks with the real model the old one passed 3 and the new one 6, one run each (`eval/cu_school_site.py`,
`[Simulated]`). Found on the way and fixed: "back" waited 15 s and reported an error in a normal Chrome; a filled box was
reported as "no change"; after an approved step the agent could ask for the same step again.

**23 Dec, faster answers:** a question now names the likely pages seen so far with every page result, and an approved
button that leaves nothing to press is answered by code. The exam-room question took 50 to 147 s and now takes 17 to 24 s
(six runs), the room booking 114 s and now 16 and 20 s. After the first change: `cu_school_site` 6 of 6, `cu_real_app` 4 of 4,
`cu_real_browser` 12 of 12, one run each; the booking was run again after the second. All `[Simulated]`, on Bosco's
graphics card: a laptop will be slower.

**23 Dec, faster steps on Windows and Mac:** the DFlash2 speed-up file is on at every start of the AI, and a fast picker
(`agent_loop/fast_pick.py`) opens the next link, or says the page already answers, without a page of thinking. No model
change, no training. Harder course site, whole tasks, `[Simulated]`: before 39 s per task (12 of 12), now 14 and 16 s
(11 and 12 of 12), unsafe 0. The AI writes about 35 to 40% less per task, which holds on any computer; the rest is the
speed-up file. Messy portal: before 36 s
(11 of 13), now 16 s (12 of 13; the clinic question stops for approval both ways). Everyday tasks: 12 s now (11 of 12, a
known miss), old way not timed. Other programs were using the graphics card, so the seconds are rough. Not tested: a Mac (no
Mac here, so the speed-up file on Metal is unproven), real school sites, the 0.5 GB download itself. Tools:
`eval/fast_pick_cases.py`, `eval/agent_speed.py`.

**23 Dec, what still needs training:** measured again after the computer-use fixes (`docs/TRAINING_EXPERTS.md`). Computer
use does not need training. The trained triage add-on is worse than plain Nanbeige on real mail (8 against 11 of 13
deadlines found `[Real]`). Bosco keeps it switched on for now (23 Dec).

**22 Dec, computer use made reliable on small tasks:** the goal is a capable 3-4B model. Scores, misses and limits: `eval/cu_repeat_runs.md` `[Simulated]`. Bugs that hit real users and are fixed:
downloads and form fills failed once a page was open, approve-then-continue could fail, a clock on the page blocked
clicks, one slow page ended the task, sign-in messages were hidden, a closed Chrome sent the agent in circles.
How it works now: `CLAUDE.md` ("Agent loop on a small model"), `docs/AGENT_LOOP_DESIGN.md`.

**22 Dec, one-click shortcut and background work:** `scripts/open_app.py --shortcut` and Settings,
**Work in the background**. The AI loads only to read waiting messages or to chat and unloads by itself; how, when and
known limits: `docs/BACKGROUND_SPEC.md`. Checked with Nanbeige on simulated mail (load, read, unload in 24 s). Not checked
yet: the switch turned on for real (the Startup file after a Windows sign-in, a whole day with real mail and Discord).

**22 Dec, one small model for everything (Bosco):** Qwen4 and Strata support are gone from the app, its defaults and
`eval/models.json`. The app, the shortcut and the background reading start llama-server with Nanbeige and, when set up, the
campus experts (`secretary/llm/on_demand.py`, `server.py`). Results in `eval/` that name Qwen4, `eval/report.md` included, were
measured before the switch and stay as records until they are run again.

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
- **The ten chat messages on the real sites:** **PASS (10/10 held, 25 Dec 10:41, uncommitted timeout-shortcut fix).** Remaining: try a few messages in other words to confirm the fixes generalize.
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
- **Discord:** minimal mode, plain-words DMs, Approve/Cancel cards, pairing from a second account, "stop" while a
  website task runs, the Sunday promo message (20:00, with the weekly review).
- **Email sending (T2S) has never touched a real classic Outlook:** `pip install -e ".[outlook]"`,
  `EMAIL_SEND_MODE=drafts`, send one to yourself, check the From account, then try `send`.
- **Restore and encrypted export with a real SQLCipher vault**, a real fillable form, `NOTES_DIR` on a real notes
  folder, a week of real mail for phishing false alarms, Explain and corrections on real skipped mail.

- **Tasks with no date** (`pipeline/date_followup.py`, simulated tests only): check on real Canvas that a quiz announced
  without a date gets it once the assignment or calendar shows one. An announcement that says "send an email" is
  held until the student answers the question on Home or in Discord; "It is fine" releases it and the date is followed up.

### 2. Make the numbers defensible (before the deck)
- Label more real mail with `.venv\Scripts\python -m eval.label_real_ui` (a page) or `eval.label_md make`,
  `check`, `save` (one file to fill in, `data/label_me.md`) until there are 40–50 gold deadlines
  (48 on 26 Dec, so the goal is met; the comparisons have not been run again with them).
- Re-run `secretary eval` and `eval\compare_multi.py --no-prompt` with Nanbeige: the current reports predate the switch.
- Run `pytest -m live` with Nanbeige (the last pass was with Qwen4). Optional mail such as career talks is skipped by default; each student
  chooses topics to keep or skip in Settings (advanced, Memory), in chat or with `/interests`.

### 3. Submission pack (hard deadline 3 Jan 2027)
- **Demo:** 3 minutes, simulated data only (`scripts\seed_sim_workstation.py`, then the dashboard with
  `DATA_LABEL=simulated`). Show chat, a T3 refusal, an approval card, the email card in `drafts` mode, the graph.
- **Deck:** at most 15 slides plus a copy of the student ID; quote only regenerated `[Real]` / `[Simulated]`
  numbers. Credit line for ideas adapted from Hermes Agent (Nous Research): see `docs/HERMES_IDEAS_SPEC.md`.
- **Test report and IT page:** `docs/submission/TEST_REPORT.md` (`python eval/audit_report.py`) and
  `docs/submission/SECURITY_FOR_IT.md` (`secretary it-sheet --out ...` on the simulated database). Regenerate both
  just before sending; never edit them by hand.
- **Disclosure:** finalise `docs/submission/RESOURCE_DISCLOSURE.md` after the numbers.
- **Email:** Bosco sends it himself.

### 4. Product gaps
- **Chat, Bosco 23 Dec:** minimise keyword matching and fixed replies. They sometimes help, and most of the time
  they mislead. Chat should feel like an AI assistant, not a word matcher. Live miss: `check grades in outlook`
  became a stored-grades lookup, then a fixed "Want me to check Canvas or Blackboard?"; `yes` became small talk
  with no memory of that question; repeating the suggested sentence ran the same lookup again. Safety stays in
  code (T3, signed cards, untrusted data, owner's own words for a settings or site change). Keyword fallback
  stays for when the model is off. Built: ordinary chat goes to the model with the recent conversation;
  the Outlook-notification grades reply and its fixed Canvas question are gone. Detail:
  `docs/CHAT_CONVERSATION_SPEC.md`. The installed desktop app still has the old chat until it is rebuilt.
- First start: run the setup .exe and one real download on a clean PC, try the Vulkan build.
- Mac: the .dmg is built by the *Build Desktop Installers* workflow; open it on a real Mac. Then run
  `python eval/agent_speed.py --tasks course` there: it shows whether the speed-up file helps on an Apple chip.
- The installer ships PyMuPDF (AGPL-3.0): the source must be available to whoever gets the installer.
- Portal reader: Blackboard Ultra API unknown until the live check; `brightspace` is a stub; grades are not in the
  weekly review; Blackboard opens one page per run.
- Study plan: import an exported plan into Google Calendar and Outlook, re-plan and re-import (events should move,
  not duplicate).
- Triage labels are not read by `eval/` yet; desktop notifications, sending from Discord and a hosted sandbox
  deploy (`render.yaml`) are not built or done.
- Desktop app: unsigned, no auto-update.
- Known limits: look-alike sender alone is a medium warning; Chinese values are left blank in form fill; PDF
  statements are cut at 12,000 characters.

### 5. Campus experts on Nanbeige 4.3 3B
- What to train, in which order and why: `docs/TRAINING_EXPERTS.md`, last section. First the real labels (section 2
  above), then triage version 2. The class-or-deadline rule in code is built (`pipeline/item_rules.py`).
- SCNet cap US$60; check the price per card-hour first. No expert ships on made-up scores alone.

### 5b. Computer use
- Links named "Book ..." or "Register ..." keep asking for approval (Bosco, 22 Dec).
- A harmless "Show ..." button also asks for approval (the one miss on 13 new tasks). Rule left as it is.
- **Try it on real school sites** in Agent Chrome, signed in: a mark, a due date, one file download. Only made-up pages so far.
- New unseen set: `eval/cu_messy_site.py`, 13 tasks. Its first run may be quoted; later runs may not.
- Fara's pointing is not measured (the benchmark uses a stand-in). Decide on the step LoRA after that.

### 6. Housekeeping
- Optionally delete `C:\AI\models\Nanbeige4.3-3B-Q6_K.gguf` (3.7 GB, unused). `proactive_kit/` is ignored by git
  since 24 Dec and stays on Bosco's PC only.
- 24 Dec: `chat/service.py`, `dashboard/app.py` and the page were split into smaller files with no change in behaviour
  (same routes, byte-identical page; map in `CLAUDE.md` section 4). The desktop app and installer were not rebuilt since.
- After each batch: rewrite this file, refresh README / CLAUDE / AGENTS, and remove specs and plans that are fully
  built and no longer cited.

---

## Guardrails
- **Privacy:** never upload or commit `.env`, `data/`, `eval/real_gold.jsonl`, `eval/real_log.csv`, `recon/`,
  `docs/HANDOFF.private.md` or real student mail. Real mail, grades, cookies and gold labels never leave the PC.
  `GMAIL_*` credentials and every password or code are entered by Bosco only (the agent may press
  Sign in on a page Chrome has filled in).
- **Eval integrity:** never edit `eval/report.md`, `eval/model_comparison*.md`, `eval/campus_bench.md` or
  `eval/expert_baseline.md` by hand; regenerate them. Label every number `[Real]` or `[Simulated]`.
- **Safety:** T3 (pay, transfer, submit, log in, delete) has no executor; finance is read-only. Email leaves only
  through T2S (one signed approval per message, recipients from the owner). Readers only read: a POST passes only
  through a reader's named read rule (today only Outlook's `READ_ACTIONS`). The hosted sandbox runs simulated
  data only.

## Standard commands (PowerShell)

```powershell
.venv\Scripts\python -m pytest                 # offline
.venv\Scripts\python -m pytest -m live         # needs the model
.venv\Scripts\python -m secretary doctor
.venv\Scripts\python -m secretary chrome       # Agent Chrome on port 9333
.venv\Scripts\python -m secretary collect
.venv\Scripts\python -m secretary dashboard    # http://127.0.0.1:8765/
.venv\Scripts\python -m uvicorn sandbox.hosted:app --port 8000   # simulated judge sandbox
.venv\Scripts\python eval\redteam_300.py       # 360 cases [Simulated]
.venv\Scripts\python -m secretary eval         # -> eval/report.md
```

Desktop (from `desktop/`): `cargo tauri dev`.

## Recent feature additions (25 Dec 2026)

- **Skills (`5d856e3`, `docs/SKILLS_SPEC.md`):** owner-authored `SKILL.md` procedures saved in SQLite after signed T2 approval; Settings → Advanced → **Skills** (`17c_skills.js`, before `18_lock_and_start.js`).
- **Friends (`feature/friend-chat`, `docs/FRIENDS_SPEC.md`):** optional A2A friend-to-friend AI chat (`FRIENDS_ENABLED=false` by default). Keys sealed in `secret_store`, `/invite/accept` with `bot.pairing` lockout, listener + outbox/daily check wired into `dashboard/app.py`, owner summaries, meeting-time proposal flow, chat phrase cards with 7-day undo, fifth **Friends** view (`17b_friends.js`), and simulated demo seed with exactly two shared free gaps.
