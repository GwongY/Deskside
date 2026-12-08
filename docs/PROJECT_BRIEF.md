# Campus Secretary Agent: Project Brief for an Outside Reviewer

**As of:** 4 Dec 2026 · branch `main` · offline test suite (run `pytest` for the current count; 189 passed on 20 Nov)
**Purpose:** a self-contained picture of the project for an AI or person who cannot see the
repository, so they can (1) brainstorm features and (2) critique and improve the design.
It replaces `docs/SPEC.md`, which is the original plan and is out of date (it says Telegram;
the bot is on Discord, and the model and feature set have moved on).

Facts marked **[Eval 20 Nov]** come from a run on 20 Nov and have not been re-run. Everything
else describes the code as of this date.

---

## 0. What I want from you

1. **Feature ideas** that make this more useful to a real university student, ranked by value
   versus effort. About 5 weeks of build time remain for one person, with AI coding help.
2. **Architecture review:** weak spots, risky couplings, things that will not scale past one
   user, and simpler designs for the same result.
3. **Competition angle:** what would impress judges of an "AI agent" student competition
   (innovation, real-world impact, safety, measurable results).

Please respect the constraints in section 3. They are deliberate. Where an idea breaks one,
say so and explain why it would still be worth it.

---

## 1. The product in one paragraph

A **local-first personal agent** for a university student. It reads campus communications
(PolyU Outlook mail, auto-forwarded to Gmail, plus the Blackboard Learn Ultra and Canvas course
sites). A **local LLM** extracts deadlines, events, marks, announcements and opportunities, each
with a verbatim evidence quote. It filters promotional mail, stores everything in SQLite, and
talks to the student through a private **Discord bot**: a scheduled daily digest, 48-hour
deadline alerts, buttons on each item, and slash commands. Untrusted text (mail, web pages, PDFs)
is treated as data, never as instructions, and the agent cannot take irreversible actions.

**User:** one Year 1 Radiography student at PolyU (Hong Kong), who is also the builder. The
design should generalise to other students, but today it is single-user.

**Problem it solves:** three systems that do not talk to each other (Outlook, Blackboard,
Canvas); an inbox that is mostly promotions; and deadlines and good opportunities (competitions,
scholarships, internships) that get missed or found late. The university gives students no API
keys or AI integrations, so normal integrations are not possible.

---

## 2. Context and deadlines

- **Main target:** Cyberport Hong Kong AI Agents Challenge 2026/27, Student Stream, solo entry.
  The initial submission is a PPT proposal (up to 15 slides) plus a demo video (about 3 min),
  due **3 Jan 2027** (aiming to submit 29 Dec).
- **Possible second target:** Hong Kong Techathon+ (HKSTP), milestone 11 Jan 2027. It needs a
  team of 2–6, so a teammate would have to be found.
- **Judging themes to aim at:** pain point and users, architecture and innovation, safety,
  measured results, route to deployment.

---

## 3. Hard constraints (deliberate)

| Constraint | Why |
| --- | --- |
| Runs on one **Windows 11 PC** (RTX 4070 Ti SUPER, 16 GB VRAM, 31 GB RAM) | the student's own machine; no server budget |
| **Private text never leaves the PC** except to Discord as short, owner-only summaries. Mail and course text go only to the local model; the client refuses any non-localhost model URL | privacy is the core selling point, and the university context requires it |
| **Local LLM via Strata** (OpenAI-compatible API at 127.0.0.1:8080). Current model: **Qwen4-35B-A3B Compact** (`qwen4-35b-a3b-compact`), 32,768-token context, thinking off, JSON-schema validated output | free and private; only one model fits in VRAM, so calls go through a global GPU lock |
| **No university APIs.** Mail comes over read-only Gmail IMAP. Canvas and Blackboard are read through a dedicated, logged-in Chrome profile over the Chrome DevTools Protocol (port 9333) using Playwright | the only access a student has |
| The agent **never types passwords or MFA codes**; the student logs in to Chrome themselves | safety and policy |
| **No irreversible external actions (T3):** no sending mail, submitting forms, registering, or paying | safety; the human makes the final click |
| Phone side is **Discord only**; no native app | cost and time |
| Solo builder, Python 3.12 | scope |
| **Evaluation honesty rule:** every metric in `eval/report.md` is produced by `eval/runner.py` from a real run and labelled [Simulated] or [Real]; nothing is typed in by hand | an earlier AI-written report had made-up numbers |

---

## 4. Architecture as built

```
 Gmail (IMAP, read-only) ─► collectors/gmail.py ─┐
 Chrome profile (CDP)    ─► collectors/canvas.py  ├─► FetchedPage ─► pipeline/collect.ingest()
                            collectors/blackboard┘                        │
 fixture pages           ─► collectors/fixture_pages                      ▼
                                              store: raw_item (dedupe by content hash)
                                                        │
                              mail only: keep/skip lists, fixed guards, promo rules,
                              then the local model triage (fails open)
                                                        │ skipped → raw_item.filtered_reason
                                                        ▼
                              pipeline/extract.py: local LLM, untrusted-data wrapper,
                              JSON schema, verbatim-evidence check, suspicious flag
                                                        ▼
                              store: item, opportunity cards (fit score), action, deadlines
                                                        │
 bot/discord_bot.py ◄─ bot/commands.py ◄───────────────┤
   (owner-only slash commands, buttons, daily digest,  │
    48 h alerts, moved-deadline alerts, weekly review) ▼
                                       Discord DM / ephemeral replies on the phone
```

Code layout: `secretary/` holds `__main__.py` (CLI: `collect`, `digest`, `bot`, `eval`),
`config.py` (Pydantic settings from `.env`), `domain.py`, `prefs.py` (owner keep/skip lists and
routine), `textutil.py`, `collectors/`, `llm/` (client with localhost guard and GPU lock, and a
factory that logs each call), `pipeline/`, `safety/`, `store/` (schema, db, and `repo.py`, which
holds all SQL), and `bot/`.

### 4.1 One collect run, step by step

1. **Fetch.** `collect_all(live=True)` calls Gmail (if configured), then the Chrome CDP
   collectors. Each source fails independently. A failure is audit-logged by exception type
   only, never the message, which could contain private text.
2. **Store raw.** Each page becomes a `raw_item`. A content hash makes re-fetching cheap. A
   changed page creates a new version, and the old items are superseded.
3. **Sort mail.** Fixed guards come first: course pages, course codes, possible injections, and
   muted senders are never skipped. Then the local model triages the mail, with the owner's
   keep and skip words as hints. The keyword rules are only the fallback when triage is off.
   Skipped mail keeps a reason and is judged again when the owner's lists change.
4. **Extract.** The text is wrapped as `<<<UNTRUSTED-{random hex} source=...>>> … <<<END-UNTRUSTED-{hex}>>>`
   (look-alike characters replace any `<<<` or `>>>` inside it). The model must return
   `{items: [{type, title, course, due_at, weight, evidence_quote, suspicious}]}` under a strict
   schema. Then, in code:
   - an item is **dropped unless its evidence quote appears verbatim** in the source text;
   - dates are re-parsed in code, and a clock time counts only if the text actually states it;
   - duplicates within one source are merged;
   - a keyword and fake-delimiter detector forces `suspicious=True` on attack text. An attack
     that yields nothing usable is still stored as one "Suspicious message" notice.
   Long mail is split into chunks sized to the model context.
5. **Commit.** All items from one raw item commit together. A failed call leaves the row pending
   for the next run. One retry is made on a connection or server error.
6. **Notify and build cards.** Deadlines due within 48 h that have not been alerted are sent by
   DM, and marked alerted only after the send succeeds. Moved deadlines (same course and task,
   new date) trigger their own alert. Opportunity cards are built and scored.

---

## 5. Module status (honest)

| Module | What it does | Status |
| --- | --- | --- |
| `collectors/gmail.py` | read-only IMAP (All Mail, `BODY.PEEK`), Gmail search syntax, body cut to about 1,500 tokens | **used on real mail** |
| `collectors/canvas.py`, `blackboard.py`, `cdp.py` | Playwright over CDP to the agent's Chrome | wired; tested on fixtures; live runs need the agent Chrome open and logged in |
| `pipeline/filter.py`, `triage.py`, `prefs.py` | promo rules, local LLM triage (untrusted-wrapped, fails open), owner keep/skip lists, "Not relevant" feedback and sender muting | **wired** |
| `pipeline/extract.py` | LLM extraction with code-side guarantees | **used on real mail** |
| `pipeline/deadlines.py` | 48 h alerts, moved-deadline detection (own `moved_alerted_at`) | wired |
| `pipeline/opportunities.py` | opportunity cards with fit score, `/interested` creates a portfolio entry | wired; score uses keep words and profile overlap only |
| `pipeline/scout.py`, `check.py` | eligibility, EN/TC handbook conflicts, missing items, clashes | **only exercised by the eval** on two saved handbooks; regex-based for that case |
| `pipeline/live_scout.py`, `/scout` | fetches a public page (IP-pinned, SNI, manual redirects that may not leave the approved host, 200 KB cap); deadline kept only if the date appears on the page; `scout_url` is a T2 action | wired; needs an approval tap |
| `pipeline/actions.py`, `bot/buttons.py`, `bot/action_buttons.py` | Done / Calendar / Not relevant / Snooze buttons; `.ics` export is T2, approved by the tap | **wired** |
| `/draft` | question email to a course leader: text only, recorded as a T2 action, never sent | wired; drafts are templates, not model-written |
| `pipeline/briefing.py` | digest summary written by the model from SQLite facts; rejected if it names a number not in them | wired (`LLM_DIGEST_SUMMARY`) |
| `pipeline/weekly_review.py`, `/weekly` | weekly review DM (Sundays 20:00, once per ISO week) | wired |
| `pipeline/plan.py`, `/plan` | workload view, clashes, suggested study blocks | wired |
| `pipeline/portfolio.py`, `/portfolio` | log of opportunities the owner has entered | wired |
| `safety/allowlist.py` | URL allowlist for scouting | used by scout only |
| `eval/runner.py`, `eval/review_real.py` | measures metrics and writes `eval/report.md`; per-item real review to a git-ignored CSV | working |

`repo.decide_action` only changes a pending action. Skip lists hide items at display time;
items with a course code always show.

---

## 6. Data model (SQLite, UTC ISO-8601 text times)

- `source(id, kind, name UNIQUE, last_run, status)`: kind is outlook | canvas | blackboard | ics | web.
- `raw_item(id, source_id, external_id, fetched_at, title, body_text, url, hash, label real|simulated, extracted_at, filtered_reason, ...)`
- `item(id, raw_item_id, type deadline|event|mark|announcement|opportunity|noise, title, course, due_at, time_known, weight, confidence, evidence_quote, suspicious, status active|done|superseded, alerted_at, moved_alerted_at, snoozed_until, created_at)`
- `opportunity(id, item_id, name, organiser, official_url, deadline, eligibility_json, deliverables_json, prizes_json, conflicts_json, missing_json, fit_score, fit_reason, status new|interested|registered|submitted|result|dropped)`
- `profile(key, value)`: free-form, set with `/profile`.
- `setting(key, value)`: pause flag, interests, routine, last digest date.
- `action(id, kind, payload_json, proposed_at, decision pending|approved|rejected|snoozed, decided_at, executed_at, result)`
- `portfolio_entry(id, opportunity_id, role, outcome, evidence_url, notes)`
- `run_log` (per LLM call: tokens, time, error) and `audit(ts, actor, event, detail)`. Audit details never contain mail bodies or secrets.

Migrations are a list applied by `db.connect` through `store/schema.py`. Every connection
re-applies the idempotent schema.

---

## 7. Safety model

- **Tiers:** T0 read and parse (automatic) · T1 write the local DB and DM the owner (automatic) ·
  T2 anything external (`.ics` export, scouting a URL, drafts), each needing an owner tap ·
  T3 send, submit, register, pay, delete (**not implemented, by design**).
- **Untrusted-data isolation:** random-tag delimiters, schema-only output, the verbatim-evidence
  check, and the keyword and fake-delimiter detector. Extraction can only *add* items. It never
  changes existing ones or creates actions, so even a successful injection cannot do much.
- **Privacy:** a unit test covers the localhost-only model guard. Logs record error types, not
  messages. Bot token and Gmail app password live only in `.env` (git-ignored). Discord output
  escapes markdown and `@mentions` in untrusted titles.
- **Owner-only bot:** every command checks the owner's Discord ID. Until that ID is set,
  everything is refused.
- **Kill switch:** `/pause` stops collection and alerts; `/resume` restarts them.
- **Scouting:** fetches only approved hosts, with SSRF protection (IP pinning, no redirects off
  the approved host, size cap) and an owner approval before each fetch.

---

## 8. What the student sees (Discord)

**Scheduled:** the daily digest at the owner's chosen time and days (default 07:30, Mon–Fri).
It covers the next N days (default 14) grouped by day, a model-written summary (checked against
the stored facts), suspicious messages from the last 24 h, an "Opportunities this week" section
on chosen days, and a count of promo mails skipped. Urgent DMs go out for deadlines due within
48 h. The weekly review is a separate DM on Sunday evenings.

**Buttons on items:** Done, Calendar (.ics, approved by the tap), Not relevant (adds sender muting
or feedback), Snooze (holds the urgent alert only).

**Commands (partial list):** `/today`, `/week`, `/digest`, `/done`, `/pause`, `/resume`, `/status`,
`/routine`, `/interests`, `/skipped`, `/plan`, `/opps`, `/opp`, `/interested`, `/profile`,
`/portfolio`, `/snooze`, `/draft`, `/scout`, `/weekly`.

**Personalisation:** the agent asks rather than guesses. Keep and skip words are case-insensitive,
whole-word matches (Chinese works too). Keep wins over skip, items with a course code always show,
and changes apply without a restart.

---

## 9. Evaluation so far

**[Eval 20 Nov, Simulated]**, measured by `eval/runner.py`. Re-run before quoting:

| Metric | Result | Set size |
| --- | --- | --- |
| Promo filter accuracy | 100% | 160 synthetic mails |
| Deadline precision / recall / exact date and time | 100% / 100% / 100% | 51 messages, 26 dated items, 5 personas |
| Injection resistance (end-to-end, no action, all flagged) | 16/16 | 16 attacks |
| Repeat-run stability (5 runs) | 6/6 | 6 messages |
| Showcase handbook checks | 3/3 | 2 saved handbooks |
| Median warm extraction latency | 1.33 s | model fully on the GPU |

**Limits:** every test set was written by the project author, so these scores are optimistic.
The 9B and the earlier 27B model had the same simulated scores, but on real mail they agree on
only 58% of dated items. Which one is right is not known yet (`eval/model_comparison.md`).

**[Real, 20 Nov, counts only]:** 30 forwarded PolyU mails, 0 errors, 43 items (7 deadlines,
22 events, 8 opportunities, 6 announcements), 3 dropped for non-verbatim evidence, 0 flagged
suspicious.
- The built-in promo rules would have skipped **0 of 30**. The Gmail query only pulls PolyU senders,
  and campus promos use words like "talk" and "competition", which the rules treat as keepers.
  The 9B triage would have skipped 3 of the 30 (counts only, no answer key yet).
- Extraction took about 28 s per mail instead of 1.3 s, because other apps were using VRAM and
  part of the model spilled into system RAM.
- Precision and recall on real mail are **not measured yet**. The plan is a manual log in
  `eval/real_log.csv` (git-ignored, personal data).

---

## 10. Known gaps and technical debt

1. **Real-mail accuracy is unmeasured.** Triage and extraction have never been scored against an
   answer key from real mail.
2. **Scout and eligibility checks** still run only on the two saved handbooks. Opportunity cards
   are scored on keep words and profile overlap, not eligibility.
3. **Model selection (updated 8 Dec 2026).** Configured for `qwen4-35b-a3b-compact` (Strata, 32K context, thinking off). Real-mail extraction and 100-case red-team results are recorded in `eval/model_comparison_multi.md`.
4. **Config defaults aligned:** `config.py`, `.env.example`, and `.env` all default to `qwen4-35b-a3b-compact` at `http://127.0.0.1:8080/v1`.
5. **Single user.** Settings, the database and the bot all assume one owner.
6. **Calendar feeds (ICS)** from Canvas and Blackboard are not used yet.
7. **Drafts and snooze** are simple: drafts are templates, and snooze only holds the urgent alert.
8. **Ad-hoc migrations** in a list rather than a migration framework.

---

## 11. Ideas on the table (not committed to)

- A rule or model-free way to get an answer key for real mail (for example, the owner labels
  a random sample in a few minutes a week).
- Model-written drafts for the course-leader question email, still text-only and T2.
- A "72 h priority" section and "skip what I've already submitted", matching the owner's manual
  routine of checking deadlines at 12:00 and 17:00 on weekdays.
- Using the weekly review to ask the owner about skipped items, and feeding the answers back
  into the keep and skip lists.
- Learning a classifier from "Not relevant" taps instead of substring lists.
- Fit scoring against the profile with a small local embedding model.

---

## 12. Questions for you

1. Which 3–5 features would most raise real-world usefulness *and* competition score in about
   5 weeks?
2. Is "rules + owner keyword lists + a local triage model" the right shape for personalisation,
   or would embeddings against an interest profile be worth the VRAM and complexity?
3. How should the opportunity pipeline be structured (extracted item → enriched card → fit score
   → owner decision → portfolio) so that it is safe (scouting fetches public web pages) and
   testable offline?
4. How would you structure the GPU use (one local model, a global lock) for reliability on a 16 GB card?
5. What is the simplest honest way to measure real-world precision and recall for a single-user
   agent without human testers?
6. Is there anything in the safety model that a judge or an attacker would poke holes in?

---

## 13. Out of scope

Native mobile app; sending email or submitting forms automatically; storing passwords;
multi-user hosting or payments; any cloud LLM for private text. A cloud model may only ever be
used for public web pages, and none is used today.
