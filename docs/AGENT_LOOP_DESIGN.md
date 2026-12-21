# General agent loop: design (21 Dec 2026)

Bosco's aim: the agent should finish far more tasks from a plain prompt by itself, instead of a new feature for each
task. This is the design; nothing here is built yet.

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
| `browse` | Read or act on one of the owner's sites | T0 to read; a card for any change | Yes (hybrid browser agent) |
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
- **Bad output stops, it doesn't guess.** Invalid JSON gets one repair try, then the loop stops. An unknown tool,
  the same call twice in a row, or no progress for 3 steps also stops it. The answer then says what was done and
  where it stopped.
- **Nobody there, no cards.** A run from a schedule or watch can't create a card. A step that needs one ends that
  run, and the owner gets a message.
- **Limits:** 12 steps, 5 minutes, 3 cards per task. Every step goes into the activity log and can be undone where
  undo exists.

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
2. **A bigger local planner** (Bosco's Qwen4-35B-A3B) only if the base model falls short on planning, with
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
    blocked. This is the one gap to fix in code, not by training.
- **Training:** not now. Train it only if the open task set shows tasks that fail because page text was not enough.
  A vision LoRA needs screenshots with the right click marked, which costs more than the text experts. The text-side
  browse expert in docs/TRAINING_EXPERTS.md is the better spend.
- **Letter photos need a different model.** Fara is trained to click, not to read a whole page of text. The `read`
  tool needs a text-reading (OCR) model that runs on the PC, with its licence checked first. Fara stays for clicking.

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

Each step is one PR with tests and the red-team. Nothing in it removes an approval card.

## 8. Open questions

- Which text-reading model for photos, and its licence.
- Reading a Discord group channel needs that access turned on and the group's consent (group project tracker).
- How long one unattended task may run.
