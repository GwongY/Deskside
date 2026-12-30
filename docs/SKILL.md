---
name: deskside-cli
description: Read-only local CLI contract for inspecting Deskside status, privacy checks, and digests on 127.0.0.1 without exposing secrets or message bodies.
---

# Deskside Local CLI (`python -m secretary`)

Deskside is a 100% local-first desktop AI assistant. External scripts or local agents may call only the read-only inspection commands below; mutating actions require the owner's explicit approval in the local dashboard.

## Read-only commands

- `python -m secretary status --plain`
  Emits stable `key=value` lines (`app`, `model_local_only`, `model_server_up`, `chrome_cdp_up`, `egress_enforce`, `offline_mode`, `pending_approvals`, `notes_indexed`, `last_collect_at`). Never prints secrets, tokens, or message text.
- `python -m secretary doctor`
  Checks local model server binding, `.env` gitignore safety, and SQLite schema health.
- `python -m secretary privacy-report --selftest`
  Runs the built-in offline privacy and egress self-test on simulated fixtures.

## Hard boundaries

- Never read or modify `data/secretary.db` or `data/finance.db` directly.
- Never bypass `EGRESS_ENFORCE=true` or point model/TTS/embedding URLs to non-loopback hosts.
- Never trigger T2/T3 actions (sending email, paying, transferring, submitting, deleting) without owner approval in Deskside.
