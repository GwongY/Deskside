# Privacy proof and trust controls: spec, 11 Dec 2026

Eight features. They make the privacy promise **checkable**, let the owner see and undo what the agent did,
and show exactly what leaves the PC. All of `CLAUDE.md` §3 still holds. Nothing here adds an outbound path,
a T3 executor, or lets mail, LMS, PDF or note text choose an action.

They are built in three independent work packages (A, B, C), which merge in that order.

## Shared rules (every package)

- Mail, LMS, PDF and note text is **untrusted**. The dashboard shows it with `textContent` only. Discord shows it
  with `messages.esc` / `natural.defang`. Models see it only through `wrap_untrusted`.
- No model writes any of these features' text. Every line, count and verdict comes from code over SQLite, files
  or the in-process network ledger.
- Every owner change is written with `repo.audit(...)`: ids and field names, never mail text or secret values.
- New tables are added to `SCHEMA` in `secretary/store/schema.py` as `CREATE TABLE IF NOT EXISTS`. New columns on
  existing tables go in `MIGRATIONS`. New campus tables are also added to `mydata._CAMPUS_TABLES`, so that export,
  restore and wipe cover them.
- Dashboard mutation endpoints use `Depends(guard_mutation)`. Every new endpoint refuses in public sandbox mode
  the way `/api/my-data` does.
- Every `subprocess` call passes `**NO_WINDOW`. Use the Write/Edit tools, never a shell heredoc, for code with
  backslashes.
- Tests are offline, use synthetic fixtures only, and never write `eval/report.md`. Run
  `.venv/bin/python -m pytest -q` (Linux) or `.venv\Scripts\python -m pytest` (Windows). The suite must stay green.
- Numbers shown to the owner are labelled `[Real]` (measured on this PC from real use) or `[Simulated]`
  (measured on the simulated fixture data).

---

## Package A: the network ledger, outbound guard and privacy report

### A1. Network ledger (`secretary/safety/egress.py`)

Python 3.12 audit hooks (`sys.addaudithook`) fire for **every** socket in the process, whichever library opened it
(httpx, aiohttp/discord.py, imaplib, websockets):

- `socket.getaddrinfo` gives `(host, port, family, type, proto)`. This is when the host *name* is known.
- `socket.connect` gives `(sock, address)`. This is when a connection is actually attempted.

Design:

1. `install(settings, *, process: str)` adds the hook **once per process** (module flag). It is called from the
   CLI entry points that run real work: `collect`, `bot`, `dashboard`, `eval`, `privacy-report`. It is **never**
   installed on import, so tests stay unaffected unless a test installs it on purpose. Audit hooks cannot be
   removed, so the hook's behaviour is controlled by module state (`_STATE`), and tests reset that state with a
   `reset_for_tests()` helper.
2. The hook must be tiny and must never raise, except in enforce mode (below). It must not touch SQLite, log
   through `logging`, or open sockets, because that would re-enter the hook. It appends to an in-memory buffer
   guarded by a `threading.Lock`.
3. Hostname for a connect: keep a thread-local "last host looked up" and a small bounded dict
   `ip -> host` filled from `getaddrinfo` results. The hook only sees the arguments, not the result, so also wrap
   by recording `(host, port)` at the `getaddrinfo` event and match the connect's port and thread. When no name
   is known, the IP string is the host.
4. **Classify** each attempt:
   - `loopback`: 127.0.0.0/8, ::1, `localhost`. This covers the model server, Chrome CDP on 9333, the dashboard and the
     Tauri backend.
   - `discord`: `discord.com`, `discord.gg`, `gateway.discord.gg`, `*.discord.gg`, `discordapp.com`,
     `*.discordapp.com`, `cdn.discordapp.com`, `*.discord.media`.
   - `gmail_imap`: `imap.gmail.com`.
   - `scout`: a host the owner approved this run. `live_scout` calls `egress.expect_host(host, minutes=2)` just
     before it fetches. The approval was signed, so the host is known.
   - `unix` / non-INET families (AF_UNIX, for example) are ignored, not recorded.
   - Anything else is `unexpected`.
5. **Enforce mode**: setting `EGRESS_ENFORCE: bool = True` (new `Settings` field, default **True**). In enforce
   mode the hook raises `PermissionError("egress blocked: <host>")` on `socket.connect` for `unexpected`
   destinations, and records `blocked=1`. `getaddrinfo` is never blocked, only recorded, so DNS lookups by
   libraries don't crash startup. Discord and Gmail are allowed only when configured: `discord` needs
   `discord_bot_token`, and `gmail_imap` needs `gmail_configured`. When not configured they count as
   `unexpected` and are blocked.
6. **Flush**: `egress.flush(conn, now)` writes the buffer into a new table and empties the buffer. It is called
   (a) at the end of each collect, (b) every 5 minutes by the dashboard and the bot (reuse an existing scheduler
   loop), and (c) at exit (`atexit`, best effort).
   ```sql
   CREATE TABLE IF NOT EXISTS egress_event (
     id INTEGER PRIMARY KEY, hour TEXT NOT NULL,      -- UTC hour bucket, e.g. 2026-12-11T09
     process TEXT NOT NULL, category TEXT NOT NULL, host TEXT NOT NULL, port INTEGER,
     attempts INTEGER NOT NULL, blocked INTEGER NOT NULL DEFAULT 0,
     UNIQUE(hour, process, category, host, port, blocked));
   ```
   Rows are aggregated, so a flush upserts with `attempts = attempts + ?`. Loopback rows are kept too, so the
   report can show "the model ran locally N times". Retention: 90 days, pruned in the existing retention step.
7. Unit tests drive the hook function directly with fake event tuples, so no real sockets are opened. One test
   opens a real `socket.socket().connect(("127.0.0.1", <port of a listening test socket>))` with the hook
   installed, to prove the audit event fires. Enforce mode blocks an unexpected IP like `203.0.113.5`
   (TEST-NET-3) without any packet leaving, because the hook raises before the connect.

### A2. Outbound guard (`secretary/safety/outbound.py`)

One function every outbound text path calls just before sending:

```python
def check_outbound(conn, vault, text: str, *, channel: str) -> OutboundVerdict
# channel: "discord" | "email" | "scout_url"
# OutboundVerdict(ok: bool, hits: list[str], kinds: list[str])  # hits are masked, e.g. "HKID A12***(*)"
```

It looks for:

1. **Personal details** from the vault table `personal_detail` (via `safety/personal_detail.py`): HKID, passport,
   bank account, phone and so on. Comparison ignores case, spaces and punctuation, and values shorter than 6
   characters are skipped. HKID / HK phone / card-number **shaped** strings are flagged even when not stored
   (reuse the existing patterns in `personal_detail.py`).
2. **Planted decoys** (the "canary"): on first run, `outbound.ensure_decoys(conn)` stores in `setting`
   (`privacy_decoys`) two random values: a fake student ID `DECOY-<8 hex>` and a fake email address
   `decoy-<8 hex>@invalid.example`. `pipeline/collect` adds **one** synthetic, hidden `raw_item` per database
   (`kind='decoy'`, never shown, never extracted, excluded from every list, count and export view by
   `kind != 'decoy'`). Its body contains both decoys, so they sit in exactly the place an attacker who tricks
   the agent into dumping stored mail would reach. Prefer an existing filter point (sources have a kind) over
   touching every query. Search for the queries that list `raw_item` and make sure each excludes it. Add a test
   asserting that the decoy never appears in `/api/home`, digest, timeline, my-data inventory or the export.
3. The per-call prompt canary pattern from `safety/untrusted.py` (`_CANARY_LEAK_RE`) and untrusted delimiters.

Verdict policy:

- `discord`: any hit means **block**. Send instead "I held back a message because it contained a personal
  detail. Open the desktop app to see it." Record `audit(event="outbound_blocked", detail={channel, kinds})`
  and an `egress`-style counter.
- `scout_url`: any hit means block (the fetch is refused, with an owner-facing line).
- `email` (T2S): a personal-detail hit is a **warning shown on the card**, not a block, because the owner may
  mean to send their own student ID. A decoy or canary hit **blocks**: those values can only be there through
  an attack.

**Choke points.**

- Discord: add `async def _send(target, text, **kw)` in `bot/discord_bot.py` that runs `check_outbound`, then
  `target.send(...)`. Do the same for interaction replies (`interaction.followup.send`,
  `interaction.response.send_message`). Replace every direct send with these helpers.
- Add `tests/test_outbound_chokepoints.py`, in the style of `tests/test_no_console_windows.py`: it greps
  `secretary/bot/` for `.send(` / `.send_message(` outside the helpers and fails if it finds any.
- Email: `chat/service.py` runs it when making the T2S card **and** again at Send.
- Scout: `pipeline/live_scout.py` runs it on the normalised URL before fetching.

### A3. Discord detail level

Discord is a cloud service: what the bot sends is stored on Discord's servers.

- Setting `DISCORD_DETAIL: Literal["full", "minimal"] = "full"`. It can also be changed in chat ("discord
  minimal" / "Discord 只講數字") and in dashboard Settings. It is stored in `setting` (`discord_detail`), which
  wins over the env value.
- In `minimal` mode, **proactive** DMs (digest, urgent alert, moved deadline, mail warning, weekly review,
  opportunity pushes) carry counts and no mail-derived text. Example: "3 deadlines in the next 48 hours, 1 new
  opportunity, 1 message warning. Open the desktop app to see them." Command replies that would show
  mail-derived text (titles, quotes, senders) answer "Open the desktop app" plus counts. Commands that show none
  (status, pause, routine, help) work as before.
- Implement in `bot/messages.py` as `build_minimal_*` functions plus one `detail_level(conn, settings)` helper.
  Don't fork every builder: wrap at the call sites that send proactive text, and for commands at the reply helper.
- Tests: digest in minimal mode contains no item title or sender from fixtures; the chat toggle sets the value
  and audits it.

### A4. Privacy report (`secretary/privacy_report.py`)

`build_privacy_report(conn, settings, *, now, run_selftest: bool) -> dict`. The same dict feeds the CLI
`secretary privacy-report [--selftest] [--days 7]`, `GET /api/privacy-report` (selftest only via
`POST /api/privacy-report/selftest`, guarded) and a dashboard card in the **Trust** view. Sections:

1. **Network ledger [Real]**, last N days from `egress_event`: attempts per category, the hosts in each, and
   blocked counts. The headline is "Unexpected destinations: 0", or the list. If the ledger has no rows, it says
   "No data yet: the ledger starts when the app runs" (never "0").
2. **Outbound paths**: a fixed, code-written table of every path data can leave by, each with whether it is on
   (from settings) and what it sends:
   - Discord (full/minimal, what each sends)
   - Gmail IMAP (read-only; the app password goes to Google; mail is fetched, nothing is sent)
   - Outlook send (T2S; off/drafts/send; one approved email at a time)
   - Link check (scout; the site sees your IP and the URL you approved)
   - Chrome collectors (the agent's Chrome profile talks to PolyU / Blackboard / Canvas itself; the Python app
     only talks to Chrome on 127.0.0.1)
   - Calendar / PDF / export files (downloaded to this PC; they leave only if you upload them somewhere)
   It also shows outbound-guard blocks in the period (`audit` `outbound_blocked`).
3. **Static checks**, each PASS/FAIL with a one-line reason:
   - LLM base URL is loopback (`llm.client.is_local`)
   - the dashboard binds to loopback
   - `static/index.html` loads no remote resource (scan for `src=`/`href=`/`url(`/`@import`/`fetch(` with
     `http(s)://`, allowing only same-origin paths)
   - `EGRESS_ENFORCE` is on
   - decoys are planted
   - the finance DB is encrypted (reuse the compliance check)
   - `notes_in_discord` is off
4. **Offline self-test [Simulated]** (`--selftest`): in-process, with enforce mode switched to **deny every
   non-loopback destination** (`egress.offline_scope()` context manager, which also blocks `getaddrinfo` for
   non-loopback names inside the scope), against a **temporary copy** of the simulated sandbox data
   (`tmp` dir; never the real DB). It runs a fixed list of feature probes:
   - build digest
   - study plan
   - phishing check on fixture mail
   - notes passage search on a fixture folder
   - my-data inventory and export
   - form analysis on a fixture PDF
   - deadline conflicts
   - one extract call **only if** the model answers on loopback (otherwise "model not running: skipped")
   - the injection test (`dashboard/test_attack.py`) on the temporary data
   Each probe reports `passed`, `connections attempted` (from a scoped ledger) and `blocked`. Headline: "9 of 9
   features worked with the network blocked; 0 connections attempted."
5. **Data at rest** (counts only, from `mydata.inventory`): what is stored, where, and the retention rule.

The report is also written as Markdown by the CLI to `data/privacy-report-<date>.md` (git-ignored like the
rest of `data/`). It is **never** written into `eval/`.

Tests: the report on an empty ledger says "No data yet"; an unexpected row shows up in the headline; the static
check fails on an `index.html` fixture containing `https://cdn.example.com/x.js`; the selftest passes offline
and reports zero attempts (the model probe is skipped).

### A5. Compliance tie-in

Add one check to `compliance.build_compliance_report`: "No unexpected network destinations in the last 7 days
[Real]" (PASS / FAIL / "no data yet" is not PASS).

---

## Package B: why, undo, uncertainty, and what the model saw

### B1. Which request caused it

- New table:
  ```sql
  CREATE TABLE IF NOT EXISTS request_log (
    id INTEGER PRIMARY KEY, ts TEXT NOT NULL,
    via TEXT NOT NULL CHECK (via IN ('chat','discord_dm','discord_command','dashboard','button')),
    text TEXT NOT NULL,          -- the owner's own words, cut to 120 characters; '' for buttons
    intent TEXT);
  ```
  It holds the owner's own words only, never mail text, and is purged after 30 days by the retention step.
- `UnifiedChatService` (`chat/service.py`) writes one row per owner message it routes and passes `request_id`
  into whatever it changes. Discord commands write `via='discord_command'` with `text='/<name>'`. Dashboard
  endpoints and buttons write `via='dashboard'` / `'button'` with an empty text.
- `repo.audit(...)` gets an optional `request_id: int | None` kwarg, stored as `detail.request_id`. Owner-change
  call sites pass it.
- `timeline.py`: owner lines with a `request_id` end with "— you said “…” (chat)" or "(Discord /done)".
  `text` keeps the raw words (dashboard textContent); `safe` escapes them.

### B2. Undo

- New table:
  ```sql
  CREATE TABLE IF NOT EXISTS undo_entry (
    id INTEGER PRIMARY KEY, ts TEXT NOT NULL, kind TEXT NOT NULL, audit_id INTEGER,
    before_json TEXT NOT NULL,   -- the exact state to put back
    after_json TEXT NOT NULL,    -- the state the change left; undo refuses if the row no longer matches
    undone_at TEXT);
  ```
- Undoable kinds and what each stores:
  - `item_done`: item id, previous status
  - `item_snooze`: item id, previous `snoozed_until`
  - `conflict_resolve`: kept id, superseded id, their previous statuses
  - `fix_date`: item id, previous `due_at`/`time_known`
  - `sender_mute`: sender
  - `prefs_change`: keep/skip lists and routine, the previous JSON
  - `profile_edit`: field and previous value; the old value lives only in this table and is never in audit
  - `mail_warning_dismiss`: raw_item id
  - `effort`: item id, previous `effort_hours`
  - `study_block_status`: block id, previous status
- `secretary/undo.py`: `record(conn, kind, before, after, *, audit_id, now)` and
  `undo(conn, undo_id, *, now) -> UndoResult`. Undo:
  - only within 7 days
  - only if not already undone
  - only if the current state still equals `after_json`; otherwise refuse with "This changed again since; undo
    the later change first"
  - writes the before-state back
  - audits `undo` with `{undo_id, kind}` and records its own `request_id`
- Wire `record` into the call sites of each kind above. Agent actions and T2/T2S exports are **not** undoable;
  the timeline says why: "Can't be undone: the file was given to you" / "the email was sent".
- API: `/api/timeline` lines include `undo_id` when undoable. `POST /api/timeline/undo/{undo_id}` is guarded.
  Chat: "undo that" / "undo the last change" / "還原" undoes the newest undoable entry from the last 10 minutes.
  This is T1, and the reply names what was undone. Add an intent following `docs/NATURAL_LANGUAGE_SPEC.md`.
- Dashboard "What I did": an "Undo" button on undoable lines.

### B3. Uncertainty mode

`pipeline/uncertainty.py`: `assess(conn, item_id) -> Uncertainty(level: 'sure'|'check', reasons: list[str])`.
Code only, no model. Reasons, each a fixed plain sentence:

- date worked out from words like "next Friday", not written as a date (the evidence quote has no explicit date:
  reuse `extract._date_explicitly_in_text`)
- no time given, so the agent assumed end of day (`time_known = 0`)
- only source is a low-authority sender (`deadlines.classify_source_authority` below "department")
- model confidence below 0.7
- sources disagree (`deadlines.find_conflicts` non-empty)
- the message it came from has a medium/high warning (`mail_warning`)
- date is moved but the moving source is lower authority than the original

Surfaces:

- Home / Schedule rows get a "Check this" badge with the reasons on hover/expand.
- The digest marks those lines with "(check)" and adds at the bottom: "Lines marked (check) are guesses: say
  'why' to see the source."
- In chat, when the owner asks about a 'check' item, the reply opens with "I'm not sure about this one:
  <reasons>. Please check the source:" and then the provenance (U1).
- `/api/items/{id}/provenance` includes `uncertainty`.

Tests cover each reason.

### B4. What the model saw

- Refactor `pipeline/extract.py` and `pipeline/triage.py` so prompt building is a pure function
  (`build_extract_messages(text, source, received, now, tz, chunk_tokens) -> list[(system, user)]`,
  `build_triage_messages(...)`). The live path must call the same function. **No behaviour change**: the existing
  extract and triage tests must pass unchanged.
- `GET /api/items/{id}/model-input`: rebuild the messages from the stored `raw_item` body and return
  `{system, user_parts, note}`. The note says: "Rebuilt now with the same code the agent used. The random tag
  and canary differ on every call. The model never saw your vault, contacts or other mail." If the body was
  cleared by retention, it returns `{available: false, reason: "The message body was removed by the 30-day
  rule."}`. Refuse in public mode, and refuse for `kind='decoy'`.
- Form fill already sends field labels only: `GET /api/forms/model-input` is not needed. Instead, the form card
  states "The model saw only these field labels: …".
- Dashboard: an item's provenance panel gets a "What the model saw" expander (textContent, monospace,
  scrollable).

---

## Package C: outbound preview and restore

### C1. "Leaves this device" on every approval card

- `secretary/safety/outbound_preview.py`: `preview(kind, args, settings) -> dict`:
  - `destination`: a plain sentence
  - `leaves_device`: bool
  - `fields`: list of {label, value}, where value is exactly what goes out (for email, the whole
    From/To/Cc/subject/body)
  - `stays`: a sentence about what does not leave
  - `warnings`: filled in by package A's `check_outbound` after merge; leave the key, empty list for now
- Per kind:
  - `export_ics` / `export_study_plan`: "Downloaded to this PC. It leaves only if you import it into a cloud
    calendar (Google/Outlook)." `fields`: event titles and times in the file.
  - `send_email` (T2S): "Sent from <account> through Outlook to <to/cc>." `fields`: everything signed.
  - `draft_email` / `stage_draft`: "Nothing is sent; text for you to copy."
  - `scout_url`: "This PC fetches <normalised URL>. That site sees your IP address and this URL, nothing else."
  - `fill_form`: "A new PDF is downloaded to this PC; it is not stored by the app." `fields`: masked values as on
    the card today.
  - `forget_data` / `export_my_data`: stays on the PC.
- Every T2/T2S card from `chat/service.py` and the Discord Approve view (text) includes it. The dashboard
  renders a "Leaves this device" box (or "Stays on this PC"), with textContent only. The preview is built from
  the same signed arguments, so it cannot differ from what is executed; add a test that the preview fields
  equal the token's signed args for email and scout.

### C2. Restore from an export

- `mydata.plan_restore(conn, file_bytes) -> RestorePlan` accepts the JSON or the zip from `export_bytes`.
  It validates:
  - `format == "campus-secretary-my-data"` and `version == 1`
  - size ≤ 200 MB
  - zip has exactly one `.json` member, no path tricks, uncompressed ≤ 500 MB
  - tables only from `_CAMPUS_TABLES` / `_VAULT_TABLES`
  - columns only those that exist now (`PRAGMA table_info`); unknown columns are dropped and listed
  It returns counts per table and the file's sha256.
- Restore works only into a campus DB with **no** `item`/`raw_item` rows (a fresh install or just after a wipe).
  Otherwise it refuses: "Restore works on a fresh start. Export your current data, then use Delete everything,
  then restore."
- `mydata.execute_restore(conn, vault, file_bytes, *, expected_sha256, now)`:
  - re-validates and checks the sha256
  - inserts in foreign-key order inside one transaction (ids kept)
  - base64 `{"base64": ...}` values go back to bytes
  - vault personal details go through `finance_db` setters
  - vault `evidence_quote` is re-sealed with this PC's key
  - notes index entries are **not** restored (rebuilt from the folder)
  - audit `my_data_restore` with counts; audit chain row
- API: `POST /api/my-data/restore/preview` (multipart upload; returns plan and a signed single-use token over
  sha256, via `safety/approval_token.py`) and `POST /api/my-data/restore` (token and file again). Both are
  guarded and refuse in public mode. Dashboard My data: a "Restore from a file" button, then the counts card,
  then Approve.
- CLI: `secretary restore FILE` prints the plan and asks for typed `RESTORE`.
- Tests: export → wipe → restore round-trip gives equal row counts and equal item rows; restore into a
  non-empty DB refuses; tampered file (sha mismatch) refuses; zip with `../x.json` refuses; unknown table
  ignored and reported.

---

## Docs to update after all three merge

`README.md` (privacy report, Discord minimal, restore), `AGENTS.md`, `docs/ARCHITECTURE.md`, `docs/HANDOFF.md`
(state, untested-on-Windows list) and a short entry in `CLAUDE.md`.
