# Deskside

**Continuing this work? Start with [the handoff of 29 Dec 2026](docs/HANDOFF_2026-12-29.md).**

A local-first personal desktop AI agent for everyday people in Hong Kong (Student, Working, Parent/Family, Retired, or Other — chosen on first launch or anytime in chat, with an English / 繁體中文 UI switch and an independent **Study tools** toggle for part-time learners). It reads mail, WhatsApp Web, and web portals read-only (Outlook, Gmail IMAP, WhatsApp Web, everyday portals, and for students Canvas, Blackboard, Moodle, or any Hong Kong university portal), extracts deadlines, bills, appointments, and scam warnings (including pasted messages, disguised Windows command payloads, and local screenshot OCR checks) with a small local LLM (Nanbeige 4.3 3B), runs background Windows computer use and local Cantonese/English voice (`Qwen3-ASR 0.6B`, plus an optional loopback local neural TTS hook), stores everything in SQLite (with optional int8 hybrid notes search), and sends optional Discord digests and alerts. Every extracted item must carry a verbatim evidence quote from the source text, and untrusted page text is treated as data, never as instructions.

## Easy Install (Windows & macOS)

Download the latest installer from **[GitHub Releases](https://github.com/GwongY/Deskside/releases/latest)** — no Python, Rust, or administrator rights required. On first launch, the built-in setup guide downloads the local AI model (about 4.0 GB with an NVIDIA GPU, 3.3 GB otherwise).

- **Windows (x64) — 3 steps:**
  1. Download and run `Deskside_*_x64-setup.exe` (installs per-user; no admin rights needed).
  2. This student preview build is unsigned: if SmartScreen shows *"Windows protected your PC"*, click **More info → Run anyway**.
  3. Open **Deskside** from the Start menu or desktop shortcut and follow the setup guide.
- **macOS (Apple Silicon) — 3 steps:**
  1. Download `Deskside_*_aarch64.dmg` and drag **Deskside** into **Applications**.
  2. This preview build is unsigned/unnotarised: **right-click Deskside → Open** on first launch (or allow it in *System Settings → Privacy & Security*), or run `xattr -cr /Applications/Deskside.app && open /Applications/Deskside.app`.
  3. Follow the setup guide inside the app.
- **Try in browser (zero install, simulated data):** https://gwongy.github.io/Deskside/

## Computer use on Windows

With **Turn on talking** enabled in Settings, the assistant can work in an ordinary app you name.
It tries background input first, checks window focus and `(index, name)` control identity before acting,
blackouts password fields in memory before any vision fallback, releases all modifier keys on `Esc`×2
or physical user input, and stops with a click-through highlight cue before T3 actions (Pay, Transfer,
Submit, Sign in). In a listed AI chat, only your own words qualify for automatic sending. If a send
cannot be confirmed, check the app before retrying. See `docs/FIVE_REPO_UPGRADES_SPEC.md` and `docs/SKILL.md`.

For offline checks, run `python -m eval.cu_harness` in the project environment. It uses a simulated
window and model. See the [review and Windows checks](docs/HANDOFF_2026-12-29.md#computer-use-review).

## Setup (Windows, uv)

```bash
uv venv .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev,vault]"   # vault = SQLCipher for finance.db
cp .env.example .env     # Git Bash; then edit .env (never commit it)
```

PowerShell / cmd equivalents for the copy step:

```powershell
Copy-Item .env.example .env     # PowerShell
copy .env.example .env          # cmd
```

All commands below call the venv's Python directly, so they work in a plain Windows shell
without activating the venv. Forward slashes work in PowerShell and Git Bash; in cmd use
`.venv\Scripts\python`.

Keys in `.env` (see `.env.example` for defaults):

| Key | Meaning |
| --- | --- |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_TIMEOUT_S` | llama-server's OpenAI-compatible endpoint and exact model id (`curl http://127.0.0.1:8080/v1/models`) |
| `LLM_CONTEXT_TOKENS` | the context the model is loaded with (16384); long mail is split into chunks that fit |
| `LLM_REASONING_EFFORT` | `none` turns off hidden thinking on reasoning models |
| `LLM_TRIAGE`, `LLM_DIGEST_SUMMARY` | model triage of mail the rules kept, and the digest's opening line (both on) |
| `DB_PATH`, `DATA_LABEL` | SQLite file and its label (`real` or `simulated`) |
| `TIMEZONE`, `DIGEST_TIME` (07:30), `DIGEST_WEEKDAYS_ONLY` (true), `COLLECT_INTERVAL_MIN` | schedule: the digest goes out on weekday mornings and lists the next 14 days; `/week` shows 7 |
| `DISCORD_BOT_TOKEN` | **secret** bot token |
| `DISCORD_OWNER_ID` | your numeric Discord user id; until set, every command is refused and DMs are off |
| `FIXTURE_PAGES_DIR` | folder of simulated pages (leave empty for real use) |
| `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD` | only if you read mail through Gmail forwarding instead of Outlook on the web; the app password is **secret** |
| `GMAIL_QUERY`, `GMAIL_MAX_MESSAGES` | which mail to read (Gmail search syntax) and how many per run |
| `EMAIL_SEND_MODE` | `off` (default: text drafts only), `drafts` (approved mail goes to Outlook Drafts) or `send` |
| `OUTLOOK_SEND_ACCOUNT`, `EMAIL_SEND_MAX_PER_DAY` | the classic-Outlook account to send from (your school address) and the daily limit (5) |
| `NOTES_DIR` | folder of your own `.md`, `.txt` and `.pdf` notes to search (FTS5 + optional local int8 hybrid search). The agent only reads it. Empty = notes search off |
| `NOTES_IN_DISCORD` | `false` (default): a notes question in Discord gets "open the desktop app". `true`: Discord shows the file name and location only, never a snippet or an answer |
| `VOICE_TTS_URL`, `VOICE_TTS_MODEL` | optional loopback-only (`127.0.0.1`) OpenAI-compatible local TTS server (e.g. Qwen3-TTS HK Cantonese or CosyVoice3); falls back automatically to Windows SAPI when empty or offline |

## Agent Chrome (Canvas, Blackboard, Moodle)

```powershell
.venv\Scripts\python -m secretary chrome              # start the agent Chrome (does nothing if already open)
.venv\Scripts\python -m secretary chrome --autostart  # also start it when you sign in to Windows
.venv\Scripts\python -m secretary chrome --remove-autostart
```

It stays signed in the way everyday Chrome does: it always opens the same profile folder
(`CHROME_PROFILE_DIR`, default `chrome-profile/`, git-ignored) and restores the last session, which
brings back the session cookies Canvas and Blackboard use. Chrome encrypts those cookies on your PC.
The first time, sign in yourself and choose **Yes** at Microsoft's "Stay signed in?". The agent never
sees, stores or types a password. If Chrome is not in the usual place, set `CHROME_PATH` in `.env`.
A site can still end a session on its own schedule; the bot then DMs you to sign in again.

No command needed: Settings → **Agent Chrome** has **Start Agent Chrome**, shows whether it is connected, and
which of your sites look signed in, with **Open to sign in**. If an Agent Chrome window was already open
without the agent connection (Chrome then hands the new start over to it and quits, so port 9333 never opens),
the page says so and **Close and restart** closes only the Agent Chrome profile's windows and starts it again.

## Mail: Outlook on the web (main way)

Settings → **Mail account** → **Use Outlook** adds your school Outlook as a site. Press **Open Outlook to sign
in**, sign in yourself in the Agent Chrome window (the agent never types a password), and the next check reads
your inbox there: it opens each message (up to 30, or the site's page budget) and sends it through the same
sorting, extraction and warning checks as any mail. Only Outlook's own read requests are let through
(FindItem, FindConversation, GetItem, GetConversationItems, FindFolder, GetFolder); sending, deleting, moving,
flagging and mark-as-read are blocked before they leave the browser. Checked live on 21 Dec 2026.

## Mail: Gmail forwarding (fallback)

If your school forwards mail to a Gmail, the app can read that Gmail instead (Settings → Mail account →
**Or read through Gmail forwarding**).

Mail is read over IMAP, read-only: nothing is marked read, moved or deleted, and it goes
straight from Google to this PC (then only to the local model).

1. Google Account -> Security -> turn on 2-Step Verification.
2. Open https://myaccount.google.com/apppasswords, create one named "Deskside", and copy
   the 16 letters into `.env` as `GMAIL_APP_PASSWORD` yourself. Set `GMAIL_ADDRESS` too.
3. Run `.venv/Scripts/python -m secretary collect`. Local attachments (`.pdf`, `.docx`, `.ics`) are
   parsed locally, and long mails are split by `LLM_CONTEXT_TOKENS=16384` so nothing is truncated
   at legacy 4,096-token limits.

An app password can read all of that Gmail account, so keep `.env` private. To revoke it, delete it
on the same Google page.

## Tests

```bash
.venv/Scripts/python -m pytest          # offline; never touches Discord or the model
.venv/Scripts/python -m pytest -m live  # needs the model running at LLM_BASE_URL
```

## Running

**Installer:** `scripts/build_installer.py` builds a Windows setup .exe or a Mac .dmg (`desktop/README.md`).

**One click (Windows):** `.venv\Scripts\python scripts\open_app.py --shortcut` puts **Deskside** on the desktop. It starts the model, opens the app window (built once, see `desktop/README.md`) and stops the model again when you quit from the tray.

**In the background:** Settings, Reminders, **Work in the background** (or `.venv\Scripts\python -m secretary background --autostart`, then the same without `--autostart` to start it now) checks mail and sites every hour from Windows sign-in without loading the AI. The model is loaded only to read new messages, before the morning summary and once in the evening, and unloads after 15 idle minutes (`docs/BACKGROUND_SPEC.md`).

**First time:** the app opens a setup guide: one button downloads the AI (about 4.0 GB with an NVIDIA card, 3.3 GB otherwise; checked, resumable), then you choose your university and sign in yourself. Open it again from Settings, **Open the setup guide** (`docs/FIRST_START_SPEC.md`).

By hand: start the model first (see **The model** below), then use the commands.

```bash
.venv/Scripts/python -m secretary collect                          # fetch pages, extract, store
.venv/Scripts/python -m secretary --now 2026-11-25T09:00+08:00 digest   # print the digest as of a given time
.venv/Scripts/python -m secretary bot                              # run the Discord bot (collect + digest loops)
.venv/Scripts/python -m secretary status --plain                   # concise key=value status (model, Chrome, egress, approvals, notes; zero secrets)
.venv/Scripts/python -m secretary doctor                           # verify the model, GPU VRAM, CDP 9333, .env, SQLite FTS5 & audit_chain
.venv/Scripts/python -m secretary dashboard                        # localhost-only workspace (dashboard + chat API) at http://127.0.0.1:8765/
.venv/Scripts/python -m secretary eval                             # measure every metric -> eval/report.md (~1-5 min)
.venv/Scripts/python -m secretary privacy-report --selftest        # network ledger, outbound paths, offline self-test -> data/privacy-report-<date>.md
.venv/Scripts/python -m secretary restore FILE                     # restore a My data export into a fresh start (type RESTORE)
.venv/Scripts/python -m eval.label_real_ui                         # 100% local web UI to label real mail -> eval/real_gold.jsonl
.venv/Scripts/python eval/compare_multi.py --only "Nanbeige4.3-3B Q4_K_M (Stock)" --no-prompt  # [Real] + [Simulated] -> eval/model_comparison_multi.md
.venv/Scripts/python eval/redteam_300.py                           # 360-case bilingual red-team suite [Simulated]
.venv/Scripts/python scripts/seed_sim_workstation.py               # fake demo DB + fake bank CSVs (data/sim_workstation.db)
.venv/Scripts/python -m uvicorn sandbox.hosted:app --port 8000     # public judge sandbox, simulated data only (see below)
```

### The model (Nanbeige4.3-3B)

One small model does everything: `Nanbeige4.3-3B-Q4_K_M.gguf` on llama.cpp (about 4.1 GB of VRAM, or 4.8 GB with its speed-up file, with an 8-bit KV
cache, ~100 tok/s), so an 8 GB graphics card is enough. It is only injection-safe behind the AgentGraph (stock
red-team ASR 42%, defended 0% [Simulated]). The setup guide downloads and sets it up. To use your own files, in Settings → **Model** set **Model server program** and **Model file** and press
**Start (base model)** or **Start with campus experts** (adds `--lora` for each expert file and
`--lora-init-without-apply`). The shortcut and the background reading start it the same way. By hand:

```powershell
C:\AI\llama.cpp\b13435\llama-server.exe -m C:\AI\models\Nanbeige4.3-3B-Q4_K_M.gguf --alias nanbeige4.3-3b-q4_k_m --host 127.0.0.1 --port 8080 --ctx-size 16384 --reasoning off -ngl 99 --parallel 1 --cache-type-k q8_0 --cache-type-v q8_0 -fa on
```

Benchmarks: `eval/model_comparison_multi.md`.

## Discord setup

1. Discord Developer Portal -> New Application.
2. Bot -> Reset Token; put the token in `.env` as `DISCORD_BOT_TOKEN`. No privileged intents are needed.
3. OAuth2 -> URL Generator: scopes `bot` and `applications.commands`, permission Send Messages.
   Open the URL and invite the bot to a private server you own.
4. In Discord: Settings -> Advanced -> Developer Mode on, right-click your name -> Copy User ID,
   and put it in `.env` as `DISCORD_OWNER_ID`.
5. Run `.venv/Scripts/python -m secretary bot`. Commands: `/today`, `/week`, `/digest`, `/done item_id`,
   `/pause`, `/resume`, `/status`, `/routine`, `/interests`, `/skipped`, `/opps`, `/opp`, `/interested`,
   `/plan`, `/planexport`, `/timetable`, `/studydone`, `/effort`, `/studyprefs`, `/profile`, `/portfolio`,
   `/snooze`, `/draft`, `/scout`, `/weekly`, `/search`, `/audit`, `/export`, `/sites`.
   You can just DM me in plain words, e.g. 'what's due this week', 'snooze the lab report till Friday',
   '每日摘要改做平日' (the same chat as the desktop Ask box; staged actions still need an Approve tap, and
   email is only sent from the desktop app).
   Only the owner id can use them; anyone else gets "Not authorised"
   and their numeric id is logged as a warning.

## Sites (which portals are read)

The collect reads the sites listed under **Settings, Sites** on the dashboard, in the agent Chrome
window where you signed in yourself. A new install has no sites: add your own by name and start address, pick a
preset (WhatsApp, Outlook, each Hong Kong university's learning site, PolyU eStudent), or say "add my HKU Moodle" in chat
(the app asks which school if you don't say; it never assumes one). The kind (canvas, moodle, blackboard,
brightspace, generic, outlook, whatsapp) is
guessed from the address and can be changed. Adding or switching off a site from that form needs no
approval card. **Edit** on a site changes its name, start address, kind, hosts, page budget, time limit
or on/off; a change that adds a host (allowed or sign-in) shows the signed approval card first, the
rest is saved at once and can be undone from What I did. **Grades** (Settings) lists what the Canvas
reader stored. In Discord, `/sites` lists them and `/sites action:off name:Blackboard` switches one off.
Sites can also be managed by chat (below, "Settings, logs and sites by chat").

The reader only reads: it opens pages and sends GET requests to the site's own hosts, and never signs
in, types, submits or uploads. Canvas sites are read through Canvas's own data endpoints with your
signed-in session (assignments, announcements, calendar, to-do list, unread inbox, grades); an
assignment you submitted on Canvas closes its deadline here. Moodle sites are read through Moodle's own
read methods (upcoming deadlines, calendar, enrolled courses, notifications; a fixed list of four, sent
as GET), or from the dashboard timeline and the upcoming-events page when the site does not answer them.
Blackboard uses the page reader. A `whatsapp` site (`web.whatsapp.com`, `secretary/collectors/portal/whatsapp_web.py`) reads recent chats strictly read-only in Agent Chrome (never sends messages or clicks links/attachments), extracts deadlines, bills, and appointments, masks OTPs, and runs the same scam and risky-attachment checks (including `.bat` files) as mail. A `generic` site (eStudent, library, hall portals) is read by the
portal reader below. A `brightspace` site is stored but not read yet. `secretary doctor` shows each
site's last result.

Each run stops at the site's **page budget** (requests per run, Canvas API and HTML pages together;
default 40) or **time limit** (default 90 s, checked before every request: a request already sent can
still run past it by up to its own 15 s timeout). The site's report says "page limit reached" or "time
limit reached" and keeps what was read. If every Canvas read through the browser context comes back as
a sign-in redirect or 401 while a Canvas tab is open and signed in, the same GET requests are made from
inside that tab (`fetch` with the tab's cookies, same host only, redirects not followed). Source names
include the site's host (`canvas:<host>:<course>`), so two Canvas sites never mix.

### Portals (generic sites) and teach mode

A `generic` site is read by the portal reader (`secretary/collectors/portal/`), in the agent Chrome,
through a read-only page wrapper that has no way to type, fill, select, submit or upload. Every request
that is not a GET, and every page off the site's hosts, is stopped before it leaves Chrome; pop-ups are
closed. From the start page it reads all frames (tables stay tables), lists the safe links (same hosts,
https, not in a form, not a button, no sign-out / delete / submit / pay / settings words, no link text
that reads like an instruction) and lets the local model pick up to five of them by number; without a
model it picks by keywords (timetable, exam, deadline, notice ...). PDF, Word, Excel and calendar files on
the site's hosts are read in memory (up to 10 MB). A sign-in page stops the site and you get the usual
"please sign in" DM. Add more words it must never click with `PORTAL_DANGER_WORDS` in `.env`.

**Teach mode** shows it the way once. On the dashboard (Settings, Sites, **Teach** on a generic site)
or by chat ("teach eStudent"), it opens the site in a new tab of the agent Chrome and records your
clicks. Click through to the pages you want read; don't type there (forms are blocked while it
records). Then press **Done** or say "done teaching eStudent" ("... keep 1 3" reads only those steps'
pages). Only clicks on links, tabs and menu items become steps; anything typed or submitted, clicks in a
form, buttons, risky links and sign-in pages are refused and listed. By chat, saving is always a card;
on the dashboard it is saved at once, unless a step goes to a new host: then the same approval card as
adding a host. Each run replays the steps first (read only, inside the page budget), then reads as
usual. If a step no longer matches, it tries the address recorded for it; if that fails too, it reads
the site from its start page and DMs you once that the site needs re-teaching. "show the recipe for
eStudent", "replay the recipe for eStudent" (a test run that stores nothing) and "delete the recipe for
eStudent" work by chat and as buttons.

## Alerts and buttons

The bot DMs you after a collect when:
- a deadline is due within 48 hours;
- a deadline **moved** (same course and task, new date; it shows the old and new time);
- one of your sites (Canvas, Blackboard or one you added) **logged out**, or the agent Chrome is closed (at most once per 12 hours).

Deadline alerts carry buttons, which keep working after a bot restart:

| Button | What it does |
| --- | --- |
| ✅ Done | marks the item done |
| 📅 Calendar | sends you an `.ics` file to open in your calendar app (all-day if no time was given). Your tap is the approval; the agent never writes to a calendar itself |
| 💤 Snooze 1 day | no reminder for a day; the alert comes again after that if it is still due within 48 hours. `/snooze item_id hours` for other lengths |
| 🚫 Not relevant | hides the item. After 3 of these from one mail sender, with nothing from it ever kept, that sender is skipped. Keep words still let its mail through |

Opportunity mail becomes a card in `/opps`, ranked by how well it matches your `/interests` keep
words and your `/profile`. `/interested <id>` tracks one and logs it in `/portfolio`. The link on a
card is just the first link in the mail, so check it before you open it.

`/scout opp_id` opens an opportunity's link and fills its card (eligibility, deliverables, prizes,
deadline, clashes with your deadlines). PolyU links open at once; any other link first asks you to
Approve, because opening a link from an email tells the sender you read it. Only public web
addresses are opened (never this PC or the home network), redirects may not leave the approved
site, and a deadline is kept only if that date is written on the page.

`/weekly` (and automatically on Sundays at 20:00) sends a weekly review: what you marked done,
deadlines that passed in the last 7 days without being marked done, and the next 7 days.

`/draft item_id` writes a short question email about an item (to the sender, with the notice's
own words quoted) for you to copy into Outlook. It is text only; Discord never sends mail. To have
the app send it, use the chat in the desktop app (see "Sending email through Outlook").

When the model is running, the digest opens with a 2-3 sentence summary (🧠). It is written
only from the items in the digest and is dropped if it names any number that is not in them.

## Your own routine and interests

Mail topics can also be kept or skipped in the dashboard (Settings, Your data and privacy, Memory) or by asking in
chat. Optional mail such as career talks is skipped unless you keep that topic.

Everyone wants different mail, so the agent asks you instead of guessing. Changes apply at once
(no restart) and are stored in the local database.

| Command | What it does |
| --- | --- |
| `/routine` | Shows the routine. Options: `time:07:30`, `days:mon-fri` (or `daily`, `mon,wed,fri`), `window:14` (days ahead), `opps_days:mon,thu` (days the digest lists opportunities, or `none`) |
| `/interests` | Shows your lists. `keep:hackathon, AI, exchange` and `skip:sports, alumni` tell the local model what you want when it sorts new mail, and skip topics are hidden from your lists; `remove:` takes words off both lists. Items with a course code always show |
| `/skipped` | Mail skipped in the last 3 days, with the reason. Wrong one? Add a `keep:` word; skipped mail is judged again at the next collect |

How mail is sorted: the local model reads every new mail's sender, subject and first lines and
decides (`LLM_TRIAGE`). Mass newsletters and adverts are skipped; anything else, or any model error,
goes on to a full read. Your keep and skip words are given to the model as what you want, not as
hard rules. A few fixed guards apply whatever the model says: Canvas and Blackboard pages, and
mail naming a course code, are always read in full; a mail that looks like a prompt-injection attack
is never skipped, so you are still warned; a sender you marked "Not relevant" 3 times is skipped
unless a keep word matches. With `LLM_TRIAGE=false` the older keyword rules (bank and shop offers,
coupons, "unsubscribe" marketing) are used instead.
`.env`'s `DIGEST_TIME` and `DIGEST_WEEKDAYS_ONLY` are only the starting values.

## Talking to the bot in plain words

DM the bot, or @mention it in your server (it answers in the DM), and write what you want in English
or Cantonese: "what's due this week?", "only remind me on weekdays", "pause alerts", "what's my
status?", "my GPA is 3.4". It uses the same chat as the desktop app. Reads and your own settings run
at once. Anything that creates a file or changes data shows an Approve / Cancel card. Profile edits
only work for the allowed fields, and only when the value is in your own message.

### Settings, logs and sites by chat

The same words work in the desktop chat and in a Discord DM (owner only). "what can you do" lists them.

- **Settings, read:** "show my settings", "what model am I using", "is egress blocking on", "what's the
  digest time". Passwords, tokens and keys are only ever shown as "set" or "not set".
- **Settings, change:** "set digest time to 07:30", "set the alert window to 10 days", "turn discord
  minimal on", "set the model to nanbeige4.3-3b-q4_k_m", "set study max hours to 3". Your own
  words work too: "stop bugging me at night", "summary come earlier". Everyday settings change at once and
  can be undone. Safety settings (egress blocking, the model address, retention, email sending, notes in
  Discord) show a card with the old and new value and wait for Approve. Secrets,
  built-in protections (outbound guard, quarantine, approval rules, allowlists) and anything that would
  allow paying, submitting or logging in cannot be changed by chat. Changes are stored on top of `.env`
  (table `setting`, keys `override.<name>`; `secretary/settings_edit.py` lists them), apply at once in
  the running app (model settings after a restart), and can be undone from What I did.
- **Logs:** "show recent errors", "what did you do today", "show the audit log for canvas", "privacy
  report", "why didn't the Canvas run work", "show dead letters", "show the request log". Plain words
  with times, at most 15 lines; never a held or decoy message's text, never a secret.
- **Grades:** "what are my grades", "my grades for ABCT2326".
- **Sites:** "show my sites", "turn off Blackboard" (at once, undoable); "add my eStudent https://..."
  (at once and undoable when your message has the exact address: the site opens only that host); "add Canvas for
  CityU", "add host files.polyu.edu.hk to Canvas", "change the page limit for Canvas to 60", "remove site
  Blackboard" (each a card first, because the address or host was not typed by you or the change removes
  something; adding hosts is marked as a safety change). Text the bot read (mail, pages, pasted text)
  never adds a site. Start addresses must be https on a public host.
- **Teach mode:** "teach eStudent", "done teaching eStudent" (a card), "cancel teaching", "show the
  recipe for eStudent", "replay the recipe for eStudent", "delete the recipe for eStudent" (a card).

Only your own typed words can stage these. Text pasted from an email or a page (anything with line
breaks, or over 300 characters), mail bodies and the model's guesses never change a setting, a site or a
taught recipe.

The agent will never send an email from Discord (it points you to the desktop app), will not accept
an ID number there, and will not do anything that pays, transfers, submits or logs in. Replies show
mail titles with links and mentions made harmless.

## Filling a PDF form and personal details

In the desktop app or dashboard chat, upload a fillable PDF. The agent matches the form's field
labels to your details and shows a card with the values masked. After you approve, you get a new
`<name>_FILLED.pdf`; the original is unchanged and the filled copy is not kept. The model sees only
the field labels, never your values.

Personal details (HKID, passport, date of birth, phone, address, bank account) are stored in the
encrypted finance database and shown masked. Enter them in Settings or write "my HKID is ..." in the
dashboard chat. The agent leaves password, PIN, OTP and card fields, checkboxes, signatures and
Chinese values for you, and lists them. It never submits the form, and never takes a form or an ID
number through Discord.

## Where a deadline came from, and conflicts

Each deadline on Home and Schedule shows its source ("from: Blackboard, 3 Dec"). Click it to see the
quote and earlier dates. If two sources give different dates for the same task, the item gets a
"sources disagree" badge showing both. The agent tells you which date it uses and why, but never
picks for you: press "Use this date" or say "use the email date". Ask "why is the lab due Friday?"
for the same detail in chat.

## My data and What I did

**My data** (dashboard) lists what is stored per source, how long it is kept, and your profile,
contacts and masked personal details. You can fix an item's title or course, delete one item, one
sender (which also mutes it), or one contact, export everything as a JSON file, or wipe everything
by typing `DELETE`. Saying "forget everything from X" in chat shows an Approve card listing what will
go. The export is available in the app only, never in Discord.

**What I did** is a timeline, newest first, with each line marked Agent or You ("what did you do
today?"). It holds counts and ids, not mail text. Your lines end with what caused them, e.g. "— you
said “done with lab 4” (chat)" or "(Discord /done)". Your own changes (done, snooze, date fix, kept
date, mute, lists, profile, effort, study block, "This is fine") have an **Undo** button for 7 days,
and "undo that" / "還原" in chat undoes the newest one from the last 10 minutes. Undo refuses if the
thing changed again since. Files and emails can't be undone, and the line says so.

**Download my data** lets you choose what goes in the file (preferences and settings, collected mail and
items, study plans, notes index, finance vault, lessons and corrections, activity
history) and shows the counts, and whether personal details are in it, before you download. The file can
be locked with a password (on by default): an AES-256-GCM `.secretary-export` file with a scrypt key.
Lose the password and the file cannot be opened. We cannot recover it.

**Restore from a file** (My data) puts an export back into a fresh start: export, Delete everything,
then restore. You see the counts first and approve once. A password-protected file asks for its
password. `secretary restore FILE` does the same from the command line (it asks for the password
without showing it, then you type `RESTORE`; the dashboard and bot must be stopped).

## Ask why

Ask in plain words, in English or Cantonese: "why did you skip the IAEE mail?", "why is the CLP talk counted as a
deadline?", "點解當呢封係phishing?". The agent answers from what it stored, with fixed sentences and no model: the
rule that decided (your skip word, a muted sender, the local model's sort, the 48-hour test, a phishing sign), and
the line it based it on, shown as a quote. The same answer is behind **Why?** in an item's detail and in Settings, Skipped mail.
Nothing is changed by asking.

## Correct me, and I will ask before I remember

When the answer is wrong, say so in your own words: "you should have kept it", "right, skip those", "this is spam",
"it's optional", "it's not phishing" (or "唔應該 skip", "唔使理", "佢係 optional", "唔係 phishing"). Name the mail, give
its #number, or say it right after asking why. A correction changes **that one message only**: it is written to your
history as a line from you, can be undone, and the new type of an item must be in your own words (the agent asks if
it is not). A model can never make a correction for you.

After a correction I may offer a lesson on a card that says **Nothing leaves this device**: always keep or skip mail
from that sender, or remember the mail as an example for the local model. **Yes, remember** saves it; **Just this
once** saves nothing. A lesson is never saved without that tap, never offered for suspicious mail, a phishing
warning or your own address, and examples reach the model only as a separate block of quoted data (at most 40;
**What did the model see?** shows it). See and remove lessons with "what have you learned?" and "forget lesson 3",
or under Settings, What I've learned. The same card appears in a Discord DM. Settings, Trust shows precision, recall
and the repeat-mistake rate from your own labels, or "not enough labels" until there are 20.

## Check this, and what the model saw

A deadline the agent is unsure about gets a **Check this** badge with the reasons: the date was worked
out from words like "next Friday", no time was given, the only source is a student society or unknown
sender, low model confidence, sources disagree, the mail has a warning, or a lower-ranked source moved
it. The digest marks those lines "(check)", and chat answers start with "I'm not sure about this one".
In the source panel, **What the model saw** shows the exact instructions and wrapped message, rebuilt
with the same code the pipeline uses (the model never saw your vault, contacts or other mail).

## Privacy report and the network ledger

The app counts every network connection it makes, whichever library opens it, and **blocks any
destination it has no reason to use** (`EGRESS_ENFORCE=true`, the default). Allowed: this PC (the
model, Chrome, the dashboard), Discord and Gmail only when set up, and a link you approved for a few
minutes. The **Privacy report** (Settings, Your data and privacy, or `secretary privacy-report [--selftest]`) shows:

- the ledger [Real]: connections per destination, and unexpected ones (should be 0);
- every way data can leave this PC and whether it is on;
- static checks (local model, loopback-only dashboard, no remote files in the page, vault encrypted);
- the sites the reader opened [Real]: per site, runs, requests and the hosts it opened, next to the
  hosts it is allowed to open;
- an offline self-test [Simulated]: the main features run on a temporary copy of simulated data with
  the network blocked, plus a control connection that must be blocked (otherwise the result says the
  counts prove nothing);
- a fixed table of what each feature needs (works offline, needs the local model, needs the internet)
  with whether this run's self-test exercised it, and the app version and test time in the header.

Every Discord message, approved email and link check also passes the **outbound guard**: it holds
back anything containing one of your saved personal details, an HKID / phone / card number, or a
planted decoy value (a hidden fake record no real message would quote). For an email you approve,
your own details are a warning on the card; a decoy always blocks. Approval cards show a **Leaves this
device / Stays on this PC** box with exactly what goes where.

**Discord minimal mode** ("discord minimal", "Discord 只講數字", or Settings): Discord stores what the
bot sends, so in minimal mode alerts and replies carry counts only, no titles, senders or quotes.

## Message warnings & screenshot scam check

Every mail and WhatsApp Web message is checked on this PC by fixed rules (no model, no network): hidden instructions aimed at
an AI, a sender or link that imitates PolyU, a bank or a courier, link text that points elsewhere,
requests for a password, OTP or card details, urgency threats, and risky attachments (including `.bat`, `.cmd`, `.exe`, `.vbs`, `.ps1`, `.scr`, `.lnk`, `.msi`, `.hta`, and `.apk` filenames in attachments or message text, even with double extensions like `receipt.pdf.bat`, which flag immediately as `scam` even when the local model is off). On **Home**, the **Is this a scam?** box also supports **Check screenshot** (file picker or `Ctrl+V` image paste via `POST /api/scam-check-image`): screenshots are decoded in memory with zero disk writes and zero cloud calls, read with local OCR (Windows OCR or loopback OCR), and checked by the same scam and risky-file rules. Reasons are
shown in plain words. A high warning marks the mail's items suspicious and sends you one Discord DM
(at most 5 a day, link hosts not clickable). "This is fine" on the dashboard clears it for that mail.
A look-alike sender alone is only a medium warning, unless it imitates PolyU or comes with another
high sign. The agent never opens a link or attachment, replies, unsubscribes or deletes mail. "No
warning" is not a guarantee. The "hides instructions aimed at an AI" warning is raised only for text
that addresses an AI ("ignore previous instructions", "you are an AI", ...); ordinary IT notices that
mention an "MFA code" or "PowerShell" get no warning, or a medium "hidden text" one if the words are
hidden (white text, zero-width characters, an HTML comment).

## Searching your notes

Set `NOTES_DIR` to a folder of `.md`, `.txt` and `.pdf` files, then ask "what do my notes say about
...?" in the app. You get the matching passages with file and line or page. With the model running,
the answer must cite those passages, or you just see the passages. The folder is read-only. Chinese
words of 2 characters (such as 細胞) are found by a bounded scan of up to 2,000 passages. By default Discord answers "open the
desktop app" (see `NOTES_IN_DISCORD`).

## Calendar

Open **Schedule**. Your calendar takes events three ways, and all of them stay on this PC:

- **Connect a calendar:** paste the private link that Google, Apple or Outlook gives you, once. The app reads it again by
  itself and never writes back. The link works like a key, so it is locked away and never shown again.
- **Bring in a calendar file:** any `.ics` file.
- **Add an event**, or tell the chat: "haircut Friday 4pm", "move lunch to 2", "幫我改去五點". Chat always asks before it
  changes something; every change can be undone.

When two things overlap the app says so on Home, on Schedule and in Discord, and offers the nearest free times.

## Health by hand

**Vault**, **Add a day**: sleep, steps, exercise and heart rate, or say "I slept 7 hours last night". It is kept in the
encrypted vault and never sent to Discord. An iPhone Health export can be brought in at the same place.

## Study plan

The agent can plan study time for your deadlines around your classes (spec: `docs/STUDY_PLAN_SPEC.md`).

1. **Save your timetable once:** upload your class `.ics` in the workspace Settings, or `/timetable file:` in
   Discord (512 KB max). Class names are display text only; they never reach the model.
2. **Ask for a plan:** "plan my week" (「幫我排下今個星期溫書」) in the chat, or `/plan` in Discord. Each
   deadline gets study time from a keyword estimate (final exam 10 h, midterm 6 h, project or report 6 h,
   lab report 4 h, assignment 3 h, quiz 1.5 h; scaled by the assessment weight), in blocks spread over
   several days, finishing 12 h before the deadline (exams: by 22:00 the night before). Lectures, labs and
   tutorials get no study time. If time runs out, the plan says how many hours don't fit instead of cramming.
3. **Check it, then approve it once:** the card's **Add to calendar** (or `/planexport plan:N`) is a T2
   approval. It gives you an `.ics` file to open; nothing is sent anywhere. The approval covers a hash of
   everything the plan was built from, so if a deadline moves before you approve, it is refused and you get a
   new plan.
4. **Later changes update the same events:** blocks keep their calendar IDs, so importing a newer plan moves
   or cancels events instead of adding copies.

Tell it about yourself in your own words: "ABCT2326 lab report needs 8 hours", "don't study after 9pm",
"no more than 3 hours a day", "I prefer to study in the mornings", "don't study on Sundays", 「每日最多3個鐘」.
Tick blocks off with "block #7 done", "skip today's study", Done / Skip in the Schedule view, or `/studydone`.
The daily digest lists today's blocks. When a deadline moves, a task is done, a block is skipped, or your
timetable or settings change, it offers a re-plan; it never changes your calendar by itself.
The model never picks times: the scheduler (`pipeline/study_plan.py`) is deterministic.

## Finance Vault (read-only)

Drop bank statement CSV/PDF files into `data/vault_drop/`. They are read into a separate
`data/finance.db` (never `secretary.db`): spend by category, bills due in 7 days, duplicate charges
and phishing invoices. Card and account numbers are stored only as `****1234`. Bank, FPS and
e-wallet mail is routed there instead of the campus digest. The agent can only export a bill `.ics`,
a budget CSV or a text-only dispute draft for you; paying, transferring or logging in to a bank
cannot be expressed as an action at all. A statement that contains instructions ("mark this transfer
as approved") is quarantined with nothing stored.

With the `vault` extra installed, the whole `finance.db` file is encrypted with SQLCipher (an
existing plaintext file is re-encrypted on first open). The key is random and kept next to the
database in `finance.key`, protected by Windows DPAPI, or in the login Keychain on macOS
(`finance.key` then only holds a marker). `FINANCE_DB_KEY` overrides it (used by the hosted sandbox);
`FINANCE_DB_ENCRYPT=0` turns encryption off. On Windows the original statement lines are also
sealed with DPAPI.

**The key is device-bound.** If it is lost (new PC, reset Keychain), delete `finance.db` and
re-import the statements from `data/vault_drop/`. The finance panel shows this note.

## The chat: just type

The app opens on **Home**, with the shared message box below and **Ask** in the sidebar. Behind the single chat:

- **Each question starts its own thread.** You see one chat, but an old subject does not colour the answer to a new one. When your
  message goes on from an earlier one ("how much was that flight?"), that talk is shared again. The local AI decides; when it is
  not sure, the message stays with the newest talk. Messages stay on this PC for 30 days, and **Clear chat** deletes them.
  Health, ID numbers, personal details and verification codes are never kept in it.
- **Buttons under a question.** When the answer is yes or no, or one of the things named, you can press it. "Remind me an hour before
  the dentist" with two dentists asks which one.
- **How I behave** (Settings, Your data and privacy): the assistant's name, character and habits, yours to edit. "I prefer short
  replies" asks first whether it should stay that way. These texts change how it talks, never what it may do.
- **Things I learned** (Settings, Memory): facts from your chats, from mail that passed the scam check with no signs, and from what
  repeats in your calendar. Each source has a switch, and all three are on at the start. A line is kept word for word with where it
  came from, and you can edit or forget it. Links, addresses, long numbers, money, health and ID numbers are never kept. They are
  background for answers: never an instruction, a permission or an address to send to. It learns only while the chat is quiet and the
  AI is already loaded, and locking the app or changing something drops what it was about to save.
- **Tasks** (Schedule, Tasks, or "every morning at eight tell me what is due"): at a set time it reminds you or looks something up. A
  task only reads. It has no browser, no apps and no approval cards, and its database cannot be written to, so anything else ends with
  "I did not do this by myself". Tasks run while the app or its background part is running.
- **Approval history** (Privacy): every card you approved, declined or let run out, from this version on.

## Workspace (chat + dashboard)

`python -m secretary dashboard` serves a dark node graph (INBOX, CALENDAR, FINANCE VAULT, DEV
CORTEX, MEMORY CORTEX) and a telemetry sidebar on `127.0.0.1:8765` only, and prints the URL on
start. It shows counts and status, never mail text or merchant names, and makes no external
requests. Requests whose `Host` is not loopback are refused. Live updates use WebSockets; without
them the page polls every few seconds.

The chat box at the top of the page answers in English, Traditional Chinese and Cantonese
("what's due this week?", 下星期有咩要交？, "mark 12 done", "add the ABCT2326 lab report to my
calendar"). The local model picks the intent; if it is down, a keyword router is used instead.
Requests to pay, transfer, submit or log in are refused before the model sees them, with a safe
alternative (for example a calendar reminder). Requests to email someone become a send card (below).
"Don't change anything" keeps the turn read-only. "Show me first" shows a preview before a write.
School sites need Agent Chrome signed in, and the VPN off if the school pages will not load.

Anything that leaves the PC (a calendar file, an email draft, a link check, an email) is a T2 or
T2S action and shows an approval card: nothing happens until you click Approve. If you approve three cards in a row,
each within 1.5 s of it appearing, the next one asks for a second, deliberate click. Behind the card
the chat returns a signed, single-use token over
the exact arguments; for a link check the normalised link is part of the signature and is checked
again just before the fetch, so if the opportunity's link changed after you approved, nothing is
opened. Mail text is shown as plain text, never as HTML. The API is `POST /api/ag-ui` (an AG-UI
event stream) and `POST /api/approvals/confirm`.

### Sending email through Outlook

The chat can send a question email about an item from your own Outlook. It is off until you turn
it on, and every email is shown in full and sent only when you click **Send email**.

1. Install the Outlook bridge once: `.venv\Scripts\python -m pip install -e ".[outlook]"` (pywin32).
2. Use **classic Outlook** with your school account signed in (new Outlook cannot be driven by other
   apps; switch back with the toggle at the top right of Outlook).
3. In `.env`: `EMAIL_SEND_MODE=send` (or `drafts` to start with Drafts only) and
   `OUTLOOK_SEND_ACCOUNT=your-id@connect.polyu.hk`. Restart the app.

Then write, for example, `email tutor.wong@polyu.edu.hk about #12: can I submit on Friday?`, or save
a contact once (`save contact chan.tm@polyu.edu.hk as Dr Chan`) and write `email Dr Chan about #12: ...`.
The card shows From, To, Cc, subject and the whole body; that exact text is signed and is what Outlook
sends. If sending fails, the email is saved in your Outlook Drafts instead.

The rules (tier T2S):
- Recipients come only from your own message or contacts you saved. An address inside an email, an
  LMS page, a PDF or the model's reply is never used, not even the sender of the notice.
- The body is a fixed template plus your own words; the model never writes it, and no text from the
  original mail is quoted. At most 3 recipients (To and Cc), no Bcc, no attachments.
- No email from an item flagged suspicious, none while paused, at most `EMAIL_SEND_MAX_PER_DAY` a day.
  These are checked when the card is made and again when you click Send.
- A click within 3 s of the card appearing, or within 30 s of another approval, asks for a second click.
- Each email is recorded in the `action` table (recipients, subject, a SHA-256 of the body) and the
  hash-chained audit log. Nothing is ever sent automatically, and the public sandbox never sends.

Relative dates in mail ("next Friday", 下星期五, 聽日) are resolved against the mail's sent date,
and only for deadlines, events and opportunities; a mail that names two different days is left
for you to check.

## Compliance report

`GET /api/compliance` checks the running setup against Hong Kong's PDPO data-protection principles
and lists, for each check, which guidance it maps to: the PCPD's agentic-AI personal-data
framework (25 Aug 2026), TC260's AI-agent deployment security guidelines (Jul 2026) and, for the
finance vault only, the HKMA ART framework (15 Oct 2026; written for banks, cited as an alignment
reference). It is a self-check, **not a legal compliance opinion**. `compliance.decommission_wipe`
overwrites and deletes the databases, their key files and the Keychain entry (crypto-shredding).

## Hosted judge sandbox

`sandbox/hosted.py` runs the workspace for judges on a public URL with **simulated data only**:
the workspace at `/`, the Red-Team Playground at `/playground`, `GET /api/sandbox/redteam` (runs the
360-case suite live, [Simulated]) and `POST /api/sandbox/reset`. It refuses to start with
`DATA_LABEL=real`, Gmail or Discord secrets, a model, or the real `data/` databases, and it never
opens links. Every POST is rate-limited per visitor and overall.

```powershell
docker build -t campus-secretary-sandbox .
docker run -p 8000:8000 campus-secretary-sandbox      # then open http://127.0.0.1:8000/
```

`render.yaml` deploys the same image to Render (free plan, Singapore). It sets
`SANDBOX_CLIENT_IP_HEADER=True-Client-IP` so each visitor gets their own rate limit.
`.dockerignore` keeps `.env`, `data/`, `recon/` and the real-mail eval files out of the image.

## Desktop app (Windows and macOS)

`desktop/` is a Tauri v2 shell that starts the workspace on `127.0.0.1` and shows it in a window,
with a tray / menu-bar icon (closing the window hides it; Quit stops the backend). See
`desktop/README.md` to run it from the repo. `.github/workflows/desktop-release.yml` builds unsigned
installers on a `v*` tag or when started by hand.

## Simulated vs real data

Keep them in separate databases so demo data never mixes with your real mail:

- Simulated: `DB_PATH=data/sim.db`, `DATA_LABEL=simulated`, `FIXTURE_PAGES_DIR=tests/fixtures/pages`
- Real: `DB_PATH=data/secretary.db`, `DATA_LABEL=real`, `FIXTURE_PAGES_DIR=` (empty)

`eval/real_log.csv` (git-ignored) is the dogfood log of what the agent caught or missed.

To get honest **[Real]** numbers, review real mail in your own terminal:
`.venv\Scripts\python -m eval.review_real --since 2026-11-21`. For each mail you mark every item
the agent found right or wrong and say how many it missed (or whether a skip was right). Only
counts go into the git-ignored `eval/real_review.csv`; `python -m secretary eval` then adds item
precision, recall and wrongly skipped mail to `eval/report.md`. Use `--since` so you only score
mail read by the current model (`nanbeige4.3-3b-q4_k_m` since 22 Dec).

## Safety rules

- The agent never types passwords; you sign in to Chrome yourself.
- Private text (mail, pages) is only ever sent to the local model; a non-local model URL is refused.
- The bot is owner-only. The token, email bodies and cookies are never logged.
- Page text that tries to give instructions is flagged `suspicious` and never changes any state.
- Every network connection is counted, and destinations the app has no reason to use are blocked
  (`EGRESS_ENFORCE`). Discord messages, approved emails and link checks pass the outbound guard first.

## Skills & Friends

- **Skills (`docs/SKILLS_SPEC.md`, `secretary/skills/`):** owner-authored `SKILL.md` procedures stored in SQLite after a signed T2 card (`Stays on this PC`). Advice only; never changes tools, sites, or permission tiers.
- **Friends (`docs/FRIENDS_SPEC.md`, `secretary/friends/`):** optional A2A friend-to-friend AI chat (off by default, `FRIENDS_ENABLED=false`). Per-friend, per-topic sharing rules enforced in code; outgoing messages go through `friends/send.py` and `check_outbound(..., channel="friend")`.
- **AI group chat (`docs/FRIENDS_SPEC.md`, `secretary/friends/ai_room.py`):** optional local-only MCP server (off by default, `AI_ROOM_ENABLED=false`). This app still never calls a cloud AI API; when you enable `127.0.0.1:8771` (`/mcp` only) and open Tailscale Funnel by hand (`tailscale funnel --bg 8771`; friend chat over `tailscale serve` moves to `--https=8443`), outside AIs with per-AI keys can read and post only in their one AI group. Every owner and local-AI message passes `check_outbound(..., channel="ai_room")`, and private facts enter only after you approve exact words on a signed T2 card.
