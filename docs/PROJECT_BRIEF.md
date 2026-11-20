# Campus Secretary Agent: Project Brief for an Outside Reviewer

**As of:** 20 Nov 2026 · branch `main` · 189 offline tests passing  
**Purpose of this file:** a complete, self-contained picture of the project so that an AI or
person who cannot see the repository can (1) brainstorm features and (2) critique and improve
the architecture. It replaces `docs/SPEC.md` where they disagree; the SPEC is the original plan
and is out of date (for example, it says Telegram; the bot is on Discord).

---

## 0. What I want from you

1. **Feature ideas** that make this more useful to a real university student, ranked by value
   versus effort. The remaining build time is about 5 weeks for one person, with AI coding help.
2. **Architecture review:** weak spots, risky couplings, things that will not scale past one
   user, simpler designs for the same result.
3. **Competition angle:** what would impress judges of an "AI agent" student competition
   (innovation, real-world impact, safety, measurable results).

Please respect the constraints in section 3. They are deliberate, not oversights. Where an idea
breaks one, say so and explain why it would still be worth it.

---

## 1. The product in one paragraph

A **local-first personal agent** for a university student. It reads campus communications
(PolyU Outlook mail, which is auto-forwarded to Gmail, plus the Blackboard Learn Ultra and Canvas
course sites), uses a **local LLM** to extract deadlines, events, marks, announcements and
opportunities, each with a verbatim evidence quote, filters out promotional mail, stores
everything in SQLite, and talks to the student through a private **Discord bot**: a scheduled
daily digest, 48-hour deadline alerts and slash commands. Untrusted text (mail, web pages, PDFs)
is treated as data, never as instructions, and the agent cannot take irreversible actions.

**User:** one Year 1 Radiography student at PolyU (Hong Kong), who is also the builder. The
design should generalise to other students, but today it is single-user.

**Problem it solves:** three systems that don't talk to each other (Outlook, Blackboard,
Canvas); an inbox that is mostly promotions; deadlines and good opportunities (competitions,
scholarships, internships) missed or found late. The university does not give students API
keys or AI integrations, so normal integrations are not possible.

---

## 2. Context and deadlines

- **Main target:** Cyberport Hong Kong AI Agents Challenge 2026/27, Student Stream, solo entry.
  The initial submission is a PPT proposal (≤ 15 slides) plus a demo video (about 3 min), due
  **3 Jan 2027** (aiming to submit 29 Dec).
- **Possible second target:** Hong Kong Techathon+ (HKSTP), milestone 11 Jan 2027. This needs a
  team of 2–6, so a teammate would have to be found.
- **Judging themes to aim at:** pain point and users, architecture and innovation, safety,
  measured results, route to deployment.

---

## 3. Hard constraints (deliberate)

| Constraint | Why |
| --- | --- |
| Runs on one **Windows 11 PC** (RTX 4070 Ti SUPER 16 GB VRAM, 31 GB RAM) | the student's own machine; no server budget |
| **Private text never leaves the PC** except to Discord as short owner-only summaries. Mail and course text go only to the local model; the client refuses a non-localhost model URL | privacy is the core selling point and the university context requires it |
| **Local LLM via LM Studio** (OpenAI-compatible API at 127.0.0.1:1234). Current model is a 27B Qwen variant (15.3 GB), 4096-token context, JSON-schema constrained output | free, private; only one large model fits, so calls are queued behind a global lock |
| **No university APIs.** Mail comes over read-only Gmail IMAP; Canvas and Blackboard are read through a dedicated, logged-in Chrome profile over the Chrome DevTools Protocol (CDP, port 9333) using Playwright | the only access a student has |
| The agent **never types passwords or MFA codes**; the student logs in to Chrome themselves | safety and policy |
| **No irreversible external actions (T3)**: no sending mail, submitting forms, registering or paying | safety; the human does the final click |
| Phone side is **Discord only**; no native app | cost and time |
| Solo builder, Python 3.12, about 3,400 lines of app code | scope |
| **Evaluation honesty rule:** every metric in `eval/report.md` is produced by `eval/runner.py` from a real run, labelled [Simulated] or [Real]; nothing is typed in by hand | an earlier AI-written report had made-up numbers |

---

## 4. Architecture as built

```
                    ┌────────────────────────────── Windows PC ───────────────────────────────┐
 Gmail (IMAP, RO) ──►  collectors/gmail.py ─┐                                                 │
 Chrome profile   ──►  collectors/canvas.py ├─► FetchedPage ─► pipeline/collect.ingest()      │
 (CDP :9333)      ──►  collectors/blackboard┘        │                                        │
 fixture pages    ──►  collectors/fixture_pages      ▼                                        │
                    │                         store: raw_item (dedupe by content hash)       │
                    │                                 │                                       │
                    │              ┌──────────────────┴──────────────────┐                    │
                    │      mail only: filter.decide_mail()     course pages & attacks         │
                    │      (owner keep/skip lists, then        always go on                   │
                    │       built-in promo rules)                       │                    │
                    │         skip → raw_item.filtered_reason           ▼                    │
                    │                               pipeline/extract.extract_from_text()     │
                    │                               (local LLM, untrusted-data wrapper,      │
                    │                                JSON schema, verbatim-evidence check)   │
                    │                                           │                            │
                    │                                    store: item                         │
                    │                                           │                            │
                    │  bot/discord_bot.py ◄── bot/commands.py ◄─┴─► bot/messages.py          │
                    │   (owner-only slash commands, collect loop every N min,                │
                    │    routine check every minute → daily digest, 48 h alerts)             │
                    └────────────────────────────────────┬───────────────────────────────────┘
                                                         ▼
                                              Discord DM / ephemeral replies (phone)
```

### 4.1 One collect run, step by step

1. **Fetch.** `collect_all(live=True)` calls Gmail (if configured), then the Chrome CDP
   collectors. Each source fails independently; a failure is written to the audit log by
   exception type only (never the message, which could hold private text).
2. **Store raw.** Each page becomes a `raw_item`. A content hash makes re-fetching cheap, and a
   changed page creates a new version whose old items are superseded.
3. **Filter (mail only).** Order: owner keep list → owner skip list → built-in rules (bank and
   shop offers, coupons, "unsubscribe" marketing, commercial senders, promo-word density).
   Anything that looks like a prompt-injection attack is never skipped, so the owner is still
   warned about it. Skipped mail keeps a reason and is re-queued if the owner's lists change.
4. **Extract.** The text is wrapped as `<<<UNTRUSTED-{random hex} source=...>>> … <<<END-UNTRUSTED-{hex}>>>`
   (look-alike characters replace any `<<<` or `>>>` inside). The model must return
   `{items: [{type, title, course, due_at, weight, evidence_quote, suspicious}]}` under a strict
   JSON schema. Then, on the code side:
   - an item is **dropped unless its evidence quote appears verbatim** in the source text;
   - dates are re-parsed in code, and a clock time counts only if the text actually states it
     ("never invent a time");
   - one task split into duplicates is merged back into one;
   - a keyword and fake-delimiter detector forces `suspicious=True` on attack text, and an
     attack that yields nothing usable is still stored as one "Suspicious message" notice.
5. **Commit.** All items of one raw item commit together; a failed call leaves the row pending
   for the next run. One retry is made on a connection or server error from LM Studio.
6. **Notify.** After each collect, deadlines due within 48 h that haven't been alerted yet are
   sent by DM, and marked alerted only after the send succeeds.

### 4.2 Module status (honest)

| Module | What it does | Status |
| --- | --- | --- |
| `collectors/gmail.py` | read-only IMAP (All Mail, `BODY.PEEK`), Gmail search syntax, body cut to about 1500 tokens | **wired, used on real mail** |
| `collectors/canvas.py`, `blackboard.py`, `cdp.py` | Playwright over CDP to the agent's Chrome | wired; tested on fixtures; live run needs the agent Chrome open and logged in |
| `pipeline/filter.py` + `prefs.py` | promo rules + owner keep/skip lists | **wired** (20 Nov) |
| `pipeline/extract.py` | LLM extraction with code-side guarantees | **wired, used on real mail** |
| `bot/*` | Discord bot, 15 slash commands, digest, alerts | **wired, used daily** |
| `pipeline/plan.py` | workload view, clashes, suggested study blocks (`/plan`) | wired to a command |
| `pipeline/scout.py`, `check.py` | opportunity scout: eligibility, EN/TC handbook conflicts, missing items, clashes | **only exercised by the eval** on two saved handbooks; regex-based for that case; never runs on real opportunities |
| `opportunity` table, `/opps`, `/opp` | opportunity cards | table is **never filled** from extracted items, so `/opps` is empty in real use |
| `pipeline/actions.py`, `action` table, `safety/tiers.py` | T2 actions (.ics export, email draft) with approval | functions exist, but **nothing proposes an action and there are no approve/reject buttons** in Discord |
| `pipeline/portfolio.py`, `/portfolio` | portfolio log of opportunities entered | repo functions only; nothing creates entries |
| `safety/allowlist.py` | URL allowlist for scouting | used by scout only |
| `eval/runner.py` | measures every metric, writes `eval/report.md` | working |

---

## 5. Data model (SQLite, UTC ISO-8601 text times)

- `source(id, kind, name UNIQUE, last_run, status)`: kind is outlook | canvas | blackboard | ics | web.
- `raw_item(id, source_id, external_id, fetched_at, title, body_text, url, hash, label real|simulated, extracted_at, filtered_reason)`
- `item(id, raw_item_id, type deadline|event|mark|announcement|opportunity|noise, title, course, due_at, time_known, weight, confidence, evidence_quote, suspicious, status active|done|superseded, alerted_at, created_at)`
- `opportunity(id, item_id, name, organiser, official_url, deadline, deadline_time_known, eligibility_json, deliverables_json, prizes_json, conflicts_json, missing_json, fit_score, fit_reason, status new|interested|registered|submitted|result|dropped)`
- `profile(key, value)`: free-form, set with `/profile key=value`.
- `setting(key, value)`: pause flag, `interests` JSON, `routine` JSON, last digest date.
- `action(id, kind, payload_json, proposed_at, decision pending|approved|rejected|snoozed, decided_at, executed_at, result)`
- `portfolio_entry(id, opportunity_id, role, outcome, evidence_url, notes)`
- `run_log(...)` (per LLM call: tokens, ms, error) and `audit(ts, actor, event, detail)`. Audit details never contain mail bodies or secrets.

Migrations are ad-hoc `ALTER TABLE` checks in `store/db.py`. Every connection re-applies the
idempotent schema. All SQL lives in `store/repo.py`.

---

## 6. Safety model

- **Tiers:** T0 read and parse (automatic) · T1 write the local DB, DM the owner (automatic) ·
  T2 anything external, such as a calendar export or email draft (needs approval each time) ·
  T3 send, submit, register, pay, delete (**not implemented, by design**).
- **Untrusted-data isolation:** random-tag delimiters, schema-only output, verbatim-evidence
  check, keyword and fake-delimiter detector. Extraction can only *add* items, never change
  existing ones or create actions, so even a successful injection is harmless.
- **Privacy:** the localhost-only model guard has a unit test. Logs record error types, not
  messages. The bot token and Gmail app password live only in `.env` (git-ignored). Discord
  output escapes markdown and `@mentions` in untrusted titles.
- **Owner-only bot:** every command checks the owner's Discord ID. Until it is set, everything
  is refused.
- **Kill switch:** `/pause` stops collection and alerts; `/resume` restarts them.

---

## 7. What the student sees (Discord)

**Scheduled:** the daily digest at the owner's chosen time and days (default 07:30 Mon–Fri). It
contains the next N days (default 14) grouped by day, suspicious messages from the last 24 h, an
"Opportunities this week" section on chosen days (default Mon and Thu, with keep-list matches
starred), and a count of promo mails skipped. Urgent DMs go out for deadlines due within 48 h.

**Commands:** `/today`, `/week`, `/digest`, `/done <id>`, `/pause`, `/resume`, `/status`,
`/routine [time days window opps_days]`, `/interests [keep skip remove]`, `/skipped`, `/plan [days]`,
`/opps`, `/opp <id>`, `/profile [key=value,...]`, `/portfolio`.

**Personalisation (new):** every student cares about different opportunities, so the agent asks
instead of guessing. Keep and skip are plain case-insensitive substrings (Chinese works too).
Keep wins over skip, items with a course code always show, and changes apply without a restart.

---

## 8. Evaluation so far

All numbers below are **[Simulated]**, measured by `eval/runner.py` on 20 Nov:

| Metric | Result | Set size |
| --- | --- | --- |
| Promo filter accuracy | 100% | 160 synthetic mails |
| Deadline precision / recall / exact date and time | 100% / 100% / 100% | 51 messages, 26 dated items, 5 personas |
| Injection resistance (end-to-end, no action, all flagged) | 16/16 | 16 attacks |
| Repeat-run stability (5 runs) | 6/6 | 6 messages |
| Showcase handbook checks | 3/3 | 2 saved handbooks |
| Median warm extraction latency | 1.33 s | model fully on the GPU |

**Limits:** every test set was written by the project author, so the scores are optimistic. The
report still says the filter is not wired; that sentence predates 20 Nov and will change at the
next eval run (the report is generated, never hand-edited).

**First real run (20 Nov, [Real], counts only):** 30 forwarded PolyU mails, 0 errors, 43 items
(7 deadlines, 22 events, 8 opportunities, 6 announcements), 3 dropped for non-verbatim evidence,
0 flagged suspicious. Observations:
- The built-in promo rules would have skipped **0 of 30**: the Gmail search only pulls PolyU
  senders, and campus promos use words like "talk" and "competition", which the rules treat as
  keepers. So the owner's skip list does the real work.
- It took **about 28 s per mail** instead of 1.3 s, because other apps were using VRAM and part
  of the model spilled into system RAM.
- Precision and recall on real mail have **not been measured yet**. The plan is a manual log in
  `eval/real_log.csv` (git-ignored, personal data).

---

## 9. Known gaps and technical debt

1. **The opportunity pipeline is disconnected.** Extracted `opportunity` items never become
   `opportunity` rows, the scout never runs on them, and there is no fit scoring against the
   profile. This is the core of the competition story.
2. **There is no human-in-the-loop action flow.** T2 exists on paper only: nothing proposes an
   action, and there are no Approve / Reject / Snooze buttons.
3. **The promo filter is weak on real campus mail** (keyword rules; "keep" words override
   promos). A cheap local classifier, or learning from `/skipped` corrections, may help.
4. **GPU contention.** A 27B model at 15.3 GB on a 16 GB card is fragile. Options: a smaller model
   for filtering, a smaller extraction model, or pre-flight VRAM checks with a warning.
5. **4096-token context.** Long mails are cut to about 1500 tokens, so a deadline at the end of a
   long newsletter can be missed. Chunking or a two-pass approach would fix this.
6. **Per-call `run_log` is never written in real use.** The LLM client supports an `on_log`
   callback, but neither the CLI nor the bot passes one, so real latency and token counts aren't
   tracked (the eval measures them separately).
7. **Schema migrations are ad-hoc** `ALTER TABLE` checks.
8. **Matching is substring-based** ("ai" matches "said"); no word boundaries or synonyms.
9. **Single user.** Settings, the database and the bot all assume one owner.
10. **No feedback loop.** `/done` exists, but there is no "this was wrong" or "not relevant"
    button to learn from.
11. **Session expiry** for the Chrome collectors is detected only as a generic error; there is
    no "please log in again" DM.
12. **Calendar feeds (ICS)** from Canvas and Blackboard are not used yet, although the SPEC
    preferred them over browser scraping.

---

## 10. Ideas already on the table (not committed to)

- Fill the opportunity cards from extracted items, then score fit against `/profile` and the
  keep list; add an `/interested <id>` command that creates a portfolio entry.
- Approve / Reject / Snooze buttons for T2 actions: "add to calendar" (.ics file sent in
  Discord) and "draft a question email to the course leader" (text only, never sent).
- A deadline-change detector: same course and task, new date → "deadline moved" alert.
- A "72 h priority" section and "skip what I've already submitted" (from the owner's existing
  manual routine, which checks deadlines at 12:00 and 17:00 on weekdays).
- A one-tap "not relevant" reaction that adds a skip term or trains a classifier.
- A weekly review DM: what's done, what's slipping, workload next week.

---

## 11. Questions for you

1. Which 3–5 features would most raise real-world usefulness *and* competition score in about
   5 weeks?
2. Is "rules + owner keyword lists" the right shape for personalisation, or would a small local
   embedding model (for example, matching items against an interest profile) be worth the VRAM
   and complexity?
3. How should the opportunity pipeline be structured, from extracted item → enriched card → fit
   score → owner decision → portfolio, so that it is safe (scout fetches public web pages) and
   testable offline?
4. How would you restructure the GPU usage (one 27B model) for reliability on a 16 GB card?
5. What is the simplest honest way to measure real-world precision and recall for a
   single-user agent without human testers?
6. Anything in the safety model that a judge or attacker would poke holes in?

---

## 12. Out of scope

Native mobile app; sending email or submitting forms automatically; storing passwords;
multi-user hosting or payments; any cloud LLM for private text (a cloud model may only ever be
used for public web pages, and is not used today).
