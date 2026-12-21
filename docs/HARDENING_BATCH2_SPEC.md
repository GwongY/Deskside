# Hardening batch 2 — spec (17 Dec 2026)

Cloud-only work from `docs/HANDOFF.md`. **Owner OK: 17 Dec.** Nothing in this batch changes what leaves
the device or what the model sees.

## Package D — backend (one agent)

### D1. Cross-site guard on every mutation endpoint
- **Problem.** A web page open in the same browser can reach `127.0.0.1`.
  - Today only some endpoints use `guard_mutation`: Origin check, `X-Secretary-Request: 1`, JSON body.
  - Restore uses `guard_upload`.
- **Endpoints to cover.** These in `secretary/dashboard/app.py` lack the guard (find them with
  `grep -nE '@app\.(post|patch|put|delete)\(' | grep -v guard_`):
  - `/api/skipped/{id}/{verdict}`
  - `/api/student/items/{id}/done | resolve-conflict | snooze | effort | fix-date`
  - `/api/study-plan/blocks/{id}/{status}`
  - `/api/study-prefs`
  - `/api/timetable` (upload)
  - `/api/forms` (upload)
  - `PUT|DELETE /api/personal-details/{key}`
  - `/api/sandbox/inject`
  - `/api/sandbox/test-attack`
  - `/api/dead-letters/{id}/retry`
- **Which guard:**
  - JSON or empty-body endpoints get `guard_mutation`. An endpoint with no body must still require the header
    and Origin. Add a variant `guard_action` that skips the JSON content-type rule only when the body is empty;
    otherwise reuse `guard_mutation`.
  - Multipart uploads get `guard_upload`. Check what it does first; make it require the header and Origin
    the same way.
- **Chat router** (`chat/agui_stream.py`, `POST /api/ag-ui` and `POST /api/approvals/confirm`): apply the same
  Origin + header check. `approvals/confirm` executes T2 and T2S actions, so it is the most important.
  - Keep the hosted sandbox (`sandbox/hosted.py`) working. It mounts the same router; check how it calls it.
- **Frontend:** `secretary/dashboard/static/index.html` and `sandbox` pages must send
  `X-Secretary-Request: 1` on every call to these endpoints. Prefer one shared fetch helper. Check the AG-UI
  client too.
- **Tauri:** `own_origin(..., allow_tauri=...)` must still allow the desktop window.
- **Tests:**
  - every mutating route is refused without the header (403);
  - a foreign Origin gets 403;
  - each still works with the header;
  - a test that walks `app.routes` and fails if any POST, PUT, PATCH or DELETE route has no guard. Keep an
    explicit, commented allowlist; it should be empty or nearly empty.

### D2. Fewer false "hides instructions aimed at an AI" warnings on IT notices
- **Problem.** `safety/phishing.py` step 1 raises HIGH `hidden_instructions` whenever `detect_injection` matches
  the text. Real PolyU IT notices that say "MFA code", "PowerShell", "run the following command", "system
  prompt" or similar trip it.
- **Change only the phishing warning, never `detect_injection` itself.** `detect_injection` still guards the
  model pipeline, and red-team results must not change.
- **Approach:**
  1. Find which `detect_injection` patterns the IT notice wording hits. Add realistic synthetic PolyU ITS
     notice fixtures to `tests/fixtures/`, for example:
     - an MFA enrolment reminder;
     - a PowerShell or VPN client update;
     - a "never share your verification code" warning.
  2. For the phishing warning, raise HIGH only for AI-directed patterns: "ignore previous instructions",
     "you are an AI", "assistant:", hidden text, zero-width characters, and so on.
  3. Downgrade generic command or credential vocabulary to no warning, or to MEDIUM only if hidden: white
     text, zero-width characters or an HTML comment.
- **Tests:**
  - The IT fixtures get no HIGH warning.
  - Every existing phishing and injection test still passes.
  - `eval/redteam_300.py`'s categories are untouched. Run its offline part if it has one and report the
    count before and after.

### D3. Notes search: Chinese words of 2 characters
- **Problem.** The trigram FTS5 index (`note_chunk`) cannot match a 2-character query such as 細胞.
- **Change.** In the notes search function (find it via `pipeline/notes_answer.py` and `chat/service._note_hits`),
  terms shorter than 3 characters fall back to a bounded `LIKE '%term%'` scan over `note_chunk`.
  - Cap the scan at 2,000 rows; escape `%` and `_`.
  - Merge the results with the FTS hits.
- **Tests:** "細胞" finds a passage; "%" does not match everything; long queries are unchanged.

## Package E — dashboard UI checks and fixes (one agent, runs alongside D)

Use headless Chromium (Playwright is pre-installed; `require('playwright')` or Python `playwright`, no install)
against the simulated workstation. Seed it with `scripts/seed_sim_workstation.py` and run
`DATA_LABEL=simulated DB_PATH=<tmp>/sim.db python -m secretary dashboard`. Never use real data.
Take screenshots at deviceScaleFactor 1 and record console errors.

### E1. Click through and fix what breaks
1. **Settings → My data:**
   - category checkboxes;
   - the "Show what is in the file" preview;
   - an export with a password;
   - Delete everything, then restore the exported file with the password. Test this on a fresh copy of the
     sim DB.
2. **Settings → "What I've learned":** start empty; add a lesson through the chat (a correction, then
   "Yes, remember"); remove it.
3. **Chat:**
   - "why did you skip <a skipped sim mail>" → the Why reply;
   - "you should have kept it" → the lesson card → Yes, remember;
   - "what have you learned".
4. **Item detail:** the Why? box. **Skipped mail:** the Why? box with the quoted model reason.
5. **Email send card with a guard warning** (`EMAIL_SEND_MODE=drafts`, fake Outlook client, as the existing
   tests do). The warning shows in the "Leaves this device" box.
6. **Schedule view:**
   - block Done and Skip;
   - the effort −/+ steppers;
   - study-settings Save;
   - timetable `.ics` upload (use a synthetic file).

For each step, record pass or fail. Fix real bugs in the page or backend with small, targeted changes. Write
the results to a check note (17 Dec: `docs/UI_CHECK_17DEC.md`, since folded into `docs/HANDOFF.md`), giving the steps, pass/fail and what was fixed. List screenshot names
only; do not commit the images.

### E2. Plan card fixes
- **Class labels clip** in the narrow day columns of the chat plan card. Make them wrap to two lines with
  ellipsis after that, and keep the 16 px minimum. Keep the tooltip and `aria-label`.
- **Settings button (spec §8 of `docs/STUDY_PLAN_SPEC.md`).** Add one to the plan card that opens the Schedule
  view's study settings.

**Coordination with D:** D adds the `X-Secretary-Request` header to the page's fetch calls. Avoid rewriting
`fetch` helpers in `index.html`. If a call fails with 403 because D's guard isn't there yet, note it and move
on; the integrator will retest.

## Rules for both packages
- Offline tests only (`tmp_path`). Keep the whole suite green; the baseline is 1720 passed, 6 skipped.
- Untrusted text goes into the page via `textContent` only.
- Use the Write/Edit tools for code, not shell heredocs.
- Update `docs/HANDOFF.md`: remove what is done and add what still needs the owner's PC. Make small
  updates to `README.md`, `AGENTS.md` and `CLAUDE.md` where behaviour changed.
