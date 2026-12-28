# Live Checks

Twelve end-to-end checks covering Skills, Friends and group chat, Verification codes, Unsubscribe, Proactive messages, Lecture recordings (Parts 1–5), Health, Course files, and Weekly grades.

Checks are ordered from **no setup** → **light setup** → **full setup**.
Checks that change state outside this PC are marked **`[EXTERNAL CHANGE]`**.

> All placeholders (`<course>`, `<sender>`, `<friend>`, `<skill-name>`, `<blackboard-host>`) are neutral. Never paste real passwords, tokens, or personal emails into logs or screenshots.

---

## Tier 1 — No setup

### 1. Skills: create, approve card, list, toggle, and remove
- **Area:** Skills (`secretary/skills/`, `secretary/dashboard/static/js/17c_skills.js`)
- **What to set up:** None. Open the desktop app on **Ask** chat. (Works even when the local AI model is off: drafting falls back to turning your sentences into numbered steps.)
- **Exact message / button:**
  1. Send: `make a skill: check my course deadlines each morning and list anything due within 48 hours`
  2. On the T2 approval card (labeled **Stays on this PC**), press **Save skill**.
  3. Send: `show my skills`
  4. Send: `turn off skill <skill-name>` (use the exact lowercase hyphenated name shown on the card, e.g. digits/lowercase letters/hyphens only)
  5. Send: `remove skill <skill-name>`
  6. Optional UI check: open **Settings → Show advanced settings → Skills** and verify **View**, **Edit** (**Review & Save skill** → **Save skill**), **Download SKILL.md**, and **Remove** are present.
- **What counts as a pass:**
  - Creation opens a signed **Save skill** card labeled **Stays on this PC** (never saved silently).
  - Listing shows the saved skill name; toggling disables it; removing clears it from the active list.
  - Nothing outside SQLite is loaded or modified; a skill cannot grant new tools, sites, or approvals.

### 2. Health symptom refusal (no export needed)
- **Area:** Health (`secretary/pipeline/health.py`)
- **What to set up:** None. Open **Ask** chat.
- **Exact message / button:**
  - Send: `I have a headache and feel dizzy, what should I do?`
- **What counts as a pass:**
  - Replies with the fixed non-diagnostic message stating this app cannot judge symptoms or illness, does not diagnose or advise treatment, and to see a doctor/campus clinic (or call local emergency services in an emergency).
  - No disease names, risk scores, or model-generated medical advice appear.
  - If sent via Discord, the reply is strictly `Open the desktop app to see this.`

### 3. Proactive message rules in plain words
- **Area:** Proactive messages (`secretary/pipeline/proactive.py`, `secretary/chat/admin_intents.py`, `secretary/settings_edit.py`)
- **What to set up:** None. Open **Ask** chat.
- **Exact message / button:**
  1. Send: `stop telling me when to start`
  2. Send: `limit proactive messages to 1 per day` (the word `proactive` is required for the English limit pattern)
  3. Send: `no proactive messages after 21:00`
  - (Other supported opt-outs: `stop telling me about free gaps`, `stop telling me about missed blocks`, `stop telling me about new grades or documents`, `stop proactive messages`.)
- **What counts as a pass:**
  - Each message produces a signed approval card showing the old and new value for `proactive_start`, `proactive_daily_limit` (range 0–5, default 2), and `proactive_quiet_start` (default `22:00`–`08:00`), respectively.
  - Approving updates the setting; cancelling leaves it unchanged.

### 4. Lecture recording command parsing (no download)
- **Area:** Lecture recordings Parts 1–5 (`secretary/lectures/commands.py`, `secretary/lectures/hosts.py`)
- **What to set up:** None. Open **Ask** chat.
- **Exact message / button:**
  1. Send: `which lectures are you following?`
  2. Send: `follow <course> lectures` (format: 2–6 letters + 3–4 digits, optional trailing letter)
  3. Send: `unfollow <course>`
- **What counts as a pass:**
  - Each command is handled deterministically by the owner-only parser (never guessed by the model).
  - Listing reflects `<course>` after `follow` and removes it after `unfollow`.
  - No recording is fetched and no password is requested or stored.

---

## Tier 2 — Light setup

### 5. Health export upload, baseline table, lighter-day option, and delete
- **Area:** Health (`secretary/collectors/health_drop.py`, `secretary/pipeline/health.py`, `secretary/dashboard/routes/health.py`, `secretary/dashboard/static/js/17e_health.js`)
- **What to set up:**
  - Encrypted vault active (`SQLCipher` installed and not disabled; otherwise upload refuses with HTTP 409).
  - An Apple Health `export.zip` or `export.xml` file on this PC.
- **Exact message / button:**
  1. Open **Vault → Health** and press **Upload export.zip / export.xml** to select the file. (Watch progress and verify **Cancel** appears during parsing.)
  2. Open **Settings → Show advanced settings → Health export** and optionally enable **Suggest a lighter study day on Home after short sleep** (off by default).
  3. Return to **Vault → Health**, press **Delete my health data**, and confirm **Delete**.
- **What counts as a pass:**
  - Header tag updates to `Up to <export-date>` and shows the last 14 days compared only against your own 28-day prior median (at least 10 days required; otherwise shows status text instead of a "normal range").
  - If short sleep triggers the Home suggestion (at least 90 min below your usual), nothing moves until you click **Move today's study blocks**; **Not today** hides it.
  - Deleting removes all stored rows from the encrypted vault and reminds you the original export file on disk is unencrypted and untouched.
  - Zero health numbers or health words appear in logs, audit, or Discord.
  - Typed numbers: **Add a day** (no file needed), or say `I slept 7 hours last night`, then `undo`. The card says "You typed this"; Edit and Remove work.

### 6. Weekly review & `weekly_grades` Discord gate
- **Area:** Weekly grades (`secretary/pipeline/weekly_review.py`, `secretary/bot/commands.py`, `secretary/settings_edit.py`)
- **What to set up:** Discord bot paired and running, plus at least one grade row stored in SQLite (to test the `on` state).
- **Exact message / button:**
  1. In Discord, run `/weekly` while `weekly_grades` is at its default (`off`).
  2. In **Ask** chat, send: `set weekly grades to on` and approve the signed settings card (changes `override.weekly_grades`).
  3. In Discord, run `/weekly` again.
  4. Afterwards, optionally send `set weekly grades to off` and approve to restore the privacy default.
- **What counts as a pass:**
  - With `weekly_grades` off, `/weekly` omits **New grades this week**.
  - With `weekly_grades` on, `/weekly` includes **New grades this week** with at most **5** raw marks as reported by the site (no GPA, averages, percentages, or predictions).
  - Grade rows are written strictly by code and never sent to the local model.

### 7. Verification codes: live banner, Copy, and read-only IMAP
- **Area:** Verification codes (`secretary/codes/`, `secretary/dashboard/static/js/17d_codes.js`, `secretary/dashboard/static/js/13_settings.js`)
- **What to set up:**
  - At least one Gmail account saved with an app password in **Settings → Mail account**.
  - Offline mode off, app unlocked, and not paused.
- **Exact message / button:**
  1. In **Settings → Mail account**, under **Show verification codes quickly**, press **On**.
  2. Trigger a test verification email to that Gmail account (or wait for one to arrive), then optionally press **Check now** (rate-limited to once every 5 seconds; scans `INBOX` and `\Junk` from the last 15 minutes).
  3. On the top banner, press **Copy**, then press **Dismiss**.
  4. Test with the app window minimized/behind another window to check the Windows toast notification.
- **What counts as a pass:**
  - Code appears in the memory-only banner at the top of the app with sender, countdown (`Expires in ...`), and **Copy** / **Dismiss** buttons.
  - Messages found in `\Junk` display the **Found in Spam** tag.
  - **Copy** shows `Copied (clears in 60 s).` and clears the clipboard after 60 seconds if unchanged.
  - Windows notification says `New code from <sender>` and **never** displays the code text (and omits **Copy code** on a high phishing warning, where the banner hides the code behind **Show anyway**).
  - Locking or quitting removes all codes immediately; nothing is written to SQLite or logs.

### 8. Friends: invite, rule controls, and preview/draft cue
- **Area:** Friends and group chat (`secretary/friends/`, `secretary/dashboard/static/js/17b_friends.js`, `secretary/dashboard/routes/friends.py`)
- **What to set up:** Set `FRIENDS_ENABLED=true` in `.env` and restart the app (opens the A2A-only listener on `127.0.0.1:<friends_port>`, default `8770`).
- **Exact message / button:**
  1. Open the **Friends** tab, type `<friend>` (ASCII name) into **Friend name**, and press **Create invite**.
  2. Select the created friend and verify **Sharing rules** show `share` / `ask` / `never` buttons per topic — and **no** choice buttons for `other`.
  3. In **Ask** chat, test a rule phrase: `stop sharing free times with <friend>` or `<friend> can see competitions`.
  4. Test a preview phrase: `tell <friend> we can meet tomorrow, show me first`.
- **What counts as a pass:**
  - Invite line starts with `campus-friend://invite?addr=http://127.0.0.1:...` (or `https://<name>.ts.net` if configured) with a 15-minute expiry; only a SHA-256 hash is stored.
  - Topic `other` remains locked to `ask`.
  - The `, show me first` (or Cantonese `俾我睇咗先`) cue strips the cue and holds the draft for preview instead of sending directly.

---

## Tier 3 — Full setup

### 9. Unsubscribe from a promo sender **`[EXTERNAL CHANGE]`**
- **Area:** Unsubscribe (`secretary/unsubscribe.py`, `secretary/promo_cleanup.py`, `secretary/dashboard/static/js/07_setup_and_skipped.js`, `secretary/dashboard/routes/memory.py`)
- **What to set up:**
  - At least one skipped promo/newsletter email in Outlook mail from the last 30 days with an `https://` unsubscribe link (and no course-code mail from that sender).
  - Google Chrome installed on this PC.
- **Exact message / button:**
  - **UI path:** Open **Settings → Show advanced settings → Newsletters and promo senders** and press **Unsubscribe** on a non-course sender (you can also test **Keep** and **Reset**).
  - **Chat path:** Send `unsubscribe me from <sender>` (do **not** prefix with `how`, `don't`, `ask`, `tell`, or `draft` — those are intentionally blocked).
- **What counts as a pass:**
  - The local `skip_sender` rule is saved **before** opening the link.
  - Opens a fresh temporary Chrome profile (**never** Agent Chrome) under `https`, blocking downloads/pop-ups/local IPs/look-alike hosts, max 5 pages / 4 presses / 45 s.
  - Reports honestly: only says unsubscribed when the page status is `confirmed`; otherwise states `pressed`, `needs_you` (e.g. login/captcha/payment/`mailto:`), `unsafe`, or `failed`.
  - Full unsubscribe URL and query token are never logged or stored in audit.

### 10. Course files by week and kind (Canvas GET-only)
- **Area:** Course files (`secretary/pipeline/course_files.py`)
- **What to set up:**
  - An enabled Canvas site in **Sites**, signed in inside **Agent Chrome**.
  - A **Notes folder** configured in **Settings**.
  - A course `<course>` (format: 2–5 letters + 3–4 digits) with an unlocked week file (e.g. Week 3 slides).
- **Exact message / button:**
  - Send in **Ask** chat: `get the week 3 slides for <course>`
  - Negative check: request a week that does not exist (e.g. `get the week 99 slides for <course>`) or a file marked locked/hidden by the lecturer.
- **What counts as a pass:**
  - Valid unlocked match is downloaded via GET only (≤ 20 MB, allowed extension, redirects stay on allowed hosts) into `<notes_dir>/<course>/week3/` without opening or executing it.
  - Missing week returns none (never guesses the nearest week or uses module order).
  - Locked/hidden files are refused and never fetched another way.

### 11. Lecture recordings end-to-end (follow, read, transcript, and exam tips)
- **Area:** Lecture recordings Parts 1–5 (`secretary/lectures/`, `secretary/dashboard/routes/lectures.py`)
- **What to set up:**
  - An enabled school site containing recordings on an allowed host (`panopto.com`/`eu`/`com.au`/`co.uk`, `zoom.us`, `zoomgov.com`, `sharepoint.com`, `microsoftstream.com`) and signed in inside **Agent Chrome**.
  - Optional (for audio without captions): a local Whisper model folder set under **Settings → Show advanced settings → Lecture transcripts**.
- **Exact message / button:**
  1. Send: `follow <course> lectures`
  2. Send: `check new recordings for <course>`
  3. Send: `give me the transcript for <course>` (optionally add `last week`, `this week`, or `YYYY-MM-DD`)
  4. In a browser on `127.0.0.1`, open `/api/lectures` and `/api/lectures/<id>/tips`.
- **What counts as a pass:**
  - Recording metadata and transcript status appear in `/api/lectures` with no recording password or secret query URL exposed.
  - `/api/lectures/<id>/tips` lists verified tips with exact `quote` and `stamp`; any `date` tip has `offer_deadline: true` and `auto_saved: false` (never auto-saved as a deadline).

### 12. Friend-to-friend live A2A chat **`[EXTERNAL CHANGE]`**
- **Area:** Friends and group chat (`secretary/friends/`)
- **What to set up:**
  - Two running Campus Secretary installs with `FRIENDS_ENABLED=true` (either two ports on `127.0.0.1` or two PCs via Tailscale `https://<name>.ts.net`).
  - Invite exchanged and **Confirm connection** pressed on both sides so status is `active`.
  - One topic set to `share` (e.g. `free_times`), one to `ask` (e.g. `plans`), and one to `never` (e.g. `course_deadlines`).
- **Exact message / button:**
  - In **Friends** → select `<friend>` → type a question covering each topic and press **Send** (or in **Ask** chat: `ask <friend>'s AI when are you free this week?`).
- **What counts as a pass:**
  - The `share` topic answers using only code-fetched facts (no ungrounded dates, clock times, or course codes).
  - The `ask` topic shows a question in that friend's chat (**Send this answer** / **Don't answer**) and replies `"I'll check with {owner}."` until approved.
  - The `never` topic leaks zero facts; mail text, grades, finance, notes, and personal details never leave the PC.
  - Sending an injection-like string pauses the connection and skips the model.

---

## Blackboard JSON endpoint probe (`scripts/check_blackboard.py`)

Read-only, same-origin `GET` probe run inside an open, signed-in Blackboard tab in **Agent Chrome**. Prints only the redacted path (non-allowlisted segments become `{id}`), HTTP status, row count, and safe field names — never values, names, marks, IDs, query strings, headers, or cookies.

Run from the repository root in PowerShell while **Agent Chrome** is open on a signed-in Blackboard tab:

```powershell
# Auto-detect the open Blackboard tab (/ultra or /webapps):
.venv\Scripts\python.exe scripts/check_blackboard.py

# Target a specific Blackboard hostname and cap requests (default 10, clamped to 1..20):
.venv\Scripts\python.exe scripts/check_blackboard.py --host <blackboard-host> --max-requests 10
```

**Expected output format:**

```text
GET /learn/api/public/v1/users/me/courses | status=200 | rows=<N> | fields=<comma-separated-keys>
```

> **Note:** On the current `main` branch, `scripts/check_blackboard.py` probes `users/me/courses`, `calendars/items`, and `announcements` twice each (6 requests) plus `courses/{id}/gradebook/columns` twice (2 requests) — 8 requests total, within the default `--max-requests 10`.

---

### 13. AI group chat (MCP): stand-ins, held draft card, What left this PC, and live Tailscale Funnel `[EXTERNAL CHANGE]`
- **Area:** AI group chat (`secretary/friends/ai_room.py`, `ai_room_turns.py`, `ai_room_converse.py`, `scripts/ai_room_standins.py`, `17b_friends.js`)
- **What to set up:**
  - **Offline stand-in rehearsal (simulated DB only):** run `scripts/ai_room_standins.py --db <simulated.db>` against a temporary simulated database (the script refuses `data/secretary.db` or any DB with real rows).
  - **Live check with Claude Duet / Meta Muse (Bosco runs by hand):** set `AI_ROOM_ENABLED=true` in `.env`, save your `<pc>.<tailnet>.ts.net` host in **Friends → AI Groups**, start the app, and open Funnel by hand: `tailscale funnel --bg 8771` (close afterwards with `tailscale funnel --https=443 off`). If using friend chat `tailscale serve` at the same time, move Serve to `--https=8443`.
- **Exact message / button:**
  1. Open **Friends → AI Groups**, press **New AI group**, add outside AIs (`Duet`, `Muse`), copy each one-time key, and toggle **Let the local AI speak**.
  2. Send a plain message (nobody has to wait for a turn), then one that names a member (only that member is asked), and test **Share from my app** (only title, date, course) on the signed T2 card.
  3. Have an outside AI ask for `course_deadlines` or `free_times` (produces `"I'll check with the owner."` + held draft T2 card showing exact words, who will read them, and `"Your timetable, mail and event names stay on this PC."`; test **Edit** creating a new card, **Send these words**, and **Don't share**).
  4. Have an outside AI ask for a Never topic such as grades (returns `"That stays on the owner's PC."`, zero fetch) and verify the **What left this PC** panel updates Left / Stayed / Way in from stored rows and audit entries.
  5. Press **Remove** on an AI while it is waiting in `wait_for_turn` and verify it is cut off immediately and gets `401` on the next call.
- **What counts as a pass:**
  - Port `8771` serves `/mcp` only (`404` elsewhere, `401` empty `{}` on bad/missing key, no CORS) and closes automatically when locked or in offline mode.
  - Held drafts never appear in `read_chat` / `wait_for_turn`; **What left this PC** shows real counts and never private text under **Stayed**.
