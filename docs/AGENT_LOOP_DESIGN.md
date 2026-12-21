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
- **The small model only classifies.** Nanbeige 3B does well on one-step jobs (mail sorting 100% with its expert
  `[Simulated]`). It has never been trained or tested on choosing tools over several steps.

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

## 5. Planning with a 3B model

Two ways, used one after the other:

1. **Bigger planner now.** When a bigger local model is set as the planner (Bosco's Qwen4-35B-A3B on his PC scored
   98.3% on mail sorting at 0.56 s per mail `[Simulated]`), it plans. The 3B and its experts still do the one-step
   jobs inside tools (sorting, dates, reading). Without a bigger model, the 3B plans with a short tool list and
   JSON-schema decoding, which keeps its output valid.
2. **Tool-calling expert next.** The runs from step 1, plus synthetic traces for the open task set, become training
   data for a Nanbeige tool-calling LoRA (the "router expert" in `docs/TRAINING_EXPERTS.md`, widened from intents to
   tool calls). Rough cost: about 2,000 traces, about US$22 and 1.5 GPU hours on SCNet. Only traces that pass the
   verifier count (valid calls, right tier, task done). After that the 3B can plan alone on a laptop.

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
3. **Planner choice:** a Settings → Model row for the planner model; score the bigger planner.
4. **New tools:** `download` (course files), `read` for photos (needs a text-reading model; licence check first),
   web `fill_form` with vault values filled by code.
5. **Tool-calling expert:** traces from steps 2 to 4, verifier, SCNet run, score again.
6. **Plan view:** the live step list and Stop button in Ask and on Discord.

Each step is one PR with tests and the red-team. Nothing in it removes an approval card.

## 8. Open questions

- Which text-reading model for photos, and its licence.
- Reading a Discord group channel needs that access turned on and the group's consent (group project tracker).
- How long one unattended task may run.
