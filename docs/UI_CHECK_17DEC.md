# Dashboard UI check, 17 Dec 2026 (Package E)

**How it was run.** Headless Chromium (Playwright), simulated data only. The sim workstation was seeded
with `scripts/seed_sim_workstation.py`, plus one synthetic skipped mail ("SIM Pizza Night 50% off") with a
model reason. The dashboard ran on `127.0.0.1` with `DATA_LABEL=simulated`, no model, and a **fake Outlook
client** (`FakeOutlook` from `tests/test_email_send.py`). The CLI cannot inject a fake client, so a small
Python harness built the same FastAPI app (`create_dashboard_app(..., mail_client=fake)`). Screenshots were
taken at deviceScaleFactor 1 and kept outside the repo. Console errors and HTTP responses of 400 or above
were recorded for every step.

## E1: click-through

| # | Step | Result | Console / HTTP errors |
|---|---|---|---|
| 1a | Settings, My data: counts, groups, sender and item lists render | Pass | none |
| 1b | Export dialog: eight category checkboxes; unticking "Collected mail and items" unticks "Study plans"; ticking "Study plans" re-ticks mail | Pass | none |
| 1c | "Show what is in the file": manifest counts, "Personal details included: no" | Pass | none |
| 1d | Export with a 5-character password is refused in the page; with a valid password a `.secretary-export` file downloads and the status line says so | Pass | none |
| 1e | Delete everything: wrong word refused ("Type DELETE exactly"); with DELETE everything is cleared and the lists show "None" | Pass | none |
| 1f | Restore: pick the file, password dialog, wrong password shows "Wrong password...", right password shows the counts card, Approve restore restores 8 messages, 6 items and the study plan | Pass | only the two expected 409 responses from the wrong or missing password |
| 2 | Settings, What I've learned: starts empty; a correction plus "Yes, remember" adds "#1 Always keep mail from promo@sim.invalid"; Remove empties it | Pass | none |
| 3a | Chat "why did you skip SIM Pizza Night": Why reply with the quoted model reason | Pass | none |
| 3b | Chat "you should have kept it": correction reply plus the "Remember this?" card; Yes, remember saves the lesson | Pass | none |
| 3c | Chat "what have you learned": lists the lesson (and says none when empty) | Pass | none |
| 4a | Item detail (Schedule, "from: Canvas" panel): Why? box shows the fixed sentences and the quote | Pass | none |
| 4b | Skipped mail (Settings): Why? box shows the sentences and the model reason, labelled as a quote | Pass | none |
| 5a | Email card, `EMAIL_SEND_MODE=drafts`: a phone-shaped number in the body gives two warning lines on the card; the box says "Stays on this PC" (a draft saves locally); Send email saves to Drafts ("Saved 19:35 to your Outlook Drafts (not sent)") | Pass | none |
| 5b | Email card, `EMAIL_SEND_MODE=send`: the "Leaves this device" box carries "Contains phone-number-shaped text."; Send email gives "Sent 19:35 from Outlook (...)" | Pass | none |
| 6a | Schedule: click a block, Done marks it done; Skip marks it skipped | Pass | none |
| 6b | Skip as the item's last planned block gave no re-plan notice | **Fail, fixed** (see below) | none |
| 6c | Effort steppers on the chat plan card: + gives 3.5 h and a new plan, − returns to 3 h | Pass | none |
| 6d | Study settings: change max hours and Prefer, Save; the message shows the new rule; a reload keeps the values | Pass | none |
| 6e | Timetable `.ics` upload (synthetic file): "Saved 3 class event(s). Next one: ..."; the plan is flagged for re-plan and the notice shows | Pass | none |

Notes on step 5: in drafts mode the box says "Stays on this PC", so the guard warning is shown on the card
itself and not in the box. In send mode the warning is in the "Leaves this device" box. "my phone is ..."
in the email text is saved to the vault before routing (existing behaviour), so the test used "you can
call 9123 4567".

## E2: plan card

| Step | Result |
|---|---|
| Class labels in the day columns wrap to two lines, then an ellipsis; 16 px minimum kept; `title` and `aria-label` set (checked at 1440 and 375 px, 0 elements under 16 px in the timeline) | Pass |
| Settings button on the plan card opens the Schedule view and focuses "Study settings" (1440 and 375 px) | Pass |

## What was fixed

1. **Skipping a block did not offer a re-plan when it was the last planned block of its item** (spec §9:
   "a block is skipped" must set `item.plan_stale_at`). `repo.set_study_block_status` now also flags the
   item. Test: `tests/test_study_flow.py::test_skipping_the_last_planned_block_still_offers_a_replan`.
2. **Class labels clipped** in the plan card's narrow day columns ("SIM3003 Lab (synthetic)" cut to "SIM3003").
   The label sits in an inner span clamped to two lines with an ellipsis; the plan card's columns are 84 px
   (was 66) and the Schedule view's 76 px (was 64), so a course code fits on one line. The timeline already
   scrolls sideways. Class blocks now have a `title` tooltip (they only had `aria-label`).
   (`-webkit-line-clamp` on the absolutely positioned block itself did not clamp in Chromium, hence the span.)
3. **Plan card had no Settings button** (spec §8). Added; it sets a flag that `studySettings` reads after
   the Schedule view loads, then scrolls to and focuses the "Study settings" heading.

## Not checked, and why

- **The Tauri window and Windows**: no Windows or WebView2 here.
- **Real Outlook (COM)**: only the fake client. Drafts and send go through the same `deliver` path as in
  the tests, but the real `SendUsingAccount` call is untested.
- **A real SQLCipher vault in the export** (the sim run had no vault key, so "Personal details included"
  was always no) and the `secretary restore FILE` CLI prompt.
- **Real model replies**: the dashboard ran with no model, so chat routing used the keyword fallback and the
  skipped mail's model reason was seeded by hand.
- **Package D's `X-Secretary-Request` guard**: the study-plan endpoints (`/api/study-plan/blocks/...`,
  `/api/study-prefs`, `/api/timetable`, the effort stepper) and the chat approval confirm send no such
  header yet and were accepted. Retest after D lands; any of them that returns 403 needs the header.
- Screenshots (not committed, in the scratchpad `ui/` folder): `e1-mydata`, `e1-export-dialog`,
  `e1-after-wipe`, `e1-restore-card`, `e1-after-restore`, `e1-settings-lessons`, `e1-chat-why`,
  `e1-chat-lesson`, `e1-chat-learned`, `e1-item-why`, `e1-skipped-why`, `e1-email-card`,
  `e1-email-card-send`, `e1-schedule`, `e1-schedule-after-skip`, `e2-plan-card-{1440,375}-before`,
  `e2-timeline-{1440,375}`, `e2-viewport-{1440,375}`, `e2-settings-jump-{1440,375}`,
  `e2-schedule-{1440,375}`.

## After merging Package D (cross-site guard), 17 Dec

Checked in headless Chromium against the simulated workstation (`--port 8799`, `DATA_LABEL=simulated`):

| Check | Result |
|---|---|
| `POST /api/study-prefs` from the page (fetch wrapper adds the header) | 200 |
| `POST /api/student/items/{id}/snooze` from the page | 200 |
| `POST /api/ag-ui` chat from the page, streamed reply | 200, text events received |
| Same call with no `X-Secretary-Request` header | 403 |
| Same call with a foreign `Origin` | 403 |
| Console errors on the page | none |

Not checked: the Tauri window (`tauri.localhost` origin) — needs the owner's PC.
