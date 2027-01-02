# Deskside: security notes for university IT

Generated 2026-12-31T13:08+00:00 from the running app (version 0.1.1). The assistant runs on the student's own Windows PC. It reads the student's mail and course pages with the student's own access and a local AI model. Nothing is sent to a cloud AI service.

Offline mode is off. Blocking of unexpected connections is on.

## What it connects to

Last 30 days: No data yet: the ledger starts when the app runs.


| Path | State | What it sends |
| --- | --- | --- |
| Discord | off (no bot token) | Full: item titles, dates and course codes in digests, alerts and replies. Minimal: counts only, no title, sender or quote. Discord stores what the bot sends. Every message goes through the outbound guard first. |
| Gmail IMAP | off (not set up) | Mail is fetched read-only. Nothing is sent. Your Google app password goes to Google to sign in. The one change: a mail you approve on an Archive card leaves the inbox (a label change; it stays in All Mail). |
| Outlook send (T2S) | saves to Outlook Drafts after your approval | One email at a time, after you approve the exact From, To, Cc, subject and body. Recipients come only from you. |
| Link check (scout) | only for links you approve | This PC fetches the page you approved. That site sees your IP address and the URL, nothing else. |
| Promo unsubscribe browser | only when you ask to unsubscribe | Opens that promo sender's https unsubscribe link in a separate temporary empty Chrome profile (never Agent Chrome; deleted afterwards), after phishing and private/local address checks on every host. Types at most your own mail address if it received the mail. Never sends a one-click POST from Python or an email. The sender's site sees your IP address and the browser request; the full link is never stored. |
| Setting up the AI | only when you press the button | The AI engine comes from GitHub and the AI model from Hugging Face. Those sites see your IP address and which public file was asked for, nothing else. |
| Chrome collectors | on | The agent's own Chrome profile talks to your school's sites (such as Blackboard and Canvas) itself. The Python app only talks to Chrome on 127.0.0.1. |
| Calendar, PDF and export files | files on this PC | They are saved to this PC. They leave only if you upload or import them somewhere. |
| Connected calendars | off (none connected) | This PC downloads the calendar behind the private link you pasted. The calendar service sees your IP address and that link, nothing else. Nothing is ever written to that calendar. |
| Email to wake Muse | off | One fixed email, from your connected Gmail to the one Muse address you approved, when you write to Muse and it is not in the group chat. It never has any group message in it. At most 30 a day. |
| Friend chat (A2A) | off (no port open) | Messages to connected friends under per-topic sharing rules. Every outgoing message goes through friends/send.py and check_outbound(..., channel='friend'). |
| AI group chat (MCP) | off (no port open) | This app never calls a cloud AI. When you open this port with Tailscale Funnel, outside AIs with a per-AI key can read and post messages in their one AI group via /mcp. Every owner and local-AI message passes check_outbound(..., channel='ai_room'). Private facts enter only after you approve exact words on a signed T2 card. |

## Ports it opens (this PC only)

| Service | Address |
| --- | --- |
| Dashboard and chat | 127.0.0.1:8765 (refuses any other bind address) |
| Local model server | 127.0.0.1:8080 (refuses a non-local address) |
| Agent Chrome control port | 127.0.0.1:9333 |

## What it stores

| Data | Where | Kept |
| --- | --- | --- |
| Mail, portal pages, items and audit log | SQLite in data/ on this PC | message bodies blanked after 30 days |
| Finance vault and personal details | separate SQLCipher file, key sealed with Windows DPAPI | until the student deletes it |
| Discord token and Gmail app password, if the student saves them | a file in data/, sealed with Windows DPAPI | until the student removes them |
| Network ledger | SQLite, counts and host names only | 90 days |
| Portal sign-in cookies | the agent's own Chrome profile (Chrome's own encryption) | Chrome's own rules |
| Unsubscribe temporary browser profile | fresh empty temp folder (no sign-ins or cookies) | deleted immediately after each run; audit keeps sender, host, result and time only (never the full link) |

## What it can never do

- Pay, transfer money or approve a payment.
- Make the final submission of a form, assignment or application. A smaller step on a page that changes something (such as Save or Register) waits for the student's approval of that exact button.
- Read, type or store a school password. The student signs in to the agent's own Chrome profile; when Chrome has already filled in a sign-in page, the agent may press Sign in (the student can switch this off).
- Delete anything on a university system.
- Unsubscribe on its own: leaving a promo mailing list happens only when the student directly asks (chat, Discord, or the promo card button), in a separate temporary empty Chrome profile deleted afterwards (never Agent Chrome). It checks every host against phishing and private/local address rules, types at most the student's own receiving mail address, never sends an email or one-click POST from Python, and never stores or logs the full link.
- Send email on its own: each email needs the student's approval of the exact text and recipients, and by default it is only saved as a draft.

No setting turns these on: the check is in the code, before every step, and approval does not lift it.

## How a student removes it

- Dashboard, Settings, My data, Delete everything (asks for the typed word DELETE), or delete the `data/` folder in the install directory.
- Close the agent's Chrome profile and delete its folder to remove the portal sessions.

## Models

| Model | Licence |
| --- | --- |
| Nanbeige 4.3 3B | Apache 2.0 |

## Built-in checks

| Check | Result |
| --- | --- |
| The model address is on this PC | PASS |
| The dashboard only binds to this PC | PASS |
| The dashboard page loads nothing from the internet | PASS |
| Unexpected network connections are blocked | PASS |
| Offline mode | N/A |
| The privacy decoys are planted | N/A |
| The finance vault is encrypted | N/A |
| Your notes never go to Discord | PASS |

## How to verify

```
python -m secretary privacy-report --selftest
python eval/redteam_300.py
python eval/audit_report.py
```

## Installer verification (offline)

[GitHub Release `v0.1.1`](https://github.com/GwongY/Deskside/releases/tag/v0.1.1) carries the installers and `SHA256SUMS.txt`. On Windows, IT can check a downloaded installer offline with `certutil -hashfile Deskside_0.1.1_x64-setup.exe SHA256` and compare the result with `SHA256SUMS.txt`. The build workflow also makes `sbom-python.json` (a list of the Python packages); it is kept with the workflow run and is not attached to the release.

> **Release build note (updated 2 Jan 2027):** `v0.1.1` has a Windows x64 installer and a macOS (Apple Silicon) installer. Both are unsigned preview builds, so Windows SmartScreen and macOS Gatekeeper show a warning on first launch. `v0.1.0` has no installers.
