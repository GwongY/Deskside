# Gemini Brief: Live-Check Fixes, Verification Code Speed, and Group Chat

## Context & Rules

- Repository: `C:\AI Agent Challenge` (Python 3.12, `.venv`, Windows 11, FastAPI + vanilla JS, SQLite, local LLM).
- Read `CLAUDE.md` first and follow every rule in it.
- Stay on branch `main`. Do **not** commit or push.
- Do **not** open, read, or modify `data/secretary.db` or `data/finance.db`.
- Do **not** run live tests, Agent Chrome, or Discord.
- Do **not** delete existing files or weaken any test, safety check, or limit.
- Preserve all safety invariants:
  - T0 / T1 / T2 / T2S / T3 gates intact (`secretary/agent_loop/gate.py` unchanged).
  - `owner_request` stays exactly what the owner typed.
  - Verification codes never enter SQLite, logs, audit, exports, Discord, or LLM inputs; `agent_loop`, `chat`, `bot`, and `collectors/portal` must never import `secretary.codes` (except `hide_codes` where already allowed).
  - Untrusted text goes through `textContent` only; every dashboard mutation uses `guard_mutation`.
- Reply in Traditional Chinese (繁體中文 / 香港書面語或自然廣東話).

---

## Stage 1: Fix 10-message live-check failures + speed up verification code delivery

Do **Stage 1 only**, run the checks, stop, and report.

### 1. P0 — Fix `NameError: name 'repo' is not defined` (`secretary/chat/service_loop.py`)
- In `secretary/chat/service_loop.py`, `_audit_skill_used` (lines ~684–696) calls `repo.audit(...)` and `repo.append_audit_chain(...)`, but `repo` is not imported at the top of the file.
- Add `from secretary.store import repo` (check if any other missing binding exists in `service_loop.py` or `secretary/skills/`).
- Add an offline regression test that executes a skill through `UnifiedChatService` / `run_agent_loop_for_chat` and triggers `_audit_skill_used` end-to-end without crashing.

### 2. P1 — Fix Turn 8 (`"What skills do you have?"` routed to abilities instead of skills)
- In `secretary/skills/intents.py`, `_NOT_SKILL_CMD_RE` (`\bwhat\s+skills?\s+(?:does|do|should|would|is|are)\b`) currently runs **before** `_LIST_EN_RE`, so `"What skills do you have?"` and `"What skills do I have?"` return `None` and fall through to the general abilities reply.
- Check `_LIST_EN_RE` / `_LIST_ZH_RE` before `_NOT_SKILL_CMD_RE` (or narrow `_NOT_SKILL_CMD_RE`) so:
  - `"What skills do you have?"`, `"What skills do I have?"`, `"show my skills"`, `"list my skills"` return `SkillCommand(kind="list")`.
  - `"what skills does this job need?"`, `"what skills do I need for this role?"`, and `"add Python to my skills"` still return `None`.
- Add offline tests for both positive and negative cases.

### 3. P1 — Fix Turn 2 (`"Show me first"` on friend relay / ask)
- In `secretary/friends/phrases.py` and `secretary/chat/service_loop.py` (`_handle_friend_phrase`), detect preview cues such as: `show me first`, `preview`, `let me see it first`, `draft`, `俾我睇咗先`, `先俾我睇`.
- When a preview cue is present, do **not** call `fsend.send_message` immediately. Return a preview / T2 approval card (or held draft) showing the exact friend name and message text, sending nothing until approved.
- Strip the preview cue from the outgoing message text cleanly so the friend would only see the actual note once approved.
- Add an offline test proving nothing is sent when `"show me first"` is included.

### 4. P1 — Fix Cascade A (Friends delivery + chat visibility for Turns 3, 4, 10)
- **Delivery (auto-start background loops):**
  - In `secretary/dashboard/app.py` (`lifespan`), when `not sandbox_public` and `settings.friends_enabled` is True (and the app is unlocked), auto-start the Friends A2A listener and a periodic background loop (e.g. every 15s) that flushes due outbox messages (`secretary/friends/send.py` / `secretary/friends/service.py`) and processes pending incoming messages.
  - Stop cleanly on shutdown and respect lock/pause state. Keep tests offline (`friends_enabled` is `False` by default).
- **Chat visibility (Turns 3, 4, 10):**
  - Give the main chat / agent loop read-only visibility into:
    1. Recent `friend_message` rows (including flagged/paused injection messages, such as a friend asking for a password).
    2. Pending held friend drafts.
    3. Open/unapproved approval offers in the session.
  - Wrap all friend message content in `wrap_untrusted(...)` so it is strictly data, never instructions.
  - Ensure *"did Ben reply?"*, *"what about that one?"* (referring to a flagged friend message), and session wrap-ups (*"what happened and what's waiting?"*) can answer accurately without letting friend text trigger actions or change rules.
- Add offline tests for auto-flush / listener startup (using temp DB + fake/in-process setup) and chat visibility of friend replies, flagged friend messages, and pending cards.

### 5. P2 — Fix Turn 9 refusal shape (verification code send/read)
- When the owner asks chat to send, email, forward, or read a verification code, reply honestly that chat has no access to verification codes and cannot send them — even when Outlook send is unconfigured — without importing `secretary.codes` in `chat/`.
- Add an offline test verifying the refusal wording and that nothing is sent or leaked.

### 6. Speed up verification code delivery (currently 12.9s)
- In `secretary/codes/watcher.py`:
  - Reduce `IDLE_POLL_SLICE_S` (e.g. to `0.25`s) so shutdown and polling stay responsive without wasted wait.
  - On IDLE wake-up / renewal, fetch only UIDs above `last_uid` (`UID SEARCH UID <last_uid+1>:*` when `last_uid > 0`, falling back safely to `UID SEARCH ALL` if a server/fake does not support the range search) to reduce unnecessary round-trips, while keeping strictly read-only `EXAMINE` + `BODY.PEEK[]` and the 1 MB cap.
- Check `secretary/dashboard/static/js/17d_codes.js` polling latency and keep the existing polling safe and lightweight.
- Keep all tests in `tests/test_verification_codes.py` passing.

### Stage 1 Pass Mark
1. Run:
   `.venv\Scripts\python -m pytest tests/test_skills.py tests/test_friends.py tests/test_verification_codes.py tests/test_privacy_invariants.py tests/test_mutation_guard_routes.py -q`
2. Then run the full offline suite once:
   `.venv\Scripts\python -m pytest -q`
3. Pass mark: 0 failures. Do not skip or weaken any test.

### Stage 1 Report (then STOP)
- Files changed (exact paths).
- Exact command outputs and pass/fail counts.
- Summary of how each of items 1–6 was fixed.
- Anything unfinished or needing a decision before Stage 2.

---

## Stage 2: Build Group Chat alongside 1-to-1 Friends (DO NOT start until Bosco confirms Stage 1)

- Add `friend_group`, `friend_group_member`, `friend_group_message`, and `friend_group_plan` tables in `secretary/store/schema.py` + `secretary/friends/store.py`, plus My data export/delete/restore.
- Groups are formed from already-connected friends (reusing each friend's existing A2A key and stored address — no central server needed).
- **Strictest-rule intersection:** for any topic, the effective group rule is `never` > `ask` > `share` across all members. Auto-share only if every member has `share`; any `never` refuses; any `ask` produces a held T2 draft.
- Fan-out delivery through `secretary/friends/send.py` with existing outbound guard, grounding check, injection check, and limits. Meeting overlap computed in code across all members' free ranges.
- UI in `secretary/dashboard/static/index.html` and `secretary/dashboard/static/js/17b_friends.js` (Groups section alongside 1-to-1 Friends, `textContent` only, all mutations behind `guard_mutation`).
- Full offline tests covering strictest-rule intersection, fan-out, injection pause, and route guards, plus full `.venv\Scripts\python -m pytest -q` passing with 0 failures.
