# Spec — Study Plan v1

**Status:** built 11 Dec 2026 (§15 lists where the code differs from this draft). **Owner:** Bosco.

## 1. Goal

The student asks "plan my week" (or 「幫我排下今個星期溫書」). The agent proposes study blocks that:
- are sized to how much work each deadline needs;
- avoid classes and the hours the student doesn't study;
- spread the work out instead of cramming the night before;
- say plainly when there isn't enough time.

The student checks the plan on a week timeline, then approves it **once** (T2). It is downloaded as an `.ics` file that calendar apps update on re-import instead of duplicating. When a deadline moves or a task is finished, the agent offers to re-plan. It never changes the calendar on its own.

**What does not change:** the model never picks times. The scheduler is plain deterministic Python, so the same inputs always give the same plan. The model only routes the chat request (as now) and may phrase a one-line summary from the plan's own numbers (the `briefing.py` rule: rejected if it names a number not in the facts).

## 2. What exists today (build on it, don't duplicate it)

| Piece | Where | Limitation |
|---|---|---|
| `compute_workload_plan` | `secretary/pipeline/plan.py` | One fixed 2 h block per deadline, whatever the work. Fixed candidate hours (14, 16, 10, 19, 8). Ignores `weight`. No daily cap, no study-hours preference. Doesn't split work across days. |
| `parse_timetable_ics` | same | Fine. But the timetable is only read from a one-off Discord `/plan` attachment and never stored, so chat and the workspace can't use it. |
| `export_study_blocks_ics` | same | `uuid4` UIDs, so every export **duplicates** events. No RFC 5545 text escaping (`,` `;` `\` newlines in titles). No `SEQUENCE`, no cancellation of removed blocks. |
| `cmd_plan` / `cmd_export` | `secretary/bot/commands.py` | `cmd_export` ignores the timetable. The plan is markdown only. |
| Chat `plan_study` intent | `secretary/chat/intents.py`, `service.py` (~line 701) | T0 read only: returns markdown, with no approve step. |
| `/api/calendar` + Schedule view | `dashboard/data.py: panel_calendar`, `static/index.html` | Lists upcoming items only. No classes, no study blocks. |
| Moved-deadline detection | `pipeline/deadlines.py: record_move_if_any` | Doesn't touch any plan. |
| T2 approval broker | `safety/approval_token.py`, `service._execute_t2_sync` | Ready to reuse: a new `action_type`. |

## 3. Scope

**In v1:**
1. Stored timetable (`.ics` upload from the workspace or Discord).
2. Study preferences.
3. Effort estimates per deadline (deterministic, owner can override).
4. The new scheduler.
5. Plan storage with stable block identities.
6. Chat and workspace plan card with week timeline.
7. One T2 approval → `.ics` with stable UIDs.
8. Done / Skip per block.
9. Re-plan offer on change.
10. Daily-digest line "Today's study".

**Not in v1 (later):**
- Writing directly to Google / Outlook calendars through their APIs. That is a new outbound tier and needs its own owner decision, as T2S did.
- Drag-to-move blocks.
- Model-estimated effort.
- Lecture-transcript input.
- Group or shared plans.

## 4. Data model (`store/schema.py`)

New tables go in the `CREATE TABLE` script. New columns on existing tables go in `MIGRATIONS`.

```sql
-- The owner's own class timetable (an .ics he uploaded). One row; replaced on re-upload.
CREATE TABLE IF NOT EXISTS timetable (
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  ics         BLOB NOT NULL,              -- raw bytes, max 512 KB
  sha256      TEXT NOT NULL,
  event_count INTEGER NOT NULL,
  uploaded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS study_plan (
  id            INTEGER PRIMARY KEY,
  horizon_start TEXT NOT NULL,            -- ISO, local tz
  horizon_end   TEXT NOT NULL,
  inputs_hash   TEXT NOT NULL,            -- sha256 of the canonical scheduler inputs (§6.5)
  status        TEXT NOT NULL DEFAULT 'proposed'
                CHECK (status IN ('proposed','approved','superseded')),
  action_id     INTEGER REFERENCES action(id),   -- the T2 approval that exported it
  created_at    TEXT NOT NULL,
  approved_at   TEXT
);

CREATE TABLE IF NOT EXISTS study_block (
  id         INTEGER PRIMARY KEY,
  plan_id    INTEGER NOT NULL REFERENCES study_plan(id),
  item_id    INTEGER NOT NULL REFERENCES item(id),
  seq        INTEGER NOT NULL,            -- 1..n within this item
  uid        TEXT NOT NULL,               -- 'study-{item_id}-{seq}@campus-secretary.local' (stable across plans)
  ics_sequence INTEGER NOT NULL DEFAULT 0,-- bumped each time an approved block with this uid changes
  start_at   TEXT NOT NULL,
  end_at     TEXT NOT NULL,
  status     TEXT NOT NULL DEFAULT 'planned'
             CHECK (status IN ('planned','done','skipped','stale','cancelled')),
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_block_plan ON study_block(plan_id);
CREATE INDEX IF NOT EXISTS ix_block_item ON study_block(item_id, status);
```

`MIGRATIONS` additions:
- `("item", "effort_hours", "REAL")`: the owner's override; `NULL` means use the estimate.
- `("item", "plan_stale_at", "TEXT")`: set when the item's due date moves or it is marked done while an approved block exists.

All SQL goes in `store/repo.py`, as for every other table.

## 5. Preferences (`secretary/prefs.py`)

Add a `StudyPrefs` dataclass stored as JSON under the `setting` key `study_prefs`, following the `Interests` / `Routine` pattern:

| Field | Default | Meaning |
|---|---|---|
| `window_start` / `window_end` | `09:00` / `22:00` | Earliest and latest study time each day |
| `study_days` | `mon-sun` | Parsed with the existing `parse_days` |
| `max_hours_per_day` | `4.0` | Cap on study blocks per day (classes don't count) |
| `block_minutes` | `90` | Normal block length; allowed 30–180 in steps of 30 |
| `min_block_minutes` | `30` | The last piece of an item may be shorter |
| `gap_minutes` | `15` | Free time kept around classes and between blocks |
| `prefer` | `afternoon` | `morning` / `afternoon` / `evening`: tie-break order for start times |
| `finish_buffer_hours` | `12` | Finish this long before the deadline (exams: see §6.2) |
| `skip_public_holidays` | `false` | If true, no study on HK public holidays (`deadlines.is_hk_public_holiday`) |

Changed from chat (`update_preferences` gains study fields, e.g. "don't plan after 9pm", 「星期日唔好排」), from the Settings view, and from Discord `/studyprefs`. Validate everything. Reject `window_end <= window_start` and a window shorter than one block.

## 6. Scheduler (new module `secretary/pipeline/study_plan.py`)

This is pure functions with no DB, no clock and no model, so it can be tested in isolation. `plan.py` keeps `parse_timetable_ics`, `detect_crunch_clusters` and the old functions, so `/plan` keeps working until it is switched over (§9).

### 6.1 Inputs

```python
@dataclass(frozen=True)
class Task:
    item_id: int
    title: str            # untrusted text: display and .ics only, never logic
    course: str | None
    type: str             # item.type, only 'deadline' and 'event' with an exam-like title are planned
    due_at: datetime      # tz-aware
    time_known: bool
    weight: str | None    # e.g. "30%"
    effort_hours: float   # already resolved: override, else estimate (§6.2)
    done_hours: float     # hours of this item's blocks already marked done

def build_plan(tasks: list[Task], *, now: datetime, horizon_end: datetime,
               busy: list[tuple[datetime, datetime]], prefs: StudyPrefs,
               locked: list[Block] = ()) -> PlanResult
```

- `busy` = timetable slots + the owner's other fixed blocks.
- `locked` = approved, not-stale blocks the scheduler must keep where they are.

### 6.2 Effort estimate (`estimate_effort(title, type, weight) -> float`)

Deterministic keyword table, checked in this order on the lower-cased title (English and Chinese):

| Match | Hours |
|---|---|
| final exam, 期末考 | 10 |
| midterm, mid-term, 中期考, test, 測驗 | 6 |
| lab report, 實驗報告 | 4 |
| project, report, essay, proposal, thesis, 報告, 論文 | 6 |
| presentation, 簡報, pre | 3 |
| assignment, homework, problem set, 功課, 作業 | 3 |
| quiz, 小測 | 1.5 |
| reading, 閱讀 | 1 |
| (no match) | 2 |

Weight adjustment: if `weight` parses as a percentage `p`, multiply by `clamp(0.5 + p/40, 0.75, 2.0)`. For example, 10% → ×0.75, 20% → ×1.0, 40% → ×1.5, 60%+ → ×2.0. Round to the nearest 0.5 h, minimum 0.5 h.

The owner's override (`item.effort_hours`) always wins. Set it from chat ("ABCT lab report needs 8 hours", 「呢份功課要 5 個鐘」), from the card's stepper, or with Discord `/effort`.

Exams (the first two rows): `finish_buffer_hours` is replaced by "finish by 22:00 the day before". Blocks are spread over at least 3 different days when the window allows.

`remaining = max(effort_hours − done_hours, 0)`. Items with `remaining == 0` are skipped.

### 6.3 Free time

At 30-minute granularity, for each day from `now` (rounded up to the next :00/:30) to `horizon_end`:
1. Start with the study window on study days.
2. Remove `busy` slots, each padded by `gap_minutes`.
3. Remove `locked` blocks, padded by `gap_minutes`.
4. Remove holidays if `skip_public_holidays`.
5. Each day's capacity is `max_hours_per_day` minus the locked hours already on it.

### 6.4 Placement (earliest deadline first, spread backwards)

```
sort tasks by (due_at, -remaining, item_id)              # stable
for task in tasks:
    latest_end = due_at - finish_buffer  (exam rule from §6.2)
    pieces = split(remaining, block_minutes, min_block_minutes)   # e.g. 4h, 90m -> 90, 90, 60
    days = study days in [now, latest_end], newest first
    spread: place at most ceil(len(pieces) / len(days)) pieces per day for this task,
            and at most 2 pieces per task per day
    for each piece, walk days from latest backwards; within a day try start times ordered by
        `prefer` (afternoon: 14:00 → 22:00 then 13:30 → 09:00; morning: earliest first;
        evening: latest first) and take the first slot that fits free time and day capacity
    when no slot fits within the per-day spread limit, retry the piece once with the limit lifted
    pieces that still fit nowhere -> shortfall
    mark placed slots as used before the next task
```

Working backwards from the deadline leaves early days free for tasks due sooner. Because tasks are sorted by deadline, those sooner tasks have already taken their slots.

### 6.5 Output

```python
@dataclass(frozen=True)
class Block:
    item_id: int; seq: int; start: datetime; end: datetime

@dataclass(frozen=True)
class PlanResult:
    blocks: list[Block]                      # sorted by start
    shortfalls: list[tuple[int, float]]      # (item_id, hours that did not fit)
    day_load: dict[date, float]              # planned study hours per day
    clusters: list[dict]                     # reuse plan.detect_crunch_clusters
    inputs_hash: str                         # sha256 of canonical JSON of every input above
```

`inputs_hash` covers the tasks (id, due_at, remaining), the busy slots, the locked blocks, the prefs and `now` rounded to the 30-minute step. It is how approval detects a stale plan (§7).

**Determinism rule:** the same inputs give byte-identical output. No `set` iteration order, no randomness, no wall clock.

## 7. Approval and export (T2)

New `action_type="export_study_plan"`. It is T2, the same tier as `export_calendar`.

1. **Propose (T0).** `plan_study` builds the plan, stores `study_plan` (status `proposed`) and its `study_block` rows, and returns the plan card (§8). Nothing is exported yet.
2. **Ask to approve.** The card's **Add to calendar** button (or the chat words "add it" / 「加入日曆」) calls the broker's `propose` with:
   - `target = "study_plan:{id}"`
   - `arguments = {"plan_id", "inputs_hash", "blocks": [[uid, start_iso, end_iso, summary], ...], "cancel_uids": [...]}`
   - a `diff_summary` such as "Adds 7 study blocks (10.5 h) and removes 2 old blocks".
3. **Execute** (`_execute_t2_sync`). This runs only after `verify_and_consume`. Then:
   - Recompute `inputs_hash` from the current DB. If it differs from the signed one (a deadline moved, an item was done, the timetable changed), **refuse** with "Your plan is out of date. Here is a new one." and propose afresh. This mirrors the scout `bound_url` re-check.
   - Mark the plan `approved` and any earlier approved plan `superseded`. Write `action` and `audit_chain` rows (tier T2).
   - Return the `.ics` for download.
4. **The `.ics` file** (rewrite `export_study_blocks_ics`, keeping the function name and adding parameters):
   - `UID` = the block's stable `uid`.
   - `SEQUENCE` = `ics_sequence`, bumped when an approved uid's time changes.
   - `DTSTAMP` = approval time.
   - `SUMMARY` = `Study: [COURSE] title`.
   - `DESCRIPTION` = "Planned by Campus Secretary for the deadline on {due}. Block {seq} of {n}". It must contain **no** `evidence_quote` or mail text.
   - Text escaped per RFC 5545 §3.3.11 (`\\`, `\;`, `\,`, `\n`), lines folded at 75 octets, CRLF line endings.
   - Removed or done blocks are included as `STATUS:CANCELLED` with a bumped `SEQUENCE`, so calendar apps delete them.
   - Each block gets a `VALARM` 10 minutes before (`ACTION:DISPLAY`).
   - The deadline itself is **not** in this file. Use `export_calendar` for that, so the two don't double up.

## 8. Interfaces

**Chat / workspace plan card** (`render_plan_card`, new payload; the old markdown stays as a fallback):
- A 7-day timeline (or 14), one column per day:
  - classes in grey;
  - study blocks coloured by course;
  - deadlines as red markers;
  - a daily load bar against `max_hours_per_day`.
- A list under it, per task: estimated hours (with a −/+ 0.5 h stepper that sets `item.effort_hours` and re-plans), placed hours, and a shortfall warning ("ABCT2326 lab report: 2 h don't fit before Fri 23:59. Free up time or raise the daily cap").
- Buttons: **Add to calendar** (T2), **Re-plan**, **Settings**.
- All titles go through `textContent` (existing rule). The workspace **Schedule** view shows the same timeline for the current approved plan, from a new `GET /api/study-plan` endpoint that returns the blocks, classes, deadlines and shortfalls.

**Timetable upload:** `POST /api/timetable` (workspace Settings, `.ics` only, max 512 KB, must parse to ≥ 1 event) and Discord `/timetable` (attachment). Both store to the `timetable` table and reply with "Saved N classes; next one: Mon 09:30 ABCT2326". Discord `/plan` uses the stored timetable when no attachment is given.

**Block check-off:**
- Workspace: click a block, then **Done** / **Skip**.
- Discord: the daily digest's "Today's study" lines carry Done / Skip buttons, reusing the `bot/buttons.py` pattern.
- Chat: "done studying for ABCT" marks today's block for that course.
- Effect: done hours count towards `done_hours`. Skipped hours return to `remaining` and flag the plan stale.

**Daily digest:** add "Today's study: 14:00–15:30 ABCT2326 lab report (1 of 3)". It comes from SQLite facts only, so it fits the briefing number check.

## 9. Re-planning

- **Triggers:**
  - `record_move_if_any` detects a move for an item with approved blocks;
  - an item is marked done;
  - a block is skipped;
  - the timetable is re-uploaded;
  - study prefs change.
- **What a trigger does:** sets `item.plan_stale_at` and the affected blocks to `stale`.
- **The offer:** the next digest, the Home briefing and a Discord DM (rate-limited, once per day) say "Your study plan changed: ABCT2326 lab report moved to Mon. Re-plan?" Re-plan proposes a new plan with the still-valid approved blocks passed as `locked`. It **never** exports by itself.
- **Switch-over:** switch Discord `/plan` and `cmd_export` to `study_plan.build_plan`, keeping their output format. Remove the old block code in `plan.py` once nothing calls it.

## 10. Safety checklist (reviewer must tick each)

- [ ] No model call decides a time, a duration or an item to include.
- [ ] Items with `suspicious = 1`, `status != 'active'` or `due_at IS NULL` are never planned.
- [ ] Untrusted titles reach the UI only through `textContent`, and reach the `.ics` only RFC-escaped. A title containing `\nBEGIN:VEVENT` must not create a second event (test it).
- [ ] The `.ics` contains no evidence quote, sender, link or mail body.
- [ ] Export happens only through a verified, single-use token whose `inputs_hash` still matches.
- [ ] `action` and `audit_chain` record every approval.
- [ ] Timetable upload: size limit, must parse, `SUMMARY` treated as untrusted display text, never sent to the model.
- [ ] Nothing in this feature makes a network call.

## 11. Tests (offline, `tests/test_study_plan.py` unless noted)

Scheduler:
1. Same inputs give an identical `PlanResult` and `inputs_hash` (run twice and compare).
2. No block overlaps a class (± gap), another block, or a locked block. No block falls outside the study window or on a non-study day.
3. No day exceeds `max_hours_per_day`.
4. Every block ends before `due_at − finish_buffer`. An exam finishes by 22:00 the day before.
5. A 4.5 h task with 90 min blocks becomes 3 blocks on 3 different days when there is room.
6. Not enough time produces a shortfall with the right hours, and never a block after the deadline.
7. An override (`effort_hours`) beats the estimate. `estimate_effort` matches the table, including Chinese keywords and the weight factor.
8. Earliest deadline first: when two tasks compete for one slot, the sooner deadline gets it.
9. DST-free HK timezone, but test a plan crossing midnight and a `now` at 23:50.

Approval and storage:

10. Approval succeeds and stores the plan as `approved` with action and audit rows.
11. Changing a deadline between propose and confirm causes refusal and a fresh proposal.
12. Re-export keeps UIDs, bumps `SEQUENCE` only for moved blocks, and marks removed blocks `STATUS:CANCELLED`.

`.ics` output:

13. RFC 5545 escaping and folding; injection titles (`;`, `,`, newline + `BEGIN:VEVENT`) give exactly the expected number of `VEVENT`s.
14. The file parses back with `parse_timetable_ics` (round trip) and with the `icalendar` library if it is installed (skip if not).

Interfaces and triggers:

15. Chat routing: "plan my week", 「幫我排溫書時間」 and "make me a study plan for ABCT" route to `plan_study`; "add it to my calendar" after a plan card proposes `export_study_plan`.
16. Re-plan trigger: a moved deadline makes the blocks stale and offers a re-plan once a day.
17. `/api/timetable` rejects oversized and non-`.ics` uploads.
18. Existing `tests/test_plan.py` and `tests/test_eligibility.py` still pass until §9 removes the old code (then update them).

Do not touch `eval/report.md`.

## 12. Acceptance (done when)

- On the simulated workstation DB (`scripts/seed_sim_workstation.py`) plus a sample timetable in `tests/fixtures/`, "plan my week" shows a timeline with zero overlaps, and the approved `.ics` imports into Google Calendar and Outlook as the right number of events.
- Re-importing after one deadline moves updates events instead of duplicating them. This is a **manual check**: record which apps were tested in `docs/HANDOFF.md`. Some calendar apps ignore `SEQUENCE` on file import; if so, document the behaviour rather than hiding it.
- The full offline suite passes, and the safety checklist (§10) is ticked in the PR.
- `README.md`, `AGENTS.md` and `CLAUDE.md` are updated in one line each, and `docs/HANDOFF.md` is updated.

## 13. Build order (one PR per step, each with its tests)

1. Schema + repo functions + `StudyPrefs`.
2. `study_plan.py`: `estimate_effort`, free time, `build_plan`. Pure, the most tests. **This is the core; review it closely.**
3. `.ics` rewrite (stable UIDs, escaping, cancel).
4. Timetable upload (API + Discord) and storage.
5. Chat: `plan_study` stores the plan, `export_study_plan` T2 action, stale-hash refusal.
6. Workspace plan card + Schedule view + `GET /api/study-plan`.
7. Check-off (workspace, Discord buttons, chat) + digest line.
8. Re-plan triggers + switch `/plan` and `cmd_export` over, then remove the old code.

## 14. Open questions for Bosco

1. Default study window 09:00–22:00 and 4 h a day: right for you?
2. Should exams get blocks on the exam morning too (a short review), or finish the night before as specified?
3. Is the `.ics` file enough for v1, or do you want direct Google Calendar writing next? That needs a new tier decision, like T2S did.

## 15. As built (11 Dec 2026)

**Open questions (§14), decided with the defaults until Bosco says otherwise:**
- Study window 09:00–22:00, 4 h a day.
- Exams finish by 22:00 the night before; there is no exam-morning block.
- The `.ics` file only; there is no direct calendar writing.

**Where the code differs from the draft above:**
- **Effort table order:** "lab report" is checked before "report"; with the draft's order, every lab report matched "report" (6 h).
- **Which items are planned:**
  - Deadlines due inside the horizon (default 7 days), plus events whose title looks like an exam.
  - Lectures, labs and tutorials get no study time.
  - A deadline far beyond the horizon is planned when it comes inside it, so a 10 h exam isn't crammed into this week.
- **Time grid:** 30 minutes. A 15-minute gap still blocks the whole 30-minute slot it touches.
- **Time-unknown deadlines:** treated as due at 00:00 that day. This is conservative: work finishes the day before.
- **Filling leftover time:** when a full block won't fit (e.g. under the daily cap), shorter pieces of at least `min_block_minutes` fill the rest before a shortfall is reported.
- **Approval-time check:** the stored `horizon_start` is reused when the inputs are recomputed. So approving a minute later, across a :00 or :30 boundary, does not count as a change, while any change to a deadline, effort, done block, timetable, setting or locked block does. The approval token's own 5-minute expiry still applies.
- **Discord:** `/plan` proposes and `/planexport plan:N` approves (the owner's own command is the T2 approval, as `/export` already was). The other commands are `/timetable`, `/studydone`, `/effort` and `/studyprefs`.
- **`/export`:** includes the approved plan's future blocks with their stable UIDs, and still includes stale ones because they are still in the calendar. It no longer exports unapproved suggested blocks.
- **Settings from chat:** a separate T1 intent `update_study_prefs`, parsed by `chat/study_commands.py`. The older `update_preferences` is unchanged.
- **Check-off by uid:** marking a block done also marks the same uid in older plans, so done hours are never counted twice.
- **The old code:** `plan.compute_workload_plan` stays for crunch clusters and clash lines. `plan.export_study_blocks_ics` has no callers in the app now, but tests still cover it; its titles are now RFC-escaped.

**Not verified yet:**
- Importing the file into real Google Calendar or Outlook, and whether a re-import updates events or duplicates them (§12). Some apps ignore `SEQUENCE` on file import.
- The Discord commands were tested through `commands.py` and the command tree, not against a live Discord server.
