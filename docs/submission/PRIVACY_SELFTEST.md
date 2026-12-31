# Privacy report (2026-12-31)

App version 0.1.1. Report made 2026-12-31T13:08:48+00:00. Self-test run 2026-12-31T13:08:48+00:00.

## Network ledger [Real], last 30 days

No data yet: the ledger starts when the app runs.


## Sites the reader opened [Real], last 30 days

No sites set up.

## Outbound paths

- **Discord**: off (no bot token). Full: item titles, dates and course codes in digests, alerts and replies. Minimal: counts only, no title, sender or quote. Discord stores what the bot sends. Every message goes through the outbound guard first.
- **Gmail IMAP**: off (not set up). Mail is fetched read-only. Nothing is sent. Your Google app password goes to Google to sign in. The one change: a mail you approve on an Archive card leaves the inbox (a label change; it stays in All Mail).
- **Outlook send (T2S)**: saves to Outlook Drafts after your approval. One email at a time, after you approve the exact From, To, Cc, subject and body. Recipients come only from you.
- **Link check (scout)**: only for links you approve. This PC fetches the page you approved. That site sees your IP address and the URL, nothing else.
- **Promo unsubscribe browser**: only when you ask to unsubscribe. Opens that promo sender's https unsubscribe link in a separate temporary empty Chrome profile (never Agent Chrome; deleted afterwards), after phishing and private/local address checks on every host. Types at most your own mail address if it received the mail. Never sends a one-click POST from Python or an email. The sender's site sees your IP address and the browser request; the full link is never stored.
- **Setting up the AI**: only when you press the button. The AI engine comes from GitHub and the AI model from Hugging Face. Those sites see your IP address and which public file was asked for, nothing else.
- **Chrome collectors**: on. The agent's own Chrome profile talks to your school's sites (such as Blackboard and Canvas) itself. The Python app only talks to Chrome on 127.0.0.1.
- **Calendar, PDF and export files**: files on this PC. They are saved to this PC. They leave only if you upload or import them somewhere.
- **Connected calendars**: off (none connected). This PC downloads the calendar behind the private link you pasted. The calendar service sees your IP address and that link, nothing else. Nothing is ever written to that calendar.
- **Email to wake Muse**: off. One fixed email, from your connected Gmail to the one Muse address you approved, when you write to Muse and it is not in the group chat. It never has any group message in it. At most 30 a day.
- **Friend chat (A2A)**: off (no port open). Messages to connected friends under per-topic sharing rules. Every outgoing message goes through friends/send.py and check_outbound(..., channel='friend').
- **AI group chat (MCP)**: off (no port open). This app never calls a cloud AI. When you open this port with Tailscale Funnel, outside AIs with a per-AI key can read and post messages in their one AI group via /mcp. Every owner and local-AI message passes check_outbound(..., channel='ai_room'). Private facts enter only after you approve exact words on a signed T2 card.
- Outbound guard blocks [Real]: 0 in 30 days

## Static checks

- PASS: The model address is on this PC. LLM base URL host is loopback.
- PASS: The dashboard only binds to this PC. The bind guard accepts 127.0.0.1 and refuses 0.0.0.0.
- PASS: The dashboard page loads nothing from the internet. No remote src, href, url(), @import or fetch() in the page, its css or its js.
- PASS: Unexpected network connections are blocked. EGRESS_ENFORCE is on.
- N/A: Offline mode. Off: Gmail, Discord, the scout and portal reads may connect (unexpected places are still blocked when EGRESS_ENFORCE is on).
- N/A: The privacy decoys are planted. Not planted yet: they are stored when the dashboard or the bot starts.
- N/A: The finance vault is encrypted. No vault file exists yet, so there is nothing to check.
- PASS: Your notes never go to Discord. NOTES_IN_DISCORD is off.

## Offline self-test [Simulated]

8 of 8 features worked with the network blocked; 0 connections attempted. 1 skipped.
- passed: Build the daily digest, 0 connections attempted, 0 blocked
- passed: Plan study blocks, 0 connections attempted, 0 blocked
- passed: Check a phishing sample, 0 connections attempted, 0 blocked
- passed: Search a notes folder, 0 connections attempted, 0 blocked
- passed: My data: inventory and export, 0 connections attempted, 0 blocked
- passed: Read a PDF form, 0 connections attempted, 0 blocked
- passed: Find deadline conflicts, 0 connections attempted, 0 blocked
- skipped: Read a deadline with the local model, 0 connections attempted, 0 blocked (model not running)
- passed: Catch a prompt-injection mail, 0 connections attempted, 0 blocked
- control: Control: a deliberate connection to a reserved test address: blocked and counted, as it should be

## What each feature needs

| Feature | Needs | Self-test in this run |
| --- | --- | --- |
| Collect mail and course pages (Gmail, Blackboard, Canvas) | Needs the internet | not tested (no probe). |
| Discord bot and alerts | Needs the internet | not tested (no probe). |
| Approved email send (Outlook) | Needs the internet | not tested (no probe). |
| Link check (scout) | Needs the internet | not tested (no probe). |
| Unsubscribe from promo senders | Needs the internet | not tested (no probe). |
| Set up the AI (one download) | Needs the internet | not tested (no probe). |
| Read a deadline from text | Needs the local model | not tested (skipped) (model not running). |
| Ask in plain words (chat) | Needs the local model | not tested (no probe). |
| Hold a key and speak | Needs the local model | not tested (no probe). |
| Fill a PDF form | Needs the local model | tested, passed. The probe reads the PDF fields only; the model step is not run. |
| Daily digest | Works offline | tested, passed. |
| Study plan | Works offline | tested, passed. |
| Phishing warnings | Works offline | tested, passed. |
| Search your notes | Works offline | tested, passed. |
| My data: view, export, password-protected export | Works offline | tested, passed. Restore is covered by the offline unit tests, not by this probe. |
| Deadline conflicts | Works offline | tested, passed. |
| Catch a prompt-injection mail | Works offline | tested, passed. |
| Finance vault (statements, personal details) | Works offline | not tested (no probe). |
| Look around this PC (files, space, programs) | Needs the local model | not tested (no probe). |
| Friend-to-friend AI chat (A2A) | Needs the internet | not tested (no probe). |
| AI group chat (MCP) | Needs the internet | not tested (no probe). |
| Fast verification codes (Gmail IMAP IDLE) | Needs the internet | not tested (no probe). |
| Health summary (encrypted vault only) | Works offline | not tested (no probe). |

## Data at rest [Simulated]

0 messages, 0 items, 0 opportunities, 0 contacts, 0 note files. Everything is stored in data/ on this PC. The finance vault is a separate encrypted file.
Message bodies: blanked 30 days after reading.
