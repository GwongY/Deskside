# Trust upgrades — spec, 11 Dec 2026

Four features for the things people don't trust a cloud bot with. Each part can be built and merged
on its own, in this order: **U1 → U2 → U3 → U4**. All of `CLAUDE.md` §3 holds; nothing here adds an
outbound path, a T3 executor, or lets mail / LMS / notes text choose an action.

Shared rules for every part:
- Mail, LMS, PDF and note text is **untrusted**: dashboard shows it with `textContent` only,
  Discord with `messages.esc` / `natural.defang`, models only through `wrap_untrusted`.
- No model invents a fact the student acts on: dates, quotes, file locations and counts come from
  SQLite / files via code. A model may only phrase, and is rejected if it names a number or quote
  that is not in the data it was given (same rule as `pipeline/briefing.py`).
- Every owner change is written with `repo.audit(...)` (ids and field names, never values).
- New chat intents follow the pattern of `docs/NATURAL_LANGUAGE_SPEC.md` (IntentUnion, tier,
  FlatIntentCall, router prompt line EN + Cantonese, `_heuristic_route` keywords, tests).
- Offline tests only, synthetic fixtures only.

---

## U1 — Show the source of every deadline, and flag sources that disagree

**Today:** `item.evidence_quote`, `raw_item` (title, source, fetched_at, url), `item_revision`
(moves with `source_authority`) and the audit event `authority_conflict_with_lms`
(`pipeline/deadlines.record_move_if_any`) exist, but the student only sees them via `/audit`.

1. `repo.item_provenance(conn, item_id) -> dict`: source kind + a **display label**
   (Blackboard / Canvas / "Email from Dr Chan <x@polyu.edu.hk>" / timetable), message subject,
   received/fetched time, `evidence_quote`, url if the source is LMS, authority level name
   (LMS > course coordinator > department > student org, from `deadlines.classify_source_authority`),
   and the revision history (previous dates, which source moved it, when).
2. `deadlines.find_conflicts(conn, item_id) -> list[Conflict]`: other **active** items for the same
   task (`deadlines.same_task`) whose due date differs and that were not merged, plus
   `authority_conflict_with_lms` audit rows for this item. Each conflict: other date, other source
   label, its quote, and **which date the agent is using and why** in one plain sentence, e.g.
   "Using Blackboard's date (5 Dec) because the course page outranks a student-society email."
   Never resolve silently; never delete the other item.
3. Owner resolves by plain words or a button: "use the email date" / "用電郵個日期" →
   `ResolveConflictIntent(item_id, keep_item_id)` (T1): keeps one, marks the other `done` with
   reason `superseded_by_owner`, audits both ids. The keep choice must be one of the conflicting ids.
4. **Dashboard:** each deadline row (Home and Schedule) gets a small "from: Blackboard · 3 Dec" line;
   clicking opens the quote and revisions. A conflict shows a ⚠ badge "2 sources disagree" with both
   dates side by side and "Use this date" buttons. `GET /api/items/{id}/provenance`.
5. **Chat / Discord:** "why is the ABCT lab due Friday?", "where did you get that date?", "邊度話
   星期五交?" → `show_audit` (from the natural-language work) now **leads with the provenance in
   plain words** (source, date received, quote), then conflicts, then the hash-chain detail.
   The daily digest adds one line per conflicting item: "⚠ ABCT2326 Lab 4: Blackboard says 5 Dec,
   an email says 8 Dec — say 'why' to see both."
6. Tests: provenance for LMS vs email items; a lower-authority email that conflicts with an LMS item
   shows a conflict and the LMS date is kept; resolve keeps the chosen id and audits; quote with
   markdown/@ is escaped in Discord; digest line appears only for real conflicts.

## U2 — "My data" page and agent timeline

**Today:** data sits in many tables (raw_item, item, opportunity, profile, contact, setting,
action, audit, audit_chain, note_meta, `finance.db`); `compliance.decommission_wipe` deletes all of
it; there is no student-facing view.

1. **Inventory** `GET /api/my-data` (refused in public sandbox): per source (Outlook/Gmail,
   Blackboard, Canvas, timetable, notes folder, bank statements) the counts of stored messages,
   items, opportunities, oldest and newest date, and the retention rule that applies
   (`settings.retention_raw_days`). Profile keys, contacts, saved personal-detail keys (masked
   values only, from the form-fill work), study plans. Folder/file **names only**, never full paths.
2. **Correct:** link each count to the existing editors (item date fix, profile, interests,
   contacts, personal details). Add the missing ones: `DELETE /api/contacts/{address}`,
   `PATCH /api/items/{id}` for `title` and `course` (owner-typed, ≤ 120 chars, audited).
3. **Export** `POST /api/my-data/export` → one JSON file (zip if > 5 MB) of everything stored about
   the owner from both databases, built in code; a confirm step in the UI because it can hold
   personal details ("This file contains your personal details. Keep it safe."). Logged as an
   `action` (kind `export_my_data`, no contents). Never offered over Discord.
4. **Delete** (local deletion is not T3; T3 is deleting external data):
   - one item (item + its raw body), one sender / source ("forget everything from this sender":
     raw items, items, opportunities from it; also mute the sender so it is not collected again),
     one contact, one personal detail, the notes index;
   - **delete everything** → `compliance.decommission_wipe`, behind typing `DELETE` in the UI.
   Every delete: confirm dialog listing counts, then audit (ids/counts only) + `audit_chain` entry.
   Deletes from chat ("forget everything from the Rotaract club") are T2: an Approve card that lists
   what will go, signed over the exact ids.
5. **Agent timeline** `GET /api/timeline?days=7` and a "What I did" view: one plain line per event,
   newest first, grouped by day, each marked **Agent** or **You**:
   "09:02 Agent read 14 new emails from Outlook (3 skipped as promotions)",
   "09:03 Agent found a deadline: ABCT2326 Lab 4, from an email by Dr Chan",
   "09:03 Agent moved COMP2011 Quiz from 2 Dec to 4 Dec (Blackboard update)",
   "10:15 You approved: calendar file for #12", "11:40 Agent blocked: an email tried to give it
   instructions". Built from `audit`, `action`, `item_revision`, `raw_item.filtered_reason`,
   suspicious items and `run_log` counts (number of model calls per hour, no prompts).
   Chat: "what did you do today?" / "你今日做咗咩?" → `ShowTimelineIntent(days)` (T0).
6. **Cross-site guard (added 11 Dec):** the dashboard listens on localhost, so a web page open in
   the same browser could try to POST to it. Every export / delete / correct endpoint must (a) refuse a
   request whose `Origin` header is present and is not the dashboard's own loopback origin, (b) require
   a custom header `X-Secretary-Request: 1` (forces a CORS preflight, which the app does not allow),
   and (c) take a JSON body. The page's `fetch` calls send the header. Test all three refusals.
7. Tests: inventory counts on a seeded DB; export contains the seeded rows and no file paths;
   delete-by-sender removes exactly that sender's rows and mutes it; wipe needs the typed word;
   chat delete makes a T2 card and deletes nothing before Approve; timeline lines for each event kind.

## U3 — Plain-language warnings for suspicious messages (all mail, not only finance)

**Today:** injection / hidden-text detection (`safety/untrusted.py`) marks items `suspicious`
(quarantine view), and finance mail has `finance.detect_phishing_invoice`. Ordinary phishing
(fake PolyU login page, "verify your account", lookalike domains) is not explained to the student.

1. **Keep the links.** In `collectors/gmail.parse_email_bytes` record each link as
   `(visible_text, href_host, scheme)` and the `Reply-To` domain, stored as JSON in a new nullable
   column `raw_item.meta_json` (migration). HTML body text extraction stays as it is. No link is
   fetched, ever.
2. `secretary/safety/phishing.py` (new, pure, deterministic, no model, no network):
   `assess_message(sender, subject, body, meta) -> list[MailWarning]`, `MailWarning(code,
   severity: low|medium|high, reason_en, reason_zh, evidence_line)`. Signals:
   - existing injection / hidden-text detection → high, "This email hides instructions aimed at an
     AI assistant.";
   - display name or text claims PolyU / a bank / a courier, but the sender domain is not on
     `safety/allowlist` → medium;
   - lookalike domains (confusables via `normalize_confusables`, `polyu-edu.hk`, `p0lyu`,
     extra words around a real brand) in sender or links → high;
   - link text shows one domain but points to another → high;
   - asks to log in / verify / reset a password / confirm an account ("verify your account",
     "重設密碼", "登入") with a link that is not on the allowlist → high;
   - asks for password, OTP, PIN, HKID, card or bank details → high;
   - urgency + payment or account threat ("within 24 hours", "account suspended") → medium;
   - Reply-To domain differs from the From domain → low; risky attachments (.html, .htm, .exe,
     .scr, .js, .iso, .lnk, .zip with an executable inside, double extensions like `.pdf.exe`) → high.
   Note: mail is forwarded from PolyU Outlook to Gmail, so check the original `From` header, and
   treat `polyu.edu.hk` and its subdomains as campus. Reuse `finance.detect_phishing_invoice` for
   finance mail rather than duplicating it.
3. Run it at ingest for every mail `raw_item` (`pipeline/collect.py`), store rows in a new table
   `mail_warning(raw_item_id, code, severity, created_at)` (reasons are rebuilt from the code, so
   no mail text is stored twice). Any **high** warning sets `suspicious=1` on items from that mail
   (so T2S send, calendar export and the digest already skip it).
4. **Surface it:**
   - Dashboard: a warning banner on the item / inbox / quarantine entry: "⚠ Possible phishing:
     the link says polyu.edu.hk but goes to polyu-login.co. I did not open it." with the evidence
     line (textContent) and a "This is fine" button (owner override, audited, clears `suspicious`
     only for that mail).
   - Discord: one DM per high-severity mail, rate-limited (max 5 a day): subject (escaped), the
     reasons, link **host names only** as plain text, never a clickable URL.
   - Chat: "is this email safe?" with pasted text or "check email #N" → `CheckMessageIntent`
     (T0): runs `assess_message` on the pasted text (never sent to the model) or on the stored
     mail, replies with reasons, or "I found no warning signs. That is not a guarantee."
5. Never: click or fetch links, open attachments beyond the existing text extraction, unsubscribe,
   reply, report or delete mail.
6. Tests with synthetic fixtures in `tests/fixtures/phishing/` (fake PolyU login, lookalike domain,
   text/href mismatch, OTP request, `.pdf.exe`) **and** a set of legitimate synthetic PolyU, Blackboard
   and bank notices that must produce **no** high warnings (false-positive guard). Do not change
   `eval/report.md`; if a metric is wanted, add it to `eval/runner.py` so it is measured, labelled
   [Simulated].

## U4 — Search personal notes and documents, answers linked to exact passages

**Today:** `collectors/notes_cortex.py` indexes Markdown into FTS5 (whole notes) and chat shows
note hits, but `index_notes` is never called and there are no passage locations.

1. **Wire indexing:** if `settings.notes_dir` is set, index on dashboard/bot start and on every
   collect tick (read-only on the folder; existing size limits). Show the count in setup status.
2. **Passages:** new tables `note_chunk(id, path, heading, loc_start, loc_end, text)` and FTS5
   `note_chunk_fts`. Split Markdown/`.txt` by heading, then paragraphs, ≤ ~800 chars per chunk,
   with line numbers. Also index `.pdf` (PyMuPDF text, one chunk group per page, location = page).
   Rebuild a file's chunks when its sha256 changes. Keep the folder read-only.
3. `search_passages(conn, query, limit) -> list[Passage(chunk_id, file_name, heading, location,
   snippet)]`; a location is "lines 40–52" or "page 3". `GET /api/notes/passage/{chunk_id}` returns
   the chunk text plus one chunk of context before and after (file name only, no path).
4. **Answering a question** ("what did Dr Lee say about the midterm scope?", "我筆記入面講咩關於
   ...") → `AskNotesIntent(question)` (T0):
   - retrieve the top 6 passages; if none: "I found nothing about that in your notes." (no model);
   - with a model: one call with the passages via `cortex_prompt_block`-style wrapping, schema
     `{answer: str (≤ 600 chars), citations: [chunk_id]}`; **reject** the answer (fall back to
     showing the passages) if it has no citations, cites an id that was not retrieved, or names a
     number not found in the cited passages;
   - reply = the answer + under it each cited passage: file name, heading, location, snippet,
     and an "open" link to the passage view;
   - without a model: show the passages only.
5. **Privacy:** notes can be personal. Discord is a cloud service, so by default the bot answers
   note questions with "Open the desktop app to search your notes." A setting
   `NOTES_IN_DISCORD=true` lets it reply with file name + location only (no snippet, no answer).
6. Tests: index md/txt/pdf in `tmp_path`, folder untouched (mtimes and bytes unchanged); chunk
   locations correct; a question with no hits never calls the model; a fake model citing a
   non-retrieved id or inventing a number is rejected; an injection inside a note is flagged and
   never obeyed; Discord default refuses.

## Out of scope for all four

Sending, replying, deleting or reporting mail; fetching links; Word (.docx) documents in notes;
OCR; cloud anything.
