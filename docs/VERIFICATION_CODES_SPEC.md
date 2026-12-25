# Verification Codes Specification (`secretary/codes/`)

## Overview

While the Campus Secretary desktop app is open (including hidden in the tray), it can optionally watch the inbox of every Gmail account saved in **Settings → Mail account** over read-only IMAP IDLE (`imap-tools`, Apache-2.0). When an email containing a verification code arrives, the app displays the code with a **Copy** button and expiry countdown at the top of every dashboard view, and shows a privacy-safe Windows toast notification (`windows-toasts`, Apache-2.0) when the window is hidden or not in front.

The local AI model is never used for verification codes.

## Privacy & Security Invariants

1. **Memory-only (`secretary/codes/store.py`)**:
   - Codes live only in RAM (`CodeStore`, lock-protected, capped at 10 entries).
   - Entries are automatically removed at the stated expiry or 10 minutes after arrival (whichever is sooner), on **Dismiss**, on vault lock, and on app shutdown.
   - `repr()` of `FoundCode` and `CodeEntry` never exposes the code.
   - Codes are never written to SQLite (`raw_item`, `run_log`, `audit`, `audit_chain`, `request_log`, `egress_event`), My data exports, log files, telemetry events, Discord, or LLM input.
   - Exceptions in the watcher are recorded by exception type name only.

2. **Strictly Read-Only IMAP (`secretary/codes/watcher.py`)**:
   - One daemon thread and one TLS connection per saved Gmail account (`secret_store.mail_accounts(settings)`).
   - Opens `INBOX` (and `\Junk` during **Check now**) with `readonly=True` (`EXAMINE`).
   - Fetches messages exclusively with `BODY.PEEK[]` (after checking `RFC822.SIZE` and `INTERNALDATE`).
   - Never issues `STORE`, `COPY`, `MOVE`, or `EXPUNGE`.
   - Skips messages larger than 1 MB and never opens attachments or zip files.
   - Renews IDLE every 4 minutes; after every wake-up and renewal, fetches all UIDs above the last seen UID.
   - Reconnects with exponential backoff (`1, 2, 4, ..., 60 s`) on drop/sleep, resets to the highest UID on `UIDVALIDITY` change, and stops retrying an account if Google refuses its password (surfacing the error in Settings while other accounts continue).

3. **Execution Gates**:
   - Off by default (`setting.codes_enabled = '0'`).
   - Does not run when: setting is off, `offline_mode` is on, the app is locked, the agent is paused, `sandbox_public` is true, or `egress.is_installed()` is false (keeping automated tests strictly offline).
   - Picks up added and removed Gmail accounts without restarting.

4. **Clipboard Protection (`secretary/codes/clipboard.py`)**:
   - On Windows, copies from the backend via `ctypes` and sets:
     - `ExcludeClipboardContentFromMonitorProcessing` = 1
     - `CanIncludeInClipboardHistory` = 0
     - `CanUploadToCloudClipboard` = 0
   - Clears the clipboard after 60 seconds **only if** it still contains that exact code.

5. **Windows Notifications (`secretary/codes/notify.py`)**:
   - Shown only when the app window is hidden or not in front.
   - Never includes the code in the notification text (`"New code from <sender>"`).
   - Provides a **Copy code** button unless `phishing.assess_message` returns a `HIGH` warning (in which case no Copy button is offered and the dashboard hides the code behind **Show anyway**).
   - Removed when the code expires, is dismissed, or on lock/shutdown.

6. **Redaction & Agent Isolation**:
   - `hide_codes(subject, body)` is called before Gmail (`collectors/gmail.py`) or Outlook on the web (`collectors/portal/outlook_web.py`) messages are stored, replacing only the code with `[code hidden]` while keeping the rest of the email (including deadlines) intact.
   - No module in `agent_loop`, `chat`, `bot`, or `collectors/portal` may import `secretary.codes` except `hide_codes` (enforced by static test). Typing a code into a website remains T3 (owner-only).

7. **HTTP Endpoints (`secretary/dashboard/routes/codes.py`)**:
   - `GET /api/codes`: requires `X-Secretary-Request: 1` (and own Origin if sent) and responds with `Cache-Control: no-store`.
   - `POST /api/codes/{id}/copy`, `POST /api/codes/{id}/dismiss`, `POST /api/codes/check-now` (rate-limited to once every 5 seconds; checks `INBOX` and `\Junk` from the last 15 minutes, labelling Spam hits `"Found in Spam"`), and `POST /api/codes/toggle` all sit behind the standard cross-site guards.
