# First start: setup guide and one-button AI download

Built 23 Dec 2026. For a student who has just opened the app and has no model, no mail and no site.

## The guide

It opens once by itself when nothing is connected (`GET /api/first-start`; closing or finishing it stores
`FIRST_START_KEY`). Settings, **Open the setup guide** and Home, **Set up** open it again. Every step can be skipped.

1. **Welcome.** What the app does, and that mail is read on this PC.
2. **Set up the AI.** One button (below). The student can go on while it downloads.
3. **Connect your school.** Choose the university, tick the sites, press Connect. Agent Chrome opens the sign-in
   pages; the student signs in there. The app never types or sees the password.
4. **First check.** Reads new messages and shows what it found.
5. **Reminders.** Offers background work when Discord is set up; otherwise says where to add it.

Until mail or a site is connected, Home says "Connect your school to see deadlines", not "Nothing due soon". The setup
checklist shows three essentials (`setup_status.ESSENTIAL`: AI, mail, school); the rest is behind **Show all checks and
extras**. Chat answers "how do I set this up?" or "connect my Outlook" by code (`intents.detect_setup_request`), because
the AI may not exist yet, and says "not set up yet" instead of "stopped" when no model was ever here.

## The download (`secretary/llm/setup_ai.py`)

| Part | From | Size |
| --- | --- | --- |
| Nanbeige4.3-3B Q4_K_M | Hugging Face | 2.79 GB |
| Its speed-up file (DFlash2 draft, Q4_K_M) | Hugging Face | 0.51 GB |
| llama.cpp b13435, CUDA 13 build and its runtime files | GitHub releases | about 0.66 GB |
| or the Vulkan build, for any other graphics card | GitHub releases | about 0.03 GB |
| or the Metal build, on a Mac with an Apple chip | GitHub releases | about 0.02 GB |
| Optional screen-reading helper (Fara1.5-4B and its projector) | Hugging Face | Settings, Model |

- Each file has a fixed address, size and sha256 in the code. A file that does not match is deleted, never used.
- Only `ALLOWED_HOSTS`, https only; redirects are followed by hand and checked each time.
- A broken download goes on from where it stopped, also after a restart (`<data>/ai/*.part`). Pause works the same way.
- Disk space is checked first. Offline mode refuses. Windows, and Macs with an Apple chip.
- The archive is unpacked by file name only (no paths from the zip; program, library and licence files only).
- Someone who set up the AI before the speed-up file existed gets a **Make the AI faster** button in Settings, AI helper.
- The paths are saved like any other setting (`settings_edit.save_installed_files`), with an audit row, and the AI starts.
- The network ledger and the privacy report count it as its own line (`ai_download`). Nothing is sent but the request.

Every POST has the cross-site guard. No file path or web address reaches the page.

## Not checked yet

- **A real download from the internet.** Tests (`tests/test_first_start.py`) and the browser check used stand-in files.
- The Vulkan build's speed, and any PC other than the RTX 4070 Ti SUPER.
- The guide's sign-in step with a real school account. The browser check used pretend Agent Chrome replies.
- **Anything on a real Mac.** The Mac download, login item and unpacking are tested with stand-ins on Windows only.
- The Windows installer itself has not been run; the app it contains has (`desktop/README.md`).
