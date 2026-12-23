# Add-on ideas: what a plain prompt does today (21 Dec 2026)

Bosco's rule: if a normal user can't get it by asking in Ask or on Discord, it is a bug. Checked against main after
PR #24, then fixed on this branch where the gap was a missing general ability.

Unfinished parts of every idea below are tracked in one place: `docs/BACKLOG.md` (section 3, checked 23 Dec).

Key: **Yes** works from a prompt now. **Partly** works for part of the idea. **No** is not built.

## Student pack

| Idea | Status | Why |
| --- | --- | --- |
| Seat watcher | **Yes (new)** | "watch eStudent for a seat in COMP1011 every 30 minutes": a card first, then read-only checks; a Discord DM when the answer changes. It never presses Add or Confirm. |
| Course file autopilot | Partly | Questions across files with file and page work for files in the notes folder ("ask my notes ..."). Slides are not downloaded from Blackboard or Canvas yet (Canvas lists file names only). Since PR #26 the agent loop's download tool saves a file from an approved site when given its link (offline tests only). |
| Rule keeper | Partly | "what is the late penalty in ABCT2326" answers from a syllabus in the notes folder or by browsing. No attendance record is read, so no "one more absence" warning. |
| Group project tracker | No | The bot reads only DMs and @mentions to it (Discord's message-content access is off by design). Reading a group channel needs that access and the group's consent. |
| Exam hint catcher | Partly | Lecture transcripts are indexed with timestamps, so "what did the lecturer say will be in the exam" finds them. Nothing is marked automatically. |
| Change alerts | Yes | A moved date keeps the old and new date, sends "deadline moved" and answers "what moved?". |
| Learns from corrections | Partly | Corrections and skipped-mail checks are saved and become lessons at once. Retraining the expert from them is still done by hand. |
| Workload planning | Yes | Hours per task and "plan my week" study blocks around the timetable. |
| Application prep | Partly | PDF forms are filled from saved details and wait for approval. Web application forms are not filled from the vault. Since PR #26 web forms are filled through the agent loop and left unsent (offline tests only; not tried on a real site). |
| Real-mail results | **Yes (new)** | "how accurate is mail sorting on my real mail?" gives [Real] numbers from his own checks (Settings → Skipped mail). It used to need the command-line eval. |

## Life admin

| Idea | Status | Why |
| --- | --- | --- |
| Document vault | Partly | HKID, passport number, date of birth, phone, address and bank are saved sealed. Document files are not stored. Expiry now works through a reminder: "my passport expires on 3 March 2028". |
| Form filler | Partly | PDF forms yes, stops before anything is sent. Web e-forms no. Since PR #26 web forms are filled through the agent loop and left unsent (offline tests only; not tried on a real site). |
| Money watcher | Yes | Statements dropped in the vault folder: recurring charges, odd charges, bills due, budget file; read only, never pays. Octopus and MPF need a CSV export. |
| Letter inbox | Partly | A PDF letter in the notes folder is searchable. A photo is not read (no text reading for pictures yet). The read tool can use a local OCR server, but its address is only in `.env` and no OCR model is chosen. |
| Tax helper | No | No salary or MPF record reader and no eTAX mapping. Filing always stays with the user. |
| Family mode | No | One owner per install. |
| Job tracker | Partly | Opportunities keep a status (interested, registered, submitted); follow-ups now work through reminders. Fitting the CV to an ad is not built. |
| Bills and claims | Partly | Bill dates from statements and "my rent is due on 5 Jan" reminders. Claim forms only when they are PDFs. |

## Built on this branch (general abilities, not one-off features)

- **Your own reminders and deadlines:** "remind me to ... on ...", "my ... expires on ...", "add a deadline: ...",
  "提醒我下星期五交租". Stored as a deadline from "You", so the digest, alerts and Discord show it; "done #N" clears it.
- **Watches:** read-only scheduled checks of a site in the owner's Sites, 15 minutes to a day apart, up to 30 days,
  at most 5 at once. Run by the Discord bot (with a DM) or by the dashboard when the bot is off.
- **Real-mail numbers:** counts from the owner's own checks of real mail only; simulated data never counts.

## What still needs training

- **Router expert:** the new requests are matched by rules today. Add about 300 paraphrases (English and Cantonese)
  of reminders, watches and accuracy questions to the router set (docs/TRAINING_EXPERTS.md).
- **Browse expert:** a watch reads the page unattended, so wrong clicks matter more; the planned browse set should
  include seat and announcement pages.
- **Letter inbox:** reading a photo needs a text-reading (OCR) model; the vision helper (Fara) is for clicking, not
  reading letters.
- **Deadline expert:** letters and syllabi have deadlines in long text; the planned deadline set covers them.
