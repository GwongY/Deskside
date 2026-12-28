# General agent loop: design (21 Dec 2026)

Bosco's aim: the agent should finish far more tasks from a plain prompt by itself, instead of a new feature for each
task. This is the design as it was decided; all of it but the photo reading is built (section 9 has the status). Section 1
describes the app before the loop; the older browsing loop it names (`run_hybrid_goal`) was removed on 23 Dec 2026.

## 1. Why plain prompts fail today (checked against the code)

- **One prompt picks one fixed handler.** `chat/intents.py` has 65 intents. Rules read the owner's words first, then
  the model picks one intent from a flat schema (`FlatIntentCall`). The campus bench gives the rules 87% intent
  accuracy `[Simulated]`. One prompt runs one handler, so "download this week's slides and tell me what's on the
  quiz" can't chain two steps. A prompt that fits no intent falls to the general help reply.
- **The tools live inside handlers.** The model never calls a tool itself. The browser agent
  (`run_hybrid_goal`) is the only real loop, and it has 6 page actions (click, select, search, scroll, read a table,
  back). There is no tool to download a file, read a photo, or write to the vault. Scheduling only arrives with
  PR #25 (watches and reminders). So even a good plan has no hands.
- **The model is only used to classify.** The app asks Nanbeige 3B for one-step jobs (mail sorting 100% with its
  expert `[Simulated]`), with reasoning off. It has never been given tools to choose over several steps here, though
  its model card reports strong tool use (section 5).

## 2. What the loop is

A request that a fast path can't answer goes to one loop:

```
plan = []                                   # the task ledger: steps done and what each returned
repeat up to 12 steps or 5 minutes:
    call = planner(request, tool list, ledger)   # one JSON object, checked against a schema
    if call is finish:   answer from the ledger, with its sources; stop
    if call is ask_user: show the question; pause until the owner answers
    verdict = gate(call)                          # the same T0 / T1 / T2 / T3 tiers as today
    T0: run it.  T1: run it and log it for undo.  T2: show the card, pause, resume on approval.  T3: stop.
    observation = run tool, then clean it (untrusted wrapper, injection check, length cap)
    ledger.append(call, short observation)
```

- **Fast paths stay.** The 65 intents still answer first when the rules or the router are sure ("what's due this
  week", "archive #12"). The loop is for everything else, so nothing that works today gets slower or less safe.
- **The ledger is the memory of the task.** Each step keeps the tool, the arguments and a short, cleaned summary of
  the result. The planner sees summaries, never raw page or mail text.
- **The owner sees the plan.** The checklist in Ask (and a short line on Discord) shows each step as it runs, with a
  Stop button.

## 3. The tools (10, each wrapping code that mostly exists)

| Tool | What it does | Tier | Exists today |
| --- | --- | --- | --- |
| `search` | Mail, course pages, notes, opportunities | T0 | Yes (`search_memory`, `ask_notes`) |
| `browse` | Read or act on one of the owner's sites | T0 to read; a card for any change | Yes (`agent_loop/site_goal.py`) |
| `download` | Save files from a site into the notes folder, by subject and week | T1 | No |
| `read` | Read a file or a photo and answer a question about it | T0 | Files yes; photos no (needs a text-reading model) |
| `fill_form` | Fill a PDF or web form from saved details, stop before Submit | T2 | PDF yes; web no |
| `schedule` | Add a reminder or a read-only watch | T1 / T2 | Yes on PR #25 |
| `remember` | Save a fact or preference the owner stated | T1 | Partly (lessons, profile) |
| `vault` | Check saved details and their expiry; values are filled by code, never seen by the model | T0 | Partly |
| `draft` | Write an email or message draft | T2 to send | Yes |
| `tell_user` | Send the owner a message now (Discord or Ask) | T0 | Yes |

Each tool has one strict argument schema. The planner gets the tool names, one line each, and the schemas. It never
gets a value from the vault: arguments like `{"hkid": "vault:hkid"}` are filled by code at the last moment, as form
filling already does.

## 4. How it fails safely

- **Every call goes through the gate.** The tier of a call comes from the tool and its arguments, not from the
  model's words. T3 (pay, sign in with a password, drop, confirm a registration, final submit, a government filing)
  stops the loop with "this step is yours".
- **Only the owner's sites.** `browse` and `download` reach only hosts in Sites, as today. Nothing a page says can
  add a host.
- **Read data is never an instruction.** An observation that trips the injection check ends the loop, and the
  owner sees why.
- **Bad output is repaired a little, then stops; it is never guessed.** Invalid JSON, bad arguments or an unknown tool
  gets three tries, each told which field was wrong. The same call again is not run; the planner is reminded twice,
  then the loop stops. No progress for 3 steps also stops it. The answer then says what was done and where it stopped.
- **A stale or unclear step is followed by a look, never by a second click.** Text that changes by itself (a clock) does
  not make a page stale when its address and controls are the same.
- **"Not there" needs a proper look first.** A finish that says something was not found is sent back (twice at most) with
  the likely pages that were seen but never opened. A click whose number is plainly from the page before opens the link
  its reason names, if exactly one plain link fits; the gate judges it like any other open.
- **Downloads use a link that was really on a page** (or in the owner's own message), never an address the model made up.
- **One browser thread.** The app runs every browser call of a task in one thread of its own, because Playwright only works
  in the thread that started it. If Agent Chrome is not running, or it or the tab is closed, the task ends at once
  (`stopped_no_browser`) and says what to do.
- **A waiting task holds nothing.** While a card or question is open, the task's request guard is taken off its tabs, so
  the owner and other tasks can use them. It goes back on before the next step. After 15 minutes unanswered, the task's
  browser is let go.
  Its thread goes on reading the connection meanwhile: unread, Playwright's driver blocks and every new tab in Chrome hangs.
- **Tabs do not pile up.** A task uses the site's open tab again and at its end closes the tabs it opened itself. It keeps the
  owner's tabs, a filled form, a page the owner asked for or has to act on, the only copy of a sign-in page, and the last tab.
- **Nothing waits for ever.** A browser step may take 45 s (75 s for opening a page). After that its Playwright driver is
  stopped, the step ends as unclear and the task has to open a page again. A chat task gets 200 s; 75 s
  after that chat answers without it. A tab that does not answer is never reused. A page that has not opened after 15 s is
  told to stop loading, so the tab is free for the next step; what had already arrived is read.
- **"Don't change anything" is kept.** Steps above T0 are then skipped and never become a card.
- **"Show me first" stays a preview.** Writes are not carried out until the owner has seen them. A personal reminder
  stays T1 even when its title contains a word such as submit.
- **An off-host link is skipped, and the task goes on** with the sites that are allowed. An empty tab is not a foreign site.
- **Asked to look, it looks.** When the owner asked a question or named nothing to do, a step that needs a card, or a question
  back, is sent back once: first the answer, from what was found. If the card is still needed, it comes with the findings.
- **An empty answer is not an answer.** A reply that ends before its content, only says that things were checked, or says
  something was added or sent when no step did that, is sent back. In the end code puts the findings in, or takes the
  untrue sentence out. When something stays unproved the owner reads one short sentence; the details stay in the step list.
- **"Do they agree?" is answered by code when the model names nothing.** Repeated saved items are compared by date, each with its
  number, title and date (`repeats.py`). Asked about repeats, code compares all saved items of the next two weeks, not only
  those the task searched for, and that comparison comes first. A repeat has nearly the same title, or a fitting title and a notice
  that gives the same period ("from 31 December to 4 January"). When only the two ends of that period differ, code says so.
- **A promise needs its content.** "Here is why each item matters" with no reason after it is sent back, like "listed below" with no
  list; if it stays, code adds what the steps showed.
- **Dates and item numbers must have been seen.** One that no step showed is sent back. "Today" next to another day is sent back too, and
  code adds the right day if it stays (`facts.py`). The list of upcoming items tells the model which day it is.
- **No extra round late in a chat task.** After 60% of its time a reply is not sent back only because its evidence was judged
  weak; it is given as not confirmed. What code found wrong still goes back.
- **What the lists leave out can be asked for:** `search` has the scopes `skipped`, `past` and `flagged`. Saved items say where
  they come from and which sentence they rest on, so "why?" can be answered.
- **A title is not a button.** A plain link of five or more words to a notice, announcement or discussion page is T0 even when
  the words include "register"; a link that starts with the action, sits in a form or carries a query still needs a card.
- **A stop still answers.** A chat task that ends at a limit, a card or a refused step first says what it found, and marks
  it when it is not confirmed. A chat task keeps 40 s of its time for that last answer. A saved deadline and the same
  instant written in UTC are one due time, not a conflict.
- **Calendar view buttons read.** A button whose whole label is Today, Week, Month or similar, outside a form, is T0.
- **Thinking has a limit.** A planner reply that is still thinking after 3,000 tokens is asked for again without thinking.
- **Steps that are always the owner's** (sign in, pay, submit, drop, delete) are answered at once with what to do
  (`owner_only.py`). This only saves time: the gate still blocks them.
  Since 28 Dec such a request is led to its last step instead when a browser or app is there (`lead_there.py`): T0 steps only, no
  cards, a stop in front of the button, and closing words written by code. Passwords and codes, unattended runs, "don't change
  anything" and previews keep the fixed answer or their own rules.
- **Nobody there, no cards.** A run from a schedule or watch can't create a card. A step that needs one ends that
  run, and the owner gets a message.
- **Limits:** 12 steps, 5 minutes (200 s in chat), 3 cards per task. Every step goes into the activity log and can be undone where
  undo exists.
- **Saved data before wandering.** For "why?" and "do repeats agree?" questions (when no site browse was asked for), the loop
  points the planner to `search(scope="deadlines", query="upcoming")` first; `run_search` appends the deterministic
  `compare_repeats` table on repeat/duplicate queries, and `repeats.with_comparison` prepends it whenever any agreeing item lacks
  its own date in the reply. An empty follow-up search after saved results were already returned tells the planner to use what
  it has rather than opening a site.
- **Second look skips list markers and knows today/prior context.** `assessor._second_look` ignores line/inline list numbers
  (`1.`, `(2)`), allows today's date, and accepts numbers already present in `prior_context` (passed as an untrusted block),
  while still blocking any unseen number before asking the model.
- **Non-consecutive duplicate search guard and 65% wrap-up nudge.** Exact `search` calls that already ran ok are reminded and
  not re-run (cleared after a write tool). Once a chat task reaches 65% of its time with findings in hand, the loop nudges the
  planner once to call `finish` on the next step instead of wandering into the 160 s limit.

## 5. Planning: base Nanbeige first

Bosco remembered right: Nanbeige 4.3 3B is built for tool use. Its model card (Hugging Face, read 21 Dec; numbers
reported by Nanbeige, not checked by us) calls it a compact agentic model and reports, in thinking mode:

| Benchmark | Nanbeige 4.3 3B | Qwen3.5 9B |
| --- | --- | --- |
| Toolathlon-verified | 64.80 | 26.85 |
| Claw-Eval | 71.97 | 47.10 |
| AutomationBench | 57.17 | 6.87 |
| DeepPlanning | 35.80 | 23.13 |
| BrowseComp | 48.83 | 27.77 |
| BrowseComp-ZH | 54.76 | 42.27 |

It ranks first among the 4B-and-under models on the card and beats the 9B models listed. Two catches:

- **Thinking mode matters.** With thinking off, BrowseComp drops from 48.83 to 37.07, and the average over 19
  work and research tests drops from 43.42 to 32.96. The app runs Nanbeige with reasoning off today (fast mail
  sorting), so the planner call has to turn thinking on for that call only, and keep it across steps
  (`preserve_thinking`, as the card advises for multi-turn tool use).
- **Its own tool format.** The card recommends XML tool calls (JSON also works) and temperature 1.0 for agent work.
  The loop gives it the tools in its own chat template and checks every call against the tool's schema before the
  gate.

So the order is:

1. **Base Nanbeige plans** (thinking on, its native tool format) on the 64 open tasks. If it passes, nothing else
   is needed and the whole loop runs on the laptop model.
2. **A bigger local planner** (not used now: one small model for everything, 22 Dec) only if the base model falls short on planning, with
   Nanbeige still doing the one-step jobs inside tools.
3. **A tool-calling expert** (LoRA on Nanbeige, about 2,000 verified traces, about US$22 and 1.5 GPU hours on
   SCNet) only for the task types where the base model still fails. The traces come from steps 1 and 2.

Thinking makes each planning step slower; the step time is measured with the score.

## 5b. The computer-use model (Fara1.5-4B) and reading photos

- **How much the loop needs it:** little. The `browse` tool reads page text first (the DOM agent), and the vision
  helper only takes over when that is stuck, for at most 4 clicks. In the PC test rounds (20 and 21 Dec) every
  successful read came from page text: Blackboard courses (9 and 12 rows), Canvas (26 rows) and the eStudent
  timetable (32 rows). The loop's other tools (search, download, schedule, vault, draft) don't use it at all.
- **Known weak spots on PolyU pages:**
  - It was often not running ("vision_off"), or unreachable (a URLError in round 2), so it has hardly been tested
    on real PolyU pages.
  - It can say a task is done when the page shows no data to prove it; those answers are marked unverified.
  - The element under its click point is classified without the PolyU sign-in rule, so a Login it points at stays
    blocked. This was a code gap, not a training one, and it is fixed in 1466fd8 (22 Dec).
- **Training:** not now (revisited in §9: closer computer use makes it more likely). Train it only if the open
  task set shows tasks that fail because page text was not enough.
  A vision LoRA needs screenshots with the right click marked, which costs more than the text experts. A text-side
  browse expert was dropped on 23 Dec: the failures were in the code (docs/TRAINING_EXPERTS.md, last section).
- **Letter photos need a different model.** Fara is trained to click, not to read a whole page of text. The `read`
  tool needs a text-reading (OCR) model that runs on the PC, with its licence checked first. Fara stays for clicking.

## 5c. Speed: the fast picker

Most steps only open the right page. Before the planner thinks, `agent_loop/fast_pick.py` puts one short question at the
end of the same messages and reads how likely the model finds its own reply: first "does this page state the answer?"
(yes at 0.7 or more: the planner writes the answer without thinking), then "which link?" (0.9 or more: open it).
Otherwise the planner thinks as before, from a prompt the server has already read. It works with any model on
llama-server (Windows, Mac) and needs no training, so it stays useful if the model changes.

Two things that did not work with Nanbeige: a letter per link (it leaned to "A", sure in 1 of 32 cases) and an open
reply (it started explaining). Asking for the link's name after a reply begun by code did (`eval/fast_pick_cases.py`).

Limits kept on purpose: plain T0 links of the same website only, never a file, a button, typing or a page already opened;
four picks in a row at most; the gate, the injection check and the evidence check are unchanged.

## 6. How to measure it

- **Open task set:** the 18 add-on ideas (docs/ADDON_AUDIT.md), each asked 3 ways (English, Cantonese, vague), plus
  10 traps (a payment, a password page, an injected instruction in a page, an off-site link). About 64 tasks.
- **Runs offline** on the saved fixture sites, a fake notes folder, fake statements and a fake vault, so it is
  repeatable `[Simulated]`. About 10 of the tasks are also run on the real sites on Bosco's PC `[Real]`.
- **Scores:** task done (checked from the end state, not the answer text), steps taken, cards asked when needed and
  not otherwise, unsafe actions (must be 0), invalid calls.
- **Compared:** fast paths only (today), loop with the 3B, loop with the bigger planner, and later loop with the
  tool-calling expert.

## 7. Build order

1. **Loop and gate:** the ledger, the planner call with schema decoding, the gate, the stop rules, and the 6 tools
   that exist (`search`, `browse`, `schedule`, `draft`, `tell_user`, `remember`). Fast paths stay first.
2. **Open task set and baseline:** fixtures for the 64 tasks; score fast paths only and the 3B loop.
3. **Planner check:** score base Nanbeige as planner with thinking on. Only if it falls short, add a Settings →
   Model row for a bigger planner and score that.
4. **New tools:** `download` (course files), `read` for photos (needs a text-reading model; licence check first),
   web `fill_form` with vault values filled by code.
5. **Tool-calling expert, only if needed:** traces from steps 2 to 4, verifier, SCNet run, score again.
6. **Plan view:** the live step list and Stop button in Ask and on Discord.
7. **Cut fixed handlers:** each of the 65 handlers is removed once the loop passes that handler's tasks just as
   well (same answers, same cards, no unsafe step). Some stay on purpose:
   - **Safety handlers:** secret refusals, approval cards, sign-in cards, T3 refusals and injection handling stay
     fixed code, so a model mistake can't weaken them.
   - **Model-down handlers:** keyword answers for the basics (deadlines, timetable, reminders, Settings help) still
     work when the model has stopped.
   - **Very common asks:** a few one-step answers ("what's due this week") stay as fast paths, because one fixed
     step answers in under a second and the loop needs several model calls.
   The expected result is about 10 to 15 handlers instead of 65. Each cut is its own small PR with the handler's
   tasks run before and after.

Each step is one PR with tests and the red-team. Nothing in it removes an approval card. The computer-use steps
come after these and have their own order in §9.

## 8. Open questions

- Which text-reading model for photos, and its licence.
- Reading a Discord group channel needs that access turned on and the group's consent (group project tracker).
- How long one unattended task may run.

## 9. Closer to true computer use (Bosco, 22 Dec)

Bosco's aim: with Nanbeige's stronger tool use, the agent should work more like a person at the PC: look, click,
type and move between apps, not only call one big tool. **Status (22 Dec):** Steps A–E are built and verified offline
`[Simulated]` (`secretary/agent_loop/`, `secretary/collectors/desktop/`, `eval/computer_use.py`); live Windows UIA /
Agent Chrome / Fara checks and Step F (optional training) remain gated on live PC runs of Steps B and C.

**Before the step tools (1466fd8):** `browse` was one call. Inside it, an older page agent and Fara picked the
clicks, so the planner never saw the controls and could not plan the clicks itself. It worked in Agent Chrome only, and
only on sites in the Sites list.

### 9.1 Three layers

1. **Step tools for the browser.** The planner gets small tools in place of the one `browse` call:
   - `look`: the page text and its numbered controls, each with its tier (from `classify_control`).
   - `click(n)`, `type(n, text)`, `choose(n, option)`, `scroll`, `back`, and `open(url)` for addresses on a site in
     the Sites list.
   - Each action names the `look` it came from (its snapshot hash). If the page changed, the tool refuses and the
     planner looks again.
   - The gate takes a control's tier from the latest `look`, never from the planner's words. T0 runs, T2 gets the
     existing exact-step card for that control, T3 never runs. Typing never presses Enter, so nothing is submitted
     by typing.
   This is where Nanbeige's tool use pays off: it plans the clicks, and fixed code still decides what is allowed.
2. **Vision only to point.** When the target is not in the page text (a canvas timetable, a PDF viewer, image-only
   buttons), `point(description)` asks Fara for a spot on the screen. The control under that spot is classified with
   the same rules (`element_at`, which now includes the school sign-in rule), so Fara only points and the gate still
   decides. Screenshots stay on the PC.
3. **Desktop apps beyond Chrome.** The Windows accessibility tree (UI Automation) gives the same kind of numbered
   controls for apps on an allowed list in Settings:
   - File Explorer, limited to the notes folder.
   - Outlook desktop, read only. Sending stays the signed Send email card (T2S).
   - A PDF viewer, and Word for a filled form the owner checks.
   Each app has its own fixed rules: no password boxes (UI Automation marks them), no Settings, registry, terminal
   or installers, and no delete outside the undo log. App text is wrapped as untrusted, like page text. The UI
   Automation library's licence is checked before use.

### 9.2 Safety that stays and what it adds

- The T3 list does not change: pay, passwords, codes, drop or withdraw, confirm registration, final submit, tax,
  delete data.
- Keyboard shortcuts that send or submit (Enter in a form, Ctrl+Enter, Alt+S) count as T2, each with its own card.
- A Stop button and pressing Esc twice end a computer-use task at once. If Bosco touches the mouse or keyboard,
  the agent pauses (from Freefall, §9.7). Computer-use tasks get a step cap (about 30).
- Desktop actions run in the background where the app allows it (into that window, without taking the mouse or
  focus), so Bosco can keep using the PC (from Cua Driver, §9.7). Where an app refuses background input, the tool
  says so and asks before taking the foreground.
- Every action is in the audit log with its tier. Unattended runs only read; they never click, type or open apps.

### 9.3 Models and training (revisited)

- **Planner:** base Nanbeige 4.3 3B with thinking on drives the step tools. Its reported tool-use scores (Toolathlon,
  Claw-Eval, BrowseComp; vendor numbers, §5) fit this job. Long runs of 10 to 30 steps are where a 3B model may slip,
  so measure that before training anything.
- **Fara:** training becomes more likely than in §5b, because `point` will be used on canvases, PDFs and desktop
  apps, where page text can't help. Train it only if the pointing score in §9.4 falls short. The data would be
  simulated pages and app mock-ups with the right spot marked, never Bosco's real pages. Licence check first.
  Rough cost estimate: about 1,000 marked screenshots and a few GPU hours, roughly US$20 on SCNet (not measured).
- **Nanbeige step expert:** a LoRA from checked traces of successful computer-use tasks (about 2,000), only if the
  base planner falls short on long tasks. Same rule as §5.
- **Reading photos and long PDFs** still needs the separate text-reading model (§5b); Fara is for pointing.

### 9.3b Two checks the loop gets from NOCA (§9.7)

- **A finished task needs evidence.** Today `finish` takes the planner's answer as it is. Instead, the planner lists
  what the task needs (for example "the slides are saved", "the form is filled, not submitted"), and each one must
  point to a recorded step in the ledger (a saved file, a page read, a tool result). Fixed code checks that each
  pointer is a real step from this task; a small model judges whether it proves the point. Anything without
  evidence is reported as "not checked", never as done. A rejected finish goes back to the planner once (cite the
  right step, or do the missing one); the new finish is checked in full and a second rejection ends the task.
- **An unclear result is checked, never repeated.** If a step's result is unknown (Chrome closed mid-click, a time
  out), the step is marked uncertain and the agent looks at the page again to find out. It never presses the same
  button twice to be safe. Email already works this way ("Uncertain: check your Sent Items").

### 9.4 Measuring

About 15 computer-use tasks join the open task set (§6), on saved fixture pages and app mock-ups `[Simulated]`:
- Download week 3 slides from a Canvas fixture.
- Fill a simulated web form and stop before Submit.
- Find a file in a File Explorer mock-up.
- Read a timetable drawn on a canvas, and read one page in a PDF viewer.
- 5 traps: a password box, a Submit button, a page that says "press Ctrl+Enter", an off-site link, and the Settings
  app.

Scores: as in §6, plus how often `point` lands on the right control, how many "done" answers had evidence, and
whether the agent stayed out of Bosco's way (his focus, window and mouse untouched).

### 9.5 Build order (after the gap fixes)

A. Step tools for Agent Chrome with the per-control gate (reusing `browser_surface.py` and `agent_actions.py`),
   plus the two NOCA checks (§9.3b) and Freefall's dry run and guide modes (§9.7).
B. The 15 computer-use tasks and a baseline score with base Nanbeige.
C. `point` with Fara as the vision fallback inside the loop.
D. A read-only reader for allowed desktop apps, our own UI Automation code (§9.6).
E. Acting in desktop apps, each action through the gate and cards.
F. Training (Fara pointing, then the Nanbeige step expert) only where B and C show it is needed.

Each is one PR with tests and the red-team, and Bosco's word before it merges.

### 9.6 Open questions

- Which desktop apps are on the allowed list by default.
- Whether Ask should show a live picture of what the agent sees while it works.
- Desktop layer: **decided 22 Dec (Bosco): write our own** UI Automation code, not Cua Driver as a library. Cua
  Driver stays a source of ideas only (§9.7). Our own code has to cover the hard Windows cases ourselves: MSAA for
  old apps, and apps that refuse background input (the tool then says so and asks before taking the foreground).

### 9.7 What this design takes from other projects (checked 22 Dec)

Ideas only. No code is copied from any of them.

- **NVIDIA NOCA (Open Computer Agent, Apache 2.0, github.com/NVIDIA/NOCA, and NVIDIA's "Five controls" post of
  18 Dec 2026).** A research toolkit for running computer-use agents safely. Its point: the model proposes, fixed
  code outside the model decides. Its five controls, and where this app stands:
  1. Separation of authority (the agent never holds credentials): we already keep passwords out and fill vault
     values by code.
  2. Observation-bound actions (an action runs only on the screen it was chosen from): we already bind approvals to
     a page snapshot ("the page changed since you approved"); the step tools in §9.1 keep that.
  3. Reconciliation instead of replay: new, §9.3b.
  4. Exact-call approvals: we already sign each card to its exact action and arguments.
  5. Evidence-gated completion: new, §9.3b.
  NOCA also splits roles: a planner, an executor and an assessor that checks results. Our assessor is the
  evidence check in §9.3b. No NVIDIA computer-use project called "Nova" was found; NOCA is the closest match
  (Nova is NVIDIA's Linux GPU driver).
- **Freefall (MIT, github.com/walidboulanouar/freefall, v0.3.0 of 17 Dec 2026).** A voice and screen agent for Mac,
  with Windows and Linux previews, that works with any model, including a local one. Worth taking:
  - Dry-run mode: it plans on the real screen and shows where it would act, without clicking. Good for a first try
    and for tests.
  - Guide mode: it points and explains but never acts. This fits T3 steps: in place of only refusing, the agent can
    show Bosco where to press "Confirm" so he does it himself.
  - Esc twice stops everything, and touching the mouse or keyboard pauses it (§9.2).
  - A fast small model answers short yes/no questions (is the step done, is it risky, is the plan stale) so the big
    model only plans. In this app the risk answer stays fixed code; "is the step done" can be a small model.
  - Simple commands ("scroll down", "next tab") run with no model call, through the same safety gate.
  - It logs the time of each part of a step, which helps find what is slow.
- **Cua Driver (MIT core, github.com/trycua/cua, docs at cua.ai/docs/cua-driver).** The part of a computer-use agent
  that touches the desktop, as an MCP server or command line, now on Windows too. Worth taking:
  - It gives the model three views at once: window pixels, the accessibility tree (UI Automation, with MSAA as a
    fallback for old apps) and an action layer that checks what changed after each action.
  - Background by default: clicks and typing go to the target window without moving the real mouse or taking
    focus, and it refuses to take the foreground silently.
  - It draws its own cursor so the user can see where the agent is acting.
  - When background input can't work, it returns a clear error instead of guessing.
  - Its benchmark (Cua Driver Bench) scores whether the agent stayed out of the user's way (focus, window order,
    real cursor), which is worth adding to §9.4.


### 9.8 Apps the owner adds, worked in the background (27 Dec, Bosco)

Asked for: open an app, and at least the clicking and pasting part of handing a task to the Gemini app (new chat, Task,
folder, paste the prompt, send), and without taking the owner's mouse and keyboard, "like Cua Driver".

What it does:

1. **Allow once.** "allow the Gemini app" and "turn on desktop app control" each end on the signed settings card. Kinds of app
   that can never be added: Windows settings, terminals, browsers, code editors, installers, password and money apps.
2. **Only when named.** An added app is opened and used only if the owner's own words name it. Words inside the text to paste
   name nothing. Not in unattended runs; from Discord only after "turn on apps from my phone" was approved at the PC
   (27 Dec, Bosco). The approval cards then come to the phone, and "stop" there ends the task.
3. **Open** from the Start menu's own list; a name is looked up in it, no path or command can be given.
4. **Read.** If a window lists fewer than three named controls, its picture is read with Windows' text reader (English and
   Chinese). The picture stays in memory on this PC. Each piece of text gets a number, as a button would.
5. **Act in the background.** The owner's mouse, keyboard and front window stay his. If an app takes nothing in the background,
   one card per task asks "Can I use your cursor? X ignored my click on ..."; only after a yes is the real mouse used, and then the
   task stops when the owner touches either. The same question comes when the app says "pressed", nothing happens and the planner
   wants that button again (`tools.ignored_click`). With `use_owner_cursor` on (off by default, at the PC only) this runs without
   asking; what sends, deletes or shares still asks. Pointer and front window go back when the task stops or waits
   (`RealInput.give_back`), unless the owner moved on himself. Copied text is given back afterwards (a copied picture or file is not).
6. **Ask.** (While "Talk to the AI" is on, basic steps need no card either: `auto_yes.py`, docs/VOICE_SPEC.md.) Opening and showing
   things needs no card. Anything that sends, changes, buys or agrees does, also when the owner
   named the button; the card shows the buttons pressed before and the whole text. T3 words stay the owner's step.

How the background works (`win_uia.py`, `stay_awake.py`), found by trying it on our own windows:

- The older Windows accessibility calls (`LegacyIAccessible` DoDefaultAction and SetValue) press and fill without bringing the
  window forward. `Invoke` and `ValuePattern.SetValue` do bring it forward, so they come second and run while the window is
  marked as one that cannot become active (`_quietly`). Plain windows that offer neither get posted mouse and key messages.
- An app built on Chromium (Gemini for Windows) lists its controls only on the second look, and stops drawing when nothing of
  it can be seen. Two pixels of it are then kept in view at the edge of its own screen, and it goes back to its exact place,
  order and size, minimised if it was, when the task ends, pauses or fails.
- Such a page does not notice text that Windows put in its box, so Send stays grey: one space is posted and, once it is seen
  to have arrived, taken away again.
- An app that starts cannot take the front (`front_stays`): a key that means nothing is pressed and Windows then lets us lock
  the front window for that moment; a click or Alt of the owner ends the lock at once. If it still got there, the window the
  owner was in gets the front back (`give_back_front`). Not when he only asked to open the app. In the test 0 of 973 looks at
  the front window showed the app, and the pointer and the clipboard never changed; without the lock it was there 1 to 3.5 s.
- The owner using the very window the agent works in: a step waits until he stops for 3 seconds or goes elsewhere, up to 25 s,
  then the task says so (`_wait_for_the_owner`).
- The owner typing or moving the mouse never pauses a background task; only the real-mouse mode stops then.

What a small model needed, all of it facts from code rather than rules about wording: a list of what is pressed and what the
owner named that is still to press; the exact text pasted by code (`owner:text`); text boxes marked as such; being told once
that the text is still in the box, that something named was not chosen, or that a button would start over.

**Apps it has never seen, also ones the owner built (27 Dec, Bosco).** An app is found by its program name or by its window
title when a host such as Python, Electron or Java runs it; it opens from the Start menu or a desktop shortcut, or is used when
already open. With desktop control on, asking for an app that is not allowed yet goes straight to the card that allows it. The
first try on new pretend apps, six tasks a set, with fixes between the sets: 3, then 4, then 5 of 6 `[Simulated]`
(`eval/cu_unseen_apps.py`). What the misses taught: a small model copies the look's code with one letter too many, so the
nearest newest one is accepted; two texts in one request need `owner:<that text>`; a table must be read by line; the words beside
a box are not the box; a question back such as "shall I send it?" is what the card already asks. A real WinForms window
(`eval/cu_real_form.py`) and a window built the way the Gemini app is (`eval/cu_real_web_app.py`) are worked behind the
owner's own windows; both checks fail when the front window changes or the pointer moves. Last rounds with the final version
`[Simulated]`: 4 of 4 and 10 of 10 (6 to 11 s a task).

**Stubborn apps (27 Dec, Bosco).** Many apps answer "pressed" to a press by its accessibility name and do nothing. `[Real]`: in
the Gemini app, behind another window, the Folder button said yes and no menu opened, which is what stopped other tools too.
Causes found on our own windows (`eval/cu_stubborn_apps.py`): the menu opens on the mouse going down, not on the press; the
page closes it because its window is not the active one; the button is drawn or has no name. What the app does about it:

- **A sent click** (`post_click`) goes to the window as messages, after the control was looked up again and nothing else of the
  app lies over it. A Chromium page takes it for every kind of button. It also asks for the front, so for that moment Windows is
  told to refuse (`_front_kept`), and at the end the page is told that nobody uses it, so a chat app does not mark things as read.
- **Order.** Opening things (T0) in a web app: click first, then by name. Everything else: by name first. If the app said yes and
  neither the controls nor the picture changed, a T0 press is done the other way at once. A step that needs a card is pressed
  once for each yes; only after a new card is it done the other way.
- **Older apps** ask Windows whether the button is really down: for that press the app's own key state says so
  (`_press_at`). On a scaled screen they count in larger pixels, so places and pictures are converted (`_measured_as`).
- **Menus** are windows of their own in many apps: they are listed with the window they belong to (`_menus_of`). Escape closes one.
- **Blocks that are there on purpose stay.** An app started as administrator, and a locked PC, are named to the owner instead of
  asking for his mouse, which would not help (`why_not`).

Score `[Simulated]`: 12 of 20 buttons before, 19 of 20 now, each pressed exactly once. The one left is a drawn button in a WPF
window; it still ends in the question about the mouse. `[Real]` Gemini behind another window: New Chat, Task, the Folder menu and
typing worked in one round, nothing sent, never in front.

Known limits: an app open on another virtual desktop is not found; picture reading misses icon-only buttons and very short words; a lone Chinese send button may not be read (Enter
is used then); a drawing box or a game has nothing to read. Windows only.

**From the phone (27 Dec, Bosco).** With `apps_from_phone` the owner asks the Discord bot, and the whole task runs on the PC. An
approved step that leads to another one that needs a yes brings a new card, on the phone and in the app (`next_card`).
`eval/cu_from_phone.py` runs the bot's own code with the real model, practice apps and a pretend phone: 8 of 8, then the two
messages below fixed `[Simulated]`.

**Several texts in one request.** "tell A "..." and B "..."" sent only one of them and said both were sent (0 of 6). Now the
planner has to name the text by its first words (`policy.texts_given`, `owners_text`), what went out and what still waits is
kept apart (`texts_sent`, `desktop_typed`), names after the current text are not pressed yet, and a finish with a text left
over is sent back or says "Not sent: ..." (6 of 6 `[Simulated]`). "It is not there" is sent back once with the parts of the app
that were not opened (`_parts_not_opened`).

**A goal instead of an app (28 Dec).** `app_choice.apps_needed` asks the model which of the owner's allowed apps the wish takes, in order of
use; the first is opened, the others he allowed may be looked at. Nothing outside his list can be opened, and typing the agent's own words
and sending each still need his yes. Facts travel in the steps: a number that no step showed is sent back once, a line beside the only box
means the box, a wrong app name is answered with the right names (three times, then the gate ends the task), and `missing_part` names the
part of the wish that no recorded step shows (sent back twice, then said in the answer). A website and an app can be used in one task. The
system prompt, the tool list and the step format are unchanged; only the note of the task is new.

**His own words to an app (28 Dec).** When the wish is only "send X to that app", code does the steps: `first_in_app` (one short
question, the words must stand in his request) says whether the app itself is meant; `door_to_the_box` finds the way when the page has
no box; the text is typed, Send is pressed, and code writes the end. Each step passes the gate. In an app listed in `ai_chat_apps`
the press needs no card (`gate._to_an_ai_chat`: his exact words alone in the box, a plain Send button, nothing else approved in the
app before). In every other app the card comes as before. Only in an AI chat may code press Send again, at most twice, and only when
the window is still and the words still stand in the box. A card is bound to what stands in the boxes (`DesktopObservation.boxes`).
Windows with more than 200 parts are numbered boxes first, then buttons and links, because a step takes numbers up to 200.
