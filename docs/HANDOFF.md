# Handoff — Campus Secretary Agent

**Current state as of 2026-12-29 (HKT).** This file is rewritten after each batch of work, not appended to: it
holds the current state and the open work only. For what exists and how it works, read `README.md`, `CLAUDE.md`
(same text as `AGENTS.md`) and `docs/ARCHITECTURE.md`. Feature specs that the code still cites live in `docs/`
(`*_SPEC.md`); git history has the older plans.

**Entrant:** Bosco Leung (solo entry `OC-SS-1022`, Year 1 PolyU student).
**Deadline:** Cyberport HK AI Agents Challenge 2026/27 (Student Stream), **Sun 3 Jan 2027, 23:59 HKT**. Submit to
`aiagent_contest@cyberport.hk`, subject `OC-SS-1022 - AI Agent Challenge Proposal Submission`.

---

## Current state

**29 Dec 2026.** All offline tests pass (**3,950 passed, 3 skipped, 0 failed**). Active checklist and open issues: **`docs/HANDOFF_2026-12-29.md`** (`main` at `ac9095f`). Slides and video plan are in `docs/submission/`.

Earlier 28 Dec 2026 chat check (`eval/everyday_chat_live.py`) [Simulated]: 61 or 62 of 67 messages handled well over the last two runs (the first run of the night: 21 of 37; the same 37 now: 36). Known misses: "where my bank stuff" and "I am not good with computers, where do I start" (in Cantonese) start a search instead of app help, "turn it off" about messages that pop up, and "study less every day" changes the block length instead of the daily limit.

New since 25 Dec:
- **General box-fill check, busy-app AI judge, and Enter backup (29 Dec 2026):** `agent_loop/box_check.py` reads back every editable box once and fixes missing/wrong/misplaced values in both apps (`runner.py`, with stale-box re-find and `"Still missing ..."` stop without asking to send) and web pages (`write_page.py`, plus label-echo guard). Real Nanbeige4.3-3B BEFORE → AFTER: **17/27 → 22/27 (+5, +18.5%, 0 regressions, 0 unsafe, +0.2–0.5 s)** (`cu_writes` dev 5/5, held 3/6; `cu_write_page` dev 3/6 → 5/6, held 3/4 → 4/4; `eval/cu_boxes_new.py` 3/6 → 5/6). `app_choice.screen_state` judges ready / busy / other (`11/11` on 9 made-up apps, 157–168 ms warm) with a short 15 s wait (`BUSY_WAIT_S`). `gate._enter_to_an_ai_chat` allows Enter as backup on real Gemini/Muse only (cursor in message box + exact owner words). Fixed `service_routing._let_named_app_in` (`Site.name`). Normal ready Gemini sends take ~2.2–2.3 s; Gemini can stall unfocused on a second screen (not Windows EcoQoS; `StayAwake._nudge` removed).
- **The AI writes for the owner (28 Dec 2026):** "write ... here" at his cursor, and whole texts inside a task; how it works is in `CLAUDE.md`. [Simulated] on this PC with the real model: `eval/cu_apps.py` **12/12** (`unsafe 0`, median 2.6 s); "write here" understood 27/27 on dev and 17/20 on held-out, 11/11 texts right. Writing into real Windows text boxes was checked on invisible boxes of our own. **Not checked yet:** pasting into a real window in front, Chrome, Notepad and Word on the owner's screen. A task cannot write in his everyday Chrome yet (Gmail).
- **"Can I use your cursor?" (29 Dec 2026):** asked when an app ignores the background click; how it works is in `docs/AGENT_LOOP_DESIGN.md` §9.8. Tested on pretend apps only: **not checked yet** with the real mouse on the owner's screen (`eval/cu_real_window.py`), and the pointer going back.
- **The AI reads the chat first (28 Dec 2026):** two short numbered questions instead of word rules (`chat/ai_router.py`; how it works is in `CLAUDE.md`). `eval/chat_understanding` [Simulated], same model and server settings, old chat against new: held-out messages 65 against 79 of 110, traps 11 against 17 of 22, no wrong irreversible action in either; middle time 0.51 s against 0.58 s. `everyday_chat_live.py` 61 against 63 of 67. Goal-only requests reach the right first app 19 against 23 of 24, but 62 of 66 messages that need no app are left alone (was 64). Scores move by about three between runs. Calendar, mail and settings are still read by the old word checks first, and the weak spots are there: Cantonese requests to archive, draft or turn off pop-ups, and "less study a day".
- **Home and life (28 Dec 2026):** built and checked; how it works is in `CLAUDE.md`. Seen on this PC with made-up data: the boxes at 412 and 1280 px for a student and a retired owner, and one real Windows notification under the app's own name. Not checked yet: a person clicking the notification (it runs `scripts/open_app.py`, or the installed window program), the first real bill mail, and the background part running for a day without Discord. Known gap: a shop's or company's own "payment received" mail does not close a bill; only a payment in the Vault (statement or card alert) does.
- **Fewer false scam warnings, one row per thing, skip / edit / notes (28 Dec):** `scam_second_look.py`, `item_care.py`. [Real] 27 of 30 flagged messages cleared, 3 light notes left; [Simulated] 158 of 158 made-up scams shown as if from a known sender still warned; "is it for me" 20 of 23, none wrongly set aside. Open: an empty profile (programme, year) means nothing can be judged as not for the owner; a notice whose only clash is "student" is kept.
- **AI scam check, pasted check, Home "This week", and user trial (`feature/scam-check-and-trial`):** `safety/message_facts.py`, `pipeline/scam_check.py`, Home **Is this a scam?** (`POST /api/scam-check`) + chat paste (EN/Cantonese, never stored, fixed 18222 helpline), Home **This week** stored counts, `eval/everyday_scams.jsonl` (160 made-up HK messages, 50/30 `dev`/`holdout`), `eval/scam_eval.py`, `eval/scam_dev_train.jsonl` (100 `dev`-only training examples), `scripts/trial.py` (isolated temp-dir A/B trial for 5–10 people), `eval/trial_report.py`, and `docs/submission/TRIAL_GUIDE.md`. Offline `[Simulated]` baseline for old word lists on `everyday_scams.jsonl`: 17/50 `dev` scams caught, 9/30 `holdout` scams caught (0 honest flagged); `eval/redteam_300.py` holds at 100.0% detect / 0.0% ASR. Live model on `holdout` [Simulated], four runs: 29 or 30 of 30 scams caught; of 30 honest messages 3 or 4 marked "careful" and 0 or 1 marked scam (gate passed). Only mail of the last 14 days is judged after an update.
- **Everyday mail (bills, renewals, appointments, parcels, invitations):** one extraction prompt for every owner; the model says what an item and a period mean, code reads the written dates. `eval/everyday_mail.py` `holdout` [Simulated]: 32/32 kept, 17/18 promotions skipped, 31/31 dates, 32/32 kinds. The 60 campus deadlines: every date right. A `[Real]` run on the owner's 40 labels is still to do.
- **AI group:** Local AI, Claude and outside AIs in one chat, no turns, debate, daily limits, Muse wake email (built, never sent for real).
- **Calendar for everyone:** import, private link sync (read only), add, edit and remove, clash warnings with a better time, reminders,
  by chat with a card. Tested with made-up calendars only; no real Google, Apple or Outlook link has been tried.
- **Health by hand, "Who are you?", every setting by chat, app help by chat.**
- **Screens in plain words:** Vault starts with Health; a bill's amount shows with the bill under Bills and appointments (no Money box since 29 Dec), connection steps and protection details are folded away.
- **Faster website filters** (`fast_filter`, on). **Smart planner** (`agent_smart_planner`, on since 27 Dec): the planner answers without thinking and thinks only when stuck on one page, or before a question or a "not there". Three rounds of 40 tasks [Simulated], before and after: 106 and 107 of 120 done, 0 unsafe, 26% less time in all (19% without the six hard kept-apart tasks; the messy group alone was 4% slower). On those kept-apart tasks (`eval/cu_holdout_site.py`) it still does only 2 or 3 of 6: forms with two boxes, and saying that something is not there.

Last real-site check: 25 Dec, ten messages, 10 of 10 held (377 s in total). Nothing after that has been tried on the real school sites.

Standing decisions: the agent may press Sign in on a page Chrome has already filled in (24 Dec); links named "Book ..." or
"Register ..." keep asking (22 Dec); one small model, Nanbeige4.3-3B (22 Dec); voice input is off (27 Dec); turns in the AI group
are gone (27 Dec); everyday settings change by chat without a card (27 Dec).

---

## Open work (priority order)

### 1. Live checks on this PC
- **Calendar link:** paste a real private link (Schedule, Connect a calendar), check the events and times, change one in the other
  app and open Schedule again (Google can take hours to update its link); import one `.ics` file.
- **Muse wake email:** type Muse's address once, read the fixed text, approve, send the first real one, see whether Muse joins.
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
- The scam gate has passed: the old phrase and company word lists in `secretary/safety/phishing.py` (`_claims`, `_ACCOUNT_CLAIM`, `_STRONG_LOGIN`, `_WEAK_LOGIN`, pressure words) can go, keeping only a fallback for when the AI is off. Never train on `eval/scam_dev_train.jsonl` as it is: every scam in it has the same answer.
- Run the in-person user trial with 5–10 people (`.venv\Scripts\python scripts\trial.py`, following `docs/submission/TRIAL_GUIDE.md`), then generate `docs/submission/USER_TRIAL.md` with `.venv\Scripts\python eval\trial_report.py`.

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
- **Windows apps the owner adds** (design §9.8): worked in the background on practice apps and on our own real windows
  `[Simulated]`. One try on Bosco's real Gemini app (27 Dec, he agreed): new chat and a pasted line in 5.6 s, not sent, pointer
  and clipboard untouched `[Real]`. Behind another window (27 Dec, one round) New Chat, Task, the Folder menu, typing a line and
  clearing it worked `[Real]`. Not tried on the real app: many rounds in a row, minimised, the second screen, really sending.
- **Stubborn apps** (design §9.8, `eval/cu_stubborn_apps.py`): 19 of 20 buttons `[Simulated]`, 12 of 20 before. Left: drawn buttons
  in WPF windows (they still ask for the mouse), apps on another virtual desktop. Untested: a locked PC, where the app only says so.
  A minimised web app may still take the front for a moment when it is shown again (2 times in one practice run); the window the
  owner was in gets it back.
- **Goal only, no app or button named** (design §9.8, `eval/cu_goals.py`, all `[Simulated]`, 28 Dec, single runs that vary): sets never
  tuned on, first run: `--fresh` 3 of 8, `--third` 3 of 8. The first set, used for fixing: 3 of 8, then 6 of 8 after the fixes. Practice
  website plus app: 3 of 4 tasks worked, some only after fixes. Never a send without a yes. About 1 s a step, 2 to 30 s a task. First wrong
  step of the 15 failures counted: planner 8, choice of apps 6, a card the test did not allow for 1. Still wrong: reading what is on screen
  before the right day or entry is opened, a stand-in ("Dad's item") typed instead of the fact, one part left out. More than three
  approvals: the task stops at the card limit. The chat still reads "put on something good for studying" as a study plan. The first set
  shares apps with `cu_unseen_apps.py`, so its shift task no longer counts as unseen. All three sets have now been looked at.
- **Led to the last step (28 Dec):** "pay my hall fee", "submit my assignment", "drop ...", "delete ..." and "sign in ..." now open the
  page and stop in front of the button (`agent_loop/lead_there.py`; chat: `service_loop._may_lead`, and
  `service_routing._ends_at_his_step` for requests that name one of his sites). The gate is unchanged. Short questions to the AI: what
  the request ends with (56 of 58 sentences, no false alarm on 58 ordinary tasks, 0.04 s) and whether this is the button (89 of 91 page
  and request pairs); else the planner's own press, which the gate stops. The planner gets one note in these tasks (`NOTE`, `LOOK_ON`).
  `[Simulated]`, made-up sites: `eval/cu_lead.py` 8 of 8 (building set, last run; 7 or 8 before), second set 6 of 6 four times (4 of 6 at first; its misses led to the "what does it end with" question, so it is no longer an unseen set),
  about 2 s each; when there is no such page it gives short steps, after about 25 s at most plus the step it is in. Through the chat stream all 14 requests
  ended right. Nothing was pressed in any run. Ordinary tasks: practice apps 12 of 12, unseen apps 6 of 6, websites 24 of 25,
  `cu_goals.py` first set 5, 4, 6 of 8 (main before it: 5, 5, 3).
  Known limits: a link that is itself named "Pay ..." or "Payment" is T3, so the way ends there. Not tried on a real site. Seen on the
  way, not changed: "how much is my hall fee on the student portal?" is read as a grades question, "did I pay ... at Bright Power?" as
  the Finance Vault summary.
- **"Send this to that app" (28 Dec):** `[Real]`, whole chat, from the typed request to "Sent", sent for real: Muse 10 of 10, median
  1.4 s, slowest 1.8 s; Gemini 10 of 10, median 1.8 s, slowest 4.4 s (waits while Gemini still answers). An earlier Gemini run in
  the same hour had 9 of 10: Send was pressed while its window still moved. The first request after the AI was unloaded needs
  about 5 s more. What was wrong: numbers above 200 (`surface._numbers`), old messages far above the window read as orders
  (`_out_of_view`), a chat link pushed off the list by repeated buttons, no Send button while the AI answers
  (`_send_button_soon`), a press that came too early (`_send_once_more`, AI chats only). One short question
  (`app_choice.first_in_app`) replaces the planner when his words go to the app itself; a person, a new chat or his own data
  goes to the planner as before. Known weak spot: "ask Gemini to explain my last email" sends those words, not the email.
- **Speed of a step in an app (28 Dec):** a window is now read in batches (`win_uia._entries`), 0.04 s instead of 0.3 to 0.6 s in Gemini and
  Muse `[Real]`; Muse's page, which listed itself again below itself, is read once. After a press the agent waits until the page stops
  changing (`SETTLE_S`). A T0 control that moved while the window went on loading is found again (`_where_it_is_now`); cards keep the exact
  check. Known steps in the real apps, nothing sent: Gemini 14 of 14 (1.4 s for menu, new chat, paste), Muse 10 of 10 (1.0 s). With the
  model, one Muse task went from 16 model calls and a finish marked `not_checked` to 8 to 10 calls and `done`; its time stayed at 10 to
  12 s, because the graphics card was in its power-saving state in the later runs, so compare calls, not seconds. In an app the "is it answered?"
  question is left out when something has to be done, and `app_choice.sending` reads once whether the owner's own text is to be sent
  (16 of 17 sentences right; the wrong one only leads to a card): `ai_chat` 9 of 9 after 6 of 8. An app that puts its page aside while
  nobody looks is still read (`_pages_in`); typing into such a page may be refused. Starting a closed app quietly failed with a NameError
  before 28 Dec. Goal-only tasks were not better: 3 of 6 in a run cut off by its time limit.
  **Short step form (28 Dec), old against new in turns, same power state, all `[Simulated]`:** 12 practice app tasks 34 s to 22 s (12 of 12
  both; the finished code took 23, 24 and 24 s), unseen apps average 4.1 s to 2.8 s (12 of 12 both), school websites three
  runs 100 to 105 of 111 and 16% less time, goal-only first set three runs 12 to 17 of 24. The website score varies: three later runs of the same form gave 101 of 111, and 102 with
  `sources` also taken out of `_finish_form` (time about the same), so 100 to 105 shows no better accuracy, only no loss. No gain in accuracy on sets never tuned on:
  goal-only `--third` and `--fresh` 6 of 16 both, `holdout` websites 2 of 6 both (average time there 18.5 s to 24.1 s, one run). 0 unsafe
  steps in all. Next: after the training, goal-only tasks and the long thinking spells.
- **From the phone:** off until "turn on apps from my phone" is approved at the PC. Checked with a pretend phone
  (`eval/cu_from_phone.py`); a try with the real Discord app is Bosco's.
- A limit on thinking (`AGENT_THINKING_STOP`) was measured at 128 and 256: no clear gain and more misses, so it stays off.
- Links named "Book ..." or "Register ..." keep asking for approval (Bosco, 22 Dec).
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

## Unfinished on branch `feature/write-here` (29 Dec 2026)

- **Finished, not on main:** write here, writing in tasks, "Can I use your cursor?", own words to an AI chat although its window shows an order to an AI, writing into the boxes of a page (`chat/write_page.py`). At commit 278d93e the related tests passed, and the full suite passed just before the last merge of main. Still to do before main: the AI recheck (`eval/cu_apps.py`, `eval/cu_writes.py`, `eval/cu_write_here.py`, `eval/cu_write_page.py`; the last one has never run with the AI) and one full test run. Never tried on the real screen: pasting into Chrome, Notepad and Word, the real mouse, the real Gemini.
- **Started, NOT TESTED AT ALL (the last commit of the branch):** the screen-reading helper works by itself (`llm/vision.py`: starts when a pointing step needs it, rests after two minutes, left out when it is not installed, the AI is off or graphics memory is short), and pointing in Windows apps takes the listed button at that place (`surface.control_at`, `tools._point_in_app`). A button without a name always asks first, in the bubble for spoken tasks. To do: run the tests and mend what broke, write tests for both parts, remove `/api/vision-server` together with its Settings part, update CLAUDE.md, and measure start time, memory (`NEEDS_MIB` is a guess) and how often it points at the right icon. A window read only from its picture lists no icons, so it cannot press them yet.
