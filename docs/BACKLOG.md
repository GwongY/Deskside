# Backlog: everything promised, planned or marked "next" that is not finished

Checked on 23 Dec 2026 against `main` at `8bb9369` and Bosco's newest branch `feat/reliable-computer-use-background` at
`abdf0d4` (5 commits ahead of `main`, no PR yet). Sources read: every section of `docs/LOYAL_UPGRADES_SPEC.md`,
`docs/ADDON_AUDIT.md`, `docs/AGENT_LOOP_DESIGN.md`, `docs/TRAINING_EXPERTS.md`, `docs/TEST_PLAN.md`,
`docs/ACCOUNT_VAULTS.md`, `docs/HANDOFF.md` (branch copy, 23 Dec), the other specs in `docs/`, PRs #11 to #27, and the
chat that asked for them. Where a document and the code disagree, the code wins and the line below says so.

This is the one place for unfinished work. When an item is done, move it to the "Done" note at the end with the commit,
and say how it was checked.

## How to read it

- **State:** `not built` · `partly` (some of it works) · `offline only` (built and passes offline tests, never run on
  Bosco's PC or real sites) · `not reachable` (built, but a normal user can't turn it on or use it without editing
  `.env` or running a command, which Bosco counts as a bug) · `not trained` · `not measured`.
- **Asked by:** `Bosco` = he asked for it in his own words · `Spec` = in a spec he approved ("Run the spec now", "Fix and
  add design") · `Suggested` = proposed by Claude, never confirmed.
- **Size:** S = under half a day · M = 1 to 2 days · L = more.
- **3 Jan?** = worth doing before the submission (deck and 3-minute demo due 3 Jan 2027, 23:59 HKT).

## Totals

| State | Count |
| --- | --- |
| Not built | 16 |
| Partly | 18 |
| Offline only (needs a PC or real-site check) | 18 |
| Not reachable by a normal user | 1 |
| Not trained | 3 |
| Not measured | 6 |
| **Open in all** | **62** |

Of these, 29 were asked for by Bosco himself, 22 come from specs he approved, and 11 were only suggested.

## 1. Submission (due 3 Jan)

| # | Item | Source | Asked by | State | What is missing | Proof it is done | Size | Depends on | 3 Jan? |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| S1 | 3-minute demo on simulated data | HANDOFF §3 | Bosco | not built | No demo script or recording in the repo (it may exist outside it; not checked) | A video file and its shot list, simulated data only | M | S6 | Yes |
| S2 | Deck, at most 15 slides plus student ID copy | HANDOFF §3 | Bosco | not built | No deck in the repo | A .pptx with every number labelled `[Real]` or `[Simulated]` and regenerated | M | S4, S5 | Yes |
| S3 | Resource disclosure | `docs/submission/RESOURCE_DISCLOSURE.md` | Bosco | partly | Final numbers and model list after S4 | The file matches the regenerated reports | S | S4 | Yes |
| S4 | Regenerate the numbers with Nanbeige | HANDOFF §2 | Spec | partly | `secretary eval`, `eval/compare_multi.py --no-prompt` and `pytest -m live` were last run with Qwen4 | New reports dated after 22 Dec, made by the scripts (never edited by hand) | S | his PC | Yes |
| S5 | 40 to 50 real gold deadlines (13 today) | spec §2, TRAINING_EXPERTS step 1 | Spec | partly | 27 to 37 more labelled with `eval.label_real_ui` | `eval/real_gold.jsonl` count on the PC (never committed) | M | his mail | Yes: one item moves F1 by 4 to 8 points |
| S6 | Merge the computer-use branch into `main` | branch `feat/reliable-computer-use-background` | Bosco | offline only | No PR; installers build and pass checks on GitHub since `abdf0d4` | PR merged after his two real-model checks | S | his "continue" in the PC session | Yes |
| S7 | Source offer for PyMuPDF (AGPL-3.0) in the installer | HANDOFF §4 | Suggested | not built | The installer ships PyMuPDF; its source must be offered to whoever gets the installer | A notice and source link in the installer or README | S | none | Yes, if the installer is handed to judges |

## 2. Live checks on Bosco's PC (built, never run for real)

| # | Item | Source | Asked by | State | What is missing | Proof it is done | Size | 3 Jan? |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| L1 | Loop download and web form fill | PR #26 | Bosco ("Fix") | offline only | Never run on a real site | One file saved from Canvas or Blackboard; one real web form filled and left unsent | S | Yes |
| L2 | Computer use on real school sites | HANDOFF §5b | Bosco | offline only | Only made-up pages so far | A mark, a due date and one file read from his signed-in sites | S | Yes |
| L3 | Desktop apps (Windows UI Automation) on real apps | PR #27 Layer 3 | Bosco | offline only | Tested against a stand-in desktop only | File Explorer and a PDF viewer read on his PC, nothing changed | S | Optional |
| L4 | Outlook web reader in a full collect | HANDOFF §1 | Bosco | offline only | Full collect not run; token refresh after an hour unknown | Site line in Settings, mail sorted, nothing marked read | S | Yes |
| L5 | School sites collect and Teach on eStudent | HANDOFF §1, PORTAL_READER_SPEC phase 7 ("Not started") | Spec | offline only | Phase 7 live check never done | Pages opened and items found per site written in HANDOFF | S | Yes |
| L6 | Agent Chrome stays signed in after restart and reboot | HANDOFF §1 | Spec | offline only | Restart and `--autostart` reboot not checked | Still signed in after both | S | No |
| L7 | Desktop window click-through | HANDOFF §1 | Spec | offline only | Chat cards, Schedule, Vault, Settings, My data not clicked in the built app | No 403 and each card works | S | Yes (demo uses it) |
| L8 | Network block on Windows | HANDOFF §1 | Spec | offline only | Not run with real Discord and mail | `secretary privacy-report` shows 0 unexpected destinations | S | Yes (deck claim) |
| L9 | Discord minimal mode, cards, pairing | HANDOFF §1 | Spec | offline only | Pairing from a second account untested | Each works from a phone | S | No |
| L10 | Email send (T2S) on real classic Outlook | HANDOFF §1 | Spec | offline only | Never touched real Outlook | One mail to himself in `drafts`, then `send` | S | Optional |
| L11 | Restore and export with a real SQLCipher vault; real fillable form; real notes folder; a week of real mail for phishing false alarms | HANDOFF §1 | Spec | offline only | None run on real data | Each listed in HANDOFF with the result | M | No |
| L12 | Retests left from PC test rounds 4 to 7 | this thread, 20 to 21 Dec | Bosco | offline only | Bot token remove and re-save, a second Gmail, archive of a newly collected mail, reminders, watches and accuracy, one-step PolyU Login | Each passes in his PC test | S | Yes |
| L13 | First start: setup .exe and one real model download on a clean PC; Vulkan build | FIRST_START_SPEC "Not checked yet", HANDOFF §4 | Bosco | offline only | No real download run yet | Clean PC reaches a working chat | S | Yes (judges install it) |
| L14 | Mac installer on a real Mac | HANDOFF §4 | Suggested | offline only | Nobody has opened the .dmg; Bosco has no Mac | Opened on any Mac | S | No (no Mac) |
| L15 | Study plan import into Google Calendar and Outlook, then re-import | HANDOFF §4 | Spec | offline only | Not tried | Events move, not duplicate | S | No |
| L16 | Fara pointing with the real model | HANDOFF §5b | Spec | not measured | The benchmark uses a stand-in | Point accuracy from a run with Fara loaded | S | Optional |
| L17 | Model tiers: Pack of Pups and Loyal 6GB | spec C1 | Spec | not measured | Entries are in `eval/models.json`; never run | A `compare_multi` report row for each | M | No |
| L18 | Tab survives the browser connection closing (approval card resume) | PR #15 review | Suggested | offline only | Live check never reported | An approved step resumes on the same open tab | S | Yes |

## 3. The 18 add-on ideas (Bosco: "if it cannot, it is a bug")

Bosco asked for each of these to work from a plain prompt (21 Dec, "These also"). `docs/ADDON_AUDIT.md` marked them;
the states below are checked against the code on the branch.

| # | Idea | State | What works now | What is missing | Proof it is done | Size | 3 Jan? |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A1 | Course file autopilot | partly | Questions across notes-folder files; loop `download` saves a file when given its link | Finding a course's files by week without a pasted link; not tried live (L1) | "get week 3 slides for ABCT2326" saves the file with no link | M | Optional |
| A2 | Rule keeper | partly | Late penalty and rules from a syllabus in the notes folder | No attendance record is read, so no "one more absence" warning | Attendance read from a portal and a warning given | M | No |
| A3 | Group project tracker | not built | Bot reads DMs and mentions only | Reading a group channel needs Discord message access and the group's consent | Tasks listed from a test group that agreed | L | No |
| A4 | Exam hint catcher | partly | Transcripts searchable with timestamps | Nothing is marked as an exam hint automatically | "exam hints this week" lists marked moments | M | No |
| A5 | Learns from corrections | partly | Corrections become lessons at once | Retraining the expert from them is by hand | A script builds a training set from lessons (simulated twins only) | M | No |
| A6 | Application prep | partly | PDF forms filled from saved details; web forms through the loop (PR #26) | Web form fill not tried live (L1) | One real application form filled and left unsent | S | Optional |
| A7 | Document vault | partly | ID, passport, date of birth, phone, address, bank saved sealed; expiry as a reminder | Document files (scans, PDFs) are not stored | A file saved sealed and opened again | M | No |
| A8 | Form filler | partly | PDF forms; web e-forms through the loop, offline only | Live check (L1); Chinese values are left blank | A real e-form filled, Chinese name included | S | Optional |
| A9 | Letter inbox | partly | PDF letters in the notes folder are read and searched | Photos need a local OCR model; `ocr_base_url` is only in `.env` (see D4); no OCR model chosen or licence checked | "what does letter.jpg say" answers on his PC | M | Optional |
| A10 | Tax helper | not built | Filing is refused (T3), as it should be | No salary or MPF record reader, no eTAX field map | A filled draft of eTAX values from simulated records | L | No |
| A11 | Family mode | not built | Reminders about family members only | One owner per install; no second person or shared space | Two people, each sees only their own items | L | No |
| A12 | Job tracker | partly | Opportunities keep a status; follow-ups as reminders | Fitting the CV to an ad | A CV draft matched to one ad, waiting for approval | M | No |
| A13 | Bills and claims | partly | Bill dates from statements; "my rent is due" reminders | Claim forms only when they are PDFs | A web claim form filled and left unsent | M | No |

The other five ideas (change alerts, workload planning, money watcher, seat watcher, real-mail results) work from a
prompt.

## 4. Training and measuring the models

Bosco asked to train one or two models (19 Dec) and said the models are not finished training (20 Dec).

| # | Item | Source | Asked by | State | What is missing | Proof it is done | Size | 3 Jan? |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T1 | Mail sorting expert, version 2 | TRAINING_EXPERTS step 3 | Bosco | not trained | Version 1 found 8 of 13 real deadlines, plain Nanbeige 11 of 13 `[Real]`, so it can't ship | Finds at least as many real deadlines as plain, with less junk | M | Optional |
| T2 | Class-or-deadline rule in code | TRAINING_EXPERTS step 2 | Spec | not built | Tried by hand only (67.0 to 84.3 F1, written on the same records) | Better on records it was not written from, no true deadline hidden | S | Yes |
| T3 | Deadline expert | TRAINING_EXPERTS step 4 | Bosco | not trained | Only if T2 is not enough | Same ship rule on real mail | M | No |
| T4 | Chat routing on Nanbeige | TRAINING_EXPERTS table | Spec | not measured | Keyword rules alone 86% intent; Nanbeige not measured | A campus-bench tools row for Nanbeige | S | Yes |
| T5 | Eligibility expert | spec §7 | Spec | not built | No test data | Not before the submission | L | No |
| T6 | 64 open tasks with the loop and Nanbeige | AGENT_LOOP_DESIGN §6, §7 step 2 | Spec | not measured | Only fast paths (25 of 64) and the scripted smoke run are reported | `eval/open_tasks.py --mode loop` report | S | Yes (deck number) |
| T7 | Bigger planner, only if T6 falls short | AGENT_LOOP_DESIGN §5 | Spec | not measured | Depends on T6 | A loop report with the bigger planner | S | No |
| T8 | Nanbeige step expert and Fara pointing training | AGENT_LOOP_DESIGN §9.3 | Spec | not trained | Decide after L16 and T6 | Better scores than plain on unseen tasks | L | No |
| T9 | SCNet price per card-hour | TRAINING_EXPERTS | Spec | not measured | Never checked; cap is US$60 | Price written before any run | S | Before any training |

## 5. Agent loop and app gaps

| # | Item | Source | Asked by | State | What is missing | Proof it is done | Size | 3 Jan? |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| D1 | Cut the 65 fixed handlers to about 10 to 15 | AGENT_LOOP_DESIGN §7 step 7 | Bosco ("can fixed handlers be reduced") | not built | No handler removed yet; each needs its tasks run before and after | One small PR per cut, same answers and cards | L | No |
| D2 | Stop a loop task from Discord | AGENT_LOOP_DESIGN §7 step 6 | Spec | not built | Stop exists in the Ask chat only | "stop" in Discord ends a running task | S | No |
| D3 | Discord loop stays inside Discord limits after approval | PR #26 | Bosco | offline only | Not tried on a phone | A Discord-started task can't fill a form after one approval | S | No |
| D4 | Settings rows for the OCR server and the planner model | Bosco's rule (20 Dec) | Bosco | not reachable | `ocr_base_url`, `llm_planner_model`, `llm_planner_base_url`, `llm_planner_thinking` are `.env` only | Each can be set in Settings and by chat | S | Yes |
| D5 | Portal reader gaps | HANDOFF §4, PORTAL_READER_SPEC | Spec | partly | Blackboard opens one page per run; Brightspace is a stub; Blackboard Ultra API unknown; grades not in the weekly review | Each listed fix checked on a live account | M | No |

## 6. Other leftovers

| # | Item | Source | Asked by | State | What is missing | Size | 3 Jan? |
| --- | --- | --- | --- | --- | --- | --- | --- |
| O1 | Learn a new recipe from a model-guided read | HERMES_IDEAS_SPEC | Suggested | not built | Teach mode stays the only way to add steps | M | No |
| O2 | Wipe Discord pairing files in My data delete | HERMES_IDEAS_SPEC | Suggested | not built | Pairing files survive a full delete | S | Optional |
| O3 | Desktop notifications, hosted sandbox deploy (`render.yaml`) | HANDOFF §4 | Suggested | not built | Neither done | M | No |
| O4 | Signed desktop app and auto-update | HANDOFF §4 | Suggested | not built | Installer is unsigned (Windows warns on install) | M | No |
| O5 | Form fill leaves Chinese values blank; PDF statements cut at 12,000 characters | HANDOFF §4 | Suggested | partly | Both are known limits | M | No |
| O6 | Automatic school sign-in works for PolyU only | review of PR #24 | Suggested | partly | Other schools' sign-in hosts are not listed | S | No |
| O7 | "add my email" or "add my mail" adds Outlook even for a Gmail user | review of 1466fd8 | Suggested | partly | Should ask which mail | S | No |
| O8 | `proactive_kit/` is tracked in git, though HANDOFF says to keep it untracked | review of 1466fd8 | Suggested | partly | Old copies of `secretary/` modules; remove from git or keep on purpose | S | Optional |
| O9 | Private life-admin direction (vault, banks, form filling) | chat, 21 Dec | Bosco (idea) | not built | Discussed; nothing decided | L | No |
| O10 | Credit line for ideas from Hermes Agent and NOCA, Freefall, Cua Driver in the deck | HANDOFF §3, AGENT_LOOP_DESIGN §9.7 | Spec | not built | Credit slide | S | Yes |

## 7. Rejected or replaced (not open)

| Item | Decision | Where it was said |
| --- | --- | --- |
| GPA page test on eStudent | Dropped: Bosco has no GPA page | His message, 20 Dec |
| 9B Campus-SLM training (Qwen3.5-9B on SCNet) | Replaced by Nanbeige 4.3 3B experts | Spec, 19 Dec; his "1 or 2 models, not 3/4B requirements" |
| Poodle 4B | Ruled out: CC BY-NC 4.0 licence | Spec, 19 Dec |
| Qwen4-35B-A3B as the default model and first planner | Replaced: Nanbeige only since 22 Dec; base Nanbeige plans first | His "Naneign is strong at tool use", 21 Dec; LOYAL spec §C1 on the branch |
| Dexter-1 mouse mode (spec C3, PORTAL_READER phase 6) | Replaced by the app's own computer use with Fara to point (PR #26, #27) | His "closer to true computer use", 22 Dec |
| Cua Driver as a library | Replaced: write our own desktop code | His "Write our own", 22 Dec |
| Approval card for the password-free PolyU Login | Replaced: pressed automatically, Settings switch to bring the card back | His message, 20 Dec |
| Browse expert | Dropped: the misses were code, not the model | TRAINING_EXPERTS, 23 Dec (his PC session) |
| Training order deadline, router, eligibility, browse | Replaced: real labels first, then a code rule, then triage v2 | TRAINING_EXPERTS, 23 Dec |

## 8. Why these were left

- **Audits marked items "Partly" without a build step.** The 18 ideas were checked on 21 Dec; only the "Yes" gaps
  became work, and the "Partly" rows had no task.
- **Each day's new direction replaced the last list.** Agent loop (21 Dec), then computer use (22 Dec), then one
  browsing engine and installers (23 Dec). HANDOFF kept a list, but nothing tracked items across documents.
- **Live checks need Bosco's PC.** Every batch added checks (L1 to L18); the cloud sessions can't run them and they
  were never scheduled.
- **Training waits on real labels.** Every training step is gated on 40 to 50 real gold deadlines (S5), which have not
  been labelled, so T1 to T3 never started.

## Suggested order up to 3 Jan

1. S6 merge the branch, then L12 and L1, L2 on his PC (one evening).
2. S5 label real mail, then T2 the rule, then S4 and T4, T6 regenerate the numbers.
3. D4 Settings rows (small, fixes a rule breach), S7 licence notice.
4. S1 demo and S2 deck with S3 disclosure and O10 credits, from the regenerated numbers only.

Everything else waits until after the submission.

## Done

(Move finished items here with the commit and how they were checked.)
