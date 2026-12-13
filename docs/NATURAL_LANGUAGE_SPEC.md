# Natural-language commands (no "/" needed) — spec, 11 Dec 2026

Goal: a student never has to learn a slash command. Plain sentences (EN / 繁中 / Cantonese) work in
the dashboard **Ask** chat *and* in a Discord DM to the bot. Slash commands stay as shortcuts.

All safety rules in `CLAUDE.md` §3 still hold. Nothing here adds a new action type, a new outbound
path, or lets text from mail/LMS/PDF/model output pick recipients, URLs or settings.

---

## Part A — close the chat gaps (so chat can do what slash commands do)

Today the chat router (`secretary/chat/intents.py`, `secretary/chat/service.py`) has no way to do
these, so they are slash-only:

| Slash command | What is missing in chat | New / changed intent (tier) |
|---|---|---|
| `/routine days window opps_days` | only `digest_time` is editable | extend `UpdatePreferencesIntent` with `digest_days: str|None`, `window_days: int|None (1–60)`, `opps_days: str|None`; executes via `commands.cmd_routine(...)` (already called at service.py ~L841 for time only). "Show my routine" with no change → shows `build_routine_text`. (T0/T1) |
| `/pause`, `/resume` | none | `PauseAgentIntent(paused: bool)` → same repo call the slash command uses. (T1) |
| `/status` | none | `AgentStatusIntent` → `commands` status text. (T0) |
| `/digest`, `/weekly` | none | `ShowDigestIntent(kind: "daily"|"weekly")` → returns the digest / weekly-review **text** in the chat reply (does not mark it as the scheduled send). (T0) |
| `/opp <id>` | none | `ShowOpportunityIntent(opp_id, title_hint)` → resolve with `resolve_opp_id`, show the card text. (T0) |
| `/interested <id>` | none | `MarkInterestedIntent(opp_id, title_hint)` → same function as the slash command. (T1) |
| `/profile`, `/portfolio` | none | `ShowProfileIntent(kind: "profile"|"portfolio")` read-only. Profile *edits* stay slash-only for now. (T0) |
| `/skipped` | none | `ShowSkippedIntent` → same text as the slash command. (T0) |
| `/audit` | keyword "audit" currently routes to compliance | `ShowAuditIntent(item_id, title_hint)`; keep "PDPO / privacy / compliance" → compliance report. (T0) |

Rules for Part A:
1. Reuse the existing `commands.cmd_*` / `repo` functions. Do not copy logic.
2. Add each new intent to: the `IntentUnion`, `tier_for_intent`, `_IntentName` + `FlatIntentCall`
   (flat, grammar-safe fields only — no nested objects) + `to_envelope`, the router system prompt
   (`build_intent_router_system_prompt`, one short example line each, EN + Cantonese), and the
   keyword fallback `_heuristic_route` (EN + 中文 keywords, e.g. "pause", "暫停", "status", "狀態",
   "digest every weekday", "每日摘要", "look ahead 10 days", "睇多10日").
3. Validate model output exactly like `digest_time`: bad values become `None` (no change), never an
   error that echoes model text.
4. Day strings go through `prefs.parse_days` (accepts mon-fri, mon,thu, daily, weekdays, weekends).
   Add Chinese aliases in the *chat* layer only: 星期一…星期日 / 週一…週日, 平日/工作日 → mon-fri,
   週末 → sat-sun, 每日 → daily.
5. Every change is written with `repo.audit(...)` (cmd_routine already does).

### A2 — profile edits by chat (added 11 Dec)

`UpdateProfileIntent(field, value)` (T1), e.g. "I'm a year 3 BME student", "my GPA is 3.6",
"我讀緊 Year 2", "add AI and robotics to my interests". "Show my profile" stays read-only.

1. **Fixed field allowlist** (the keys the code reads): `name`, `programme`, `major`, `department`,
   `degree_level`, `year`, `gpa`, `interests`, `role`, `full_time`, `institution`. Anything else →
   "I can't store that field" (no write).
2. **The value must come from the owner's own words**: after the model picks field + value, accept
   it only if the normalised value appears in the user text (case-insensitive substring; for
   `year`, a digit 1–6 present in the text; for `full_time`, true/false from words like
   "full-time/part-time/全職/兼讀"). Otherwise no write, and ask the owner to say it plainly.
   This stops the model inventing a GPA or a name.
3. Validate: `gpa` 0–4.3, `year` 1–6, every value ≤ 80 chars, `detect_injection(value)` → reject.
   `interests` with "add" appends (deduplicated), otherwise replaces.
4. Reuse `repo.set_profile` + `rescore_all`, `repo.audit(conn, "owner", "profile", {"field": ...})`
   (log the field name, not the value). Reply: "Saved: year = 3. Opportunity fit scores updated."
5. Keyword fallback: "my name is …", "I'm year N", "我讀 Year N", "GPA", "major is …" — same
   verbatim rule. Up to 3 fields in one message.

Tests: "my GPA is 3.6" → saved; model returns gpa 4.0 for "my GPA is good" → refused;
"set my bank to X" → field refused; value with an injection phrase → refused; audit has no value.

## Part B — natural language in Discord

`secretary/bot/discord_bot.py` currently has `Intents.none()` + `guilds`, and no `on_message`.

1. Enable `intents.dm_messages = True` (not privileged). **Do not** enable `message_content`.
   Discord delivers message text for DMs to the bot and for messages that @mention the bot without
   the privileged intent. Also enable `guild_messages` so @mentions arrive; strip the mention.
2. `on_message`: ignore bots and self; ignore anything that is not a DM and does not mention the bot;
   ignore non-owner users silently (log the user id only, as `_run_owner_command` does); ignore
   empty text; cap input at 2 000 chars; simple per-owner rate limit (e.g. 10 messages / minute).
3. Route through the **same** `UnifiedChatService` the dashboard uses (build one in `SecretaryBot`
   with the bot's `settings`, `llm`, `db_path`). Use `parse_intent` then branch on
   `tier_for_intent` — mirror `chat/agui_stream.py`, do not invent a second router:
   - **T0/T1 safe** → `execute_safe_intent`; reply with `fit_message(text)`. Show item buttons
     (`bot/buttons.item_view`) when the result lists items, if that is easy; otherwise text only.
   - **T2 approval** (export_calendar, export_study_plan, stage_draft, scout_opportunity) → resolve
     the target exactly as agui_stream does (fail closed with the same "Which item do you mean?"
     text), `approval_broker.propose(...)`, then send an approval card: the `diff_summary` line +
     **Approve** / **Cancel** buttons (`discord.ui.View`, owner-only `interaction_check`,
     timeout = broker TTL). Approve → `verify_and_consume` → `execute_approved_t2`; deliver the
     `.ics` as a file attachment, the draft as a code block. Cancel → disable the buttons.
     Use a bot-local `ApprovalBroker(policy_version=settings.policy_version)`.
     `AutomationBiasGuardError` → reply asking for a second deliberate tap (same wording as web).
   - **T2S send_email** → do **not** send from Discord. Reply: "Sending email needs the desktop
     app's Ask chat, so you can check the exact To/Cc/body. I can draft it here instead — say
     'draft it'." (CLAUDE.md: only `chat/service.py` may import the sender; the bot must not.)
   - **T3** → same refusal + safe alternative text as the dashboard.
4. All blocking work in `asyncio.to_thread`, own SQLite connection, as the slash commands do. Never
   log message text, only intent names and exception type names.
5. Reply in the user's language (`envelope.reply_language`). Show `typing()` while working.
6. Update the bot's help / `/status` text and `README.md` with one line: "You can just DM me in
   plain words, e.g. 'what's due this week', 'snooze the lab report till Friday', '每日摘要改做平日'".

## Part C — tests (offline, no Discord / Strata)

New `tests/test_chat_settings_intents.py` and `tests/test_discord_nl.py`:
- keyword fallback routes: "send my digest on weekdays only" → days mon-fri; "look ahead 10 days"
  → window 10; "每日摘要改做星期一同四" → mon,thu; "pause" / "暫停" → paused; "status" → status.
- model output with an invalid window (99) or junk days → no change, no exception.
- routine change is saved and audited; "what's my routine" shows it unchanged.
- Discord: fake `discord.Message` objects (simple stand-in classes, no network):
  non-owner ignored; guild message without mention ignored; owner DM "what's due today" → reply;
  T2 request creates a card and **does not** execute until Approve; Approve twice → second refused
  (replay); send_email in DM → redirect text and the mail client is never called; T3 → refusal.
- `tests/test_no_console_windows.py` and the existing suite still pass.

## Out of scope

`/timetable` upload by chat (file attachment), sending email from Discord.

## Addendum (13 Dec) — settings, logs, grades and sites by chat

Built on branch `claude/portal-reader-sites-canvas`. Same router for the Ask chat and Discord DMs.

| Words (examples) | Intent | Tier |
| --- | --- | --- |
| "show my settings", "what model am I using", "is egress blocking on" | `ShowSettingsIntent(name?)` | T0 |
| "set digest time to 07:30", "turn egress blocking off" | `ChangeSettingIntent(name, value)` | T2 card (old and new value; "Safety setting." on safety ones) |
| "show recent errors", "show the audit log for canvas", "privacy report", "why didn't the Canvas run work" | `ShowLogsIntent(scope, site?, days)` | T0 |
| "what are my grades" | `ShowGradesIntent(course?)` | T0 |
| "show my sites" | `ListSitesIntent` | T0 |
| "turn off Blackboard" | `ToggleSiteIntent(name, enabled)` | T1 (undoable) |
| "add my eStudent https://..." (exact address typed, site opens only that host) | `AddTypedSiteIntent(name, url)`, built by code only | T1, no card |
| "add Canvas for CityU" (address worked out from a preset) | `AddSiteIntent(name, url, preset, hosts)` | T2 card |
| "change the page limit for Canvas to 60", "add host X to Canvas" | `EditSiteIntent(name, field, value)` | T2 card |
| "remove site Blackboard" | `RemoveSiteIntent(name)` | T2 card |
| "what can you do" | `GeneralHelpIntent(topic="capabilities")` | T0 |

Rules:
- The change intents are built only by `chat/admin_intents.detect_admin_request` from the owner's own
  typed line (no line breaks, at most 300 characters). They are not in the model schema
  (`FlatIntentCall`); a change the model proposes anyway is refused with a fixed sentence. The model may
  pick the read intents (`show_settings`, `show_logs`, `show_grades`, `list_sites`).
- Settings that can change, their types, ranges and safety flags: `secretary/settings_edit.SPECS`.
  Secrets (names with password / token / secret / key) are never shown or changed; built-in protections
  and anything that would enable T3 are refused. Stored as `setting` rows `override.<name>` (JSON) on
  top of `.env`, applied at start (`apply_overrides_from_db`) and at once in the running process.
- Every change is undoable for 7 days (`undo` kinds `setting_change`, `site_change`) and appears in What
  I did. Removing a site cannot be undone (the card says so).

