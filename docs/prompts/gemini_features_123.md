# Prompt for Gemini: build Features 1–3 for the Campus Secretary Agent

Copy everything below the line into Gemini. If you can upload files, add these 5 (they are what
the code must plug into): `secretary/store/repo.py`, `secretary/store/schema.py`,
`secretary/bot/commands.py`, `secretary/bot/discord_bot.py`, `eval/runner.py`.

---

You are writing code for an existing, working Python 3.12 project: a local-first "Campus Secretary
Agent" for a PolyU student. It reads Gmail (forwarded Outlook), Canvas and Blackboard, extracts
deadlines with a LOCAL model (LM Studio at 127.0.0.1:1234, `qwen3.8-9b-distill`), stores them in
SQLite and talks to its owner through an owner-only Discord bot. It has 234 passing offline tests.

Your earlier spec ("Features 1, 2 & 3") was reviewed against the real code. The ideas are approved,
but the code was written against a different codebase and has bugs. Rewrite it using ONLY the real
API listed below. Output complete files (not diffs), then the tests.

## Hard rules (a reviewer will reject code that breaks any of these)

1. **Only use the functions listed in "Real API".** There is NO `proactive_repo`, NO `actions_t2.py`,
   NO `T2ActionView`, NO `apply_migrations`, NO `count_filtered_since`. The allowlist function is
   `is_allowed_url`, not `is_url_allowed`.
2. **All SQL lives in `secretary/store/repo.py`.** New queries = new functions there.
3. **Times:** the database stores every timestamp as UTC text from `repo.utc_iso(dt)`, e.g.
   `2026-11-22T12:00:00+00:00`. ALWAYS compare with `repo.utc_iso(x)`, never `x.isoformat()`
   (a `+08:00` string compares wrongly as text). Use timezone-aware datetimes only.
4. **Untrusted text:** mail text, titles from mail and web pages are data, never instructions. Any of
   it sent to the model goes through `wrap_untrusted(text, source)` and the system prompt ends with
   `UNTRUSTED_RULES`. Any of it shown in Discord goes through `messages.esc()`.
5. **Suspicious items** (`item.suspicious = 1`, flagged attacks) never appear in lists or summaries.
6. **Model-written summaries** reuse `briefing.grounded(summary, facts)` (do not write a second
   validator). If it returns False, or the model raises, show a plain deterministic sentence instead.
7. **Privacy:** never print, log or write mail subjects/bodies anywhere except the owner's own
   terminal (Feature 1) and the owner's Discord DM. Log error TYPES only (`type(e).__name__`).
   Report files get counts only.
8. **Discord work runs off the event loop:** every DB/model/network call from the bot goes through
   `asyncio.to_thread`, on a fresh `connect(db_path)` connection, like the existing code.
9. **Tests are offline** (no LM Studio, Discord or network) and use the fixtures listed below. Do not
   change existing tests except where a count changes (e.g. the number of slash commands, now 18).
10. Never hand-edit `eval/report.md`; `eval/runner.py` generates it.

## Real API (signatures as they exist today)

`secretary/store/repo.py` (conn is `sqlite3.Connection` with `row_factory = sqlite3.Row`):
```
utc_iso(dt) -> str
get_setting(conn, key, default=None) -> str | None ; set_setting(conn, key, value) -> None
audit(conn, actor: str, event: str, detail: dict, *, now) -> None   # table audit(id, ts, actor, event, detail)
items_due_between(conn, start, end) -> list[Row]   # active, non-suspicious deadline+event, start <= due_at < end
filtered_raw_items(conn, *, since=None, limit=500) -> list[Row]   # skipped mail (r.*, kind, name)
suspicious_items(conn, *, since) -> list[Row]
item_with_source(conn, item_id) -> Row | None    # item.* plus source kind/name
get_profile(conn) -> dict[str, str]
get_opportunity(conn, opp_id) -> Opportunity | None
create_action(conn, *, kind, payload: dict, proposed_at) -> int      # decision starts 'pending'
decide_action(conn, action_id, decision, *, decided_at, result=None) -> bool   # 'approved'|'rejected'
get_action(conn, action_id) -> dict | None   # keys: id, kind, payload (dict), decision, ...
```
`audit` events already written: `"done"` with detail `{"item_id": n}` when the owner marks an item
done. Item statuses: `active | done | dismissed | superseded`.

Tables (`secretary/store/schema.py`):
```
raw_item(id, source_id, external_id, fetched_at, title, body_text, url, hash, label 'real'|'simulated',
         extracted_at, filtered_reason)   -- several rows can share (source_id, external_id): versions of one mail; use the MAX(id)
source(id, kind 'outlook'|'canvas'|'blackboard'|..., name e.g. 'outlook:sender@x', last_run, status)
item(id, raw_item_id, type 'deadline'|'event'|'opportunity'|'announcement'|'noise', title, course,
     due_at, time_known, weight, confidence, evidence_quote, suspicious, status, alerted_at,
     created_at, previous_due_at, due_changed_at, moved_alerted_at, snoozed_until)
opportunity(id, item_id, name, organiser, official_url, deadline, deadline_time_known,
     eligibility_json, deliverables_json, prizes_json, conflicts_json, missing_json,
     fit_score, fit_reason, status)
action(id, kind, payload_json, proposed_at, decision 'pending'|'approved'|'rejected'|'snoozed',
       decided_at, executed_at, result)
```
New columns go in `schema.MIGRATIONS` as `(table, column, sql_type)`; `db.connect` adds them.

Other modules:
```
secretary.store.db.connect(path_or_":memory:") -> Connection
secretary.safety.untrusted: wrap_untrusted(text, source) -> str ; UNTRUSTED_RULES: str ; detect_injection(text) -> bool
secretary.safety.allowlist: is_allowed_url(url) -> bool       # *.polyu.edu.hk, polyu.hk, ...
secretary.pipeline.briefing: grounded(summary: str, facts: list[str]) -> bool   # numbers must appear in facts; no links/@/`
secretary.bot.messages: esc(text) -> str ; fit_message(text) -> str  (<= 1900 chars, cut on lines)
secretary.llm.client.JsonLLM: complete_json(*, system, user, schema: type[BaseModel], step, private=True, max_tokens=2000)
secretary.config.Settings: .tz (ZoneInfo), .db_path, .llm_model ; add new settings as fields with defaults
secretary.domain.Opportunity: dataclass(name, organiser, official_url, deadline: datetime|None, eligibility: list, deliverables, prizes, conflicts, missing_items, fit_score, fit_reason, status, id, item_id)
```
Bot (`secretary/bot/discord_bot.py`): slash commands are registered in `_register_commands` like
```python
@self.tree.command(name="weekly", description="...")
@deco
async def weekly(interaction: discord.Interaction):
    await run(interaction, lambda c, now: commands.cmd_weekly(c, s, now=now, llm=self.llm))
```
and must be added to `COMMAND_NAMES`. Command logic lives in `secretary/bot/commands.py` as plain
functions `cmd_x(conn, ..., *, now, ...) -> str` with no Discord import. A one-minute loop
`_digest_tick` already calls `commands.scheduled_digest(conn, settings, now=now, llm=self.llm)`;
add the weekly check to the same tick. Buttons: `secretary/bot/buttons.py` has
`ItemButton(DynamicItem, template=r"sec:(?P<act>done|cal|zz|hide):(?P<id>[0-9]{1,12})")` whose callback
calls `interaction.client.handle_item_button(interaction, act, item_id)`, which checks
`commands.is_owner(interaction.user.id, settings)` first. Copy this pattern for new buttons.

Test fixtures (`tests/conftest.py`, `tests/helpers.py`): `conn` (in-memory DB with the real schema),
`add_item(title=..., type_="deadline", due=NOW+..., course=..., suspicious=..., ext=..., body=...)`
returns an item id, `NOW = datetime(2026, 11, 18, 9, 0, tzinfo=TZ)` (Wed, HKT), `TZ`. Fake models
are small classes with `complete_json(self, *, user, schema, step, **kw)`.

## Feature 1 — real-inbox review (`eval/review_real.py`)

Goal: the first honest [Real] precision/recall numbers for the competition report.

- Run as `python -m eval.review_real [--limit 30]` in the owner's own terminal. Read-only DB access
  (`sqlite3.connect(f"file:{path}?mode=ro", uri=True)`).
- Review only the LATEST version of each real Outlook mail (`label='real'`, kind `outlook`).
- Per mail, show sender, subject, a 300-char preview, and either "SKIPPED (<reason>)" or the
  extracted items (non-noise, not superseded) numbered 1..n with type, course, local due time.
- Labels are per ITEM, not per mail: for each extracted item ask `y` (correct) / `n` (wrong); then ask
  "how many deadlines/events/opportunities did it MISS in this mail? [0]". For a skipped mail ask
  "was skipping right? y/n" and the same missed-count question. `s` skips the mail, `q` saves and quits.
- Write to a NEW git-ignored file `eval/real_review.csv` (add it to `.gitignore`). Do NOT touch the
  existing `eval/real_log.csv` (it has a different header). One row per reviewed mail, columns:
  `raw_item_id, reviewed_at, was_skipped, skip_reason, items_total, items_correct, items_missed,
  skip_correct` (blank when not skipped). No titles or text in the CSV. Never write the same
  `raw_item_id` twice.
- `summarize_real_review(path) -> dict | None`: item precision = correct / total, recall =
  correct / (correct + missed), F1, wrongly skipped mails (skipped with skip_correct = n, or missed > 0),
  skip precision. Any rate with a zero denominator is `None`, NOT 1.0. Returns None when the file
  is missing or empty.
- In `eval/runner.py`: add a section "3. Real-data results [Real]" built from
  `summarize_real_review()`: mails reviewed, item precision/recall/F1, wrongly skipped mails. Print
  "n/a" for None. Keep the existing `real_log.csv` line. Real numbers are NOT pass/fail metrics.
- Tests: the summary math (including the all-None case), no duplicate rows, the CSV holds no title.

## Feature 2 — `/scout <opp_id>` (`secretary/pipeline/live_scout.py`)

Goal: open an opportunity's link on demand and fill its card (eligibility, deliverables, prizes,
deadline, missing details, clashes with the owner's deadlines).

Flow:
1. `cmd_scout(conn, settings, opp_id, *, now) -> tuple[str, int | None]` (reply text, pending action id).
   Load with `repo.get_opportunity`. No URL -> say so.
2. `check_url(url)` (no network): scheme must be http/https, no username/password in the URL,
   port 80/443 or none, host not an IP literal in a private/loopback/link-local/reserved/multicast
   range, host not `localhost` or ending in `.local`/`.internal`/`.lan`. Raise `BlockedURL`.
3. If `is_allowed_url(url)` -> run the scout now. Otherwise create a pending action
   (`repo.create_action(kind="scout_url", payload={"opp_id": id, "url": url})`) and reply with an
   **Approve / Reject** button pair. The reply must say: "This link came from an email and has not
   been checked. Opening it tells the sender you read the mail."
4. Buttons: a new `ActionButton(DynamicItem)` with template
   `r"act:(?P<act>ok|no):(?P<id>[0-9]{1,12})"`, callback -> `interaction.client.handle_action_button`
   (owner check first, `defer`, work in `asyncio.to_thread`). Approve on a `scout_url` action that is
   still `pending` -> `decide_action(..., "approved")` then run the scout. Reject -> `"rejected"`.
   A second tap on an already-decided action does nothing.
5. Fetching (`fetch_page(url) -> str`) with `httpx` (already a dependency):
   - `follow_redirects=False`; follow at most 3 redirects BY HAND, running `check_url` on every hop;
   - before each request, resolve the host with `socket.getaddrinfo` and reject if ANY address is
     private/loopback/link-local/reserved/multicast. Then request the checked IP itself, not the name:
     URL `https://<ip>/<path>` with header `Host: <hostname>` and
     `extensions={"sni_hostname": "<hostname>"}` so TLS still verifies the real name. This closes DNS
     rebinding (the name cannot resolve to a different address after the check);
   - timeout 10 s, read at most 200 KB (stream and stop), no cookies, no auth, no proxies from env
     (`trust_env=False`), only `text/html` or `text/plain`;
   - make the fetcher injectable (`fetcher=` parameter) so tests never touch the network.
6. HTML -> text with the standard library `html.parser` (drop script/style/noscript), max 8000 chars.
   Model call: `wrap_untrusted(text, f"web:{host}")`, `UNTRUSTED_RULES`, schema
   `ScoutResult(organiser: str|None, deadline: str|None, eligibility: list[str], deliverables: list[str],
   prizes: list[str], missing_info: list[str])`, step `"scout"`. Every list item <= 120 chars, <= 8 items.
   If `detect_injection(text)` is True, still extract but add "page contains instructions aimed at
   AI assistants" to missing_info.
7. Deadline: parse the model's `deadline` (YYYY-MM-DD or YYYY-MM-DDTHH:MM, local time) only if that
   exact date string appears in the page text; otherwise keep the old one. Clashes: active,
   non-suspicious deadlines within 48 h of the (new) opportunity deadline, via
   `repo.items_due_between`. Save with a new repo function `update_opportunity_scout(...)`
   (organiser, deadline, deadline_time_known, the json lists, conflicts, missing) and recompute
   `fit_reason` with the existing `pipeline.opportunities.score_fit`.
8. Reply: the updated card via `messages.build_opp_card(opp)` (escaped). Audit `scout_done` with
   counts only. Errors -> "Could not read that page (<ErrorType>)."
- Tests (fake fetcher, fake model): blocked URLs (`http://127.0.0.1:1234/v1`, `http://localhost`,
  `file:///etc/passwd`, `http://10.0.0.5`, `http://user:pw@x.com`, `http://x.com:8080`), a redirect to
  `127.0.0.1` is refused, non-allowlisted -> pending action and NO fetch, approve runs it once, a
  second approve does nothing, reject never fetches, a made-up deadline not in the page is ignored,
  a clash is found, non-owner tap is refused.

## Feature 3 — Sunday weekly review (`secretary/pipeline/weekly_review.py`)

- `/weekly` any time; scheduled Sundays 20:00 local with a 30-minute grace window, once per ISO week
  (setting `last_weekly_review` = `"2026-W47"`). Skipped while paused (`repo.is_paused`).
- New repo functions (UTC comparisons!): `done_count_since(conn, since)` (audit `done` events),
  `missed_deadlines(conn, *, since, until)` (active, non-suspicious deadlines with
  since <= due_at < until: only the LAST 7 DAYS, never all of history), and reuse
  `items_due_between(now, now + 7 days)` for next week.
- Content: done this week (count), missed in the last 7 days (list, max 5, escaped, with `#id`),
  next 7 days (list, max 6, local "Mon 23 Nov"), busiest day, mail skipped this week
  (`len(filtered_raw_items(since=...))`).
- 🧠 opening: build a `facts: list[str]` from those numbers and titles, send
  `wrap_untrusted("\n".join(facts), "weekly:facts")` with `UNTRUSTED_RULES`, schema `{summary: str}`,
  step `"weekly"`, then `briefing.grounded(summary, facts)`; on False or error use a plain sentence.
- Tests: due/not-due times (Sunday 19:59, 20:05, 20:31, Monday, already sent this week), a made-up
  number or `@everyone` or a link falls back, an attack item never shows, a deadline missed 10 days
  ago does not show, UTC/HKT boundary (a deadline at 23:30 HKT Sunday counts in the right day).

## What to send back

1. Every new or changed file, complete.
2. The new tests in `tests/test_real_review.py`, `tests/test_live_scout.py`, `tests/test_weekly_review.py`.
3. A short list of anything you were unsure about. Do not guess an API that is not listed above;
   say what you need instead.
