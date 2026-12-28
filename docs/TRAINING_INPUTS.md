# Training Inputs Reference

Generated from `main` at commit `41d1255` (diff baseline: `26cb446`, **50 commits**).
This document lists **what the local model actually sees today**: serving settings, tool schemas, LLM `step` names, system prompts with untrusted-data wrappers, non-LLM features, and changes since `26cb446`.

No personal data, real emails, private logs, or real school/person names are included.

---

## 1. Model & Serving Settings (`secretary/config.py`)

| Setting | Default | Notes |
| --- | --- | --- |
| `llm_base_url` | `http://127.0.0.1:8080/v1` | Loopback-only guard enforced by `secretary/llm/client.py`. |
| `llm_model` | `nanbeige4.3-3b-q4_k_m` | Base local model identifier. |
| `llm_timeout_s` | `300.0` | Per-call timeout (seconds). |
| `llm_context_tokens` | `16384` | `chunk_tokens = max(500, llm_context_tokens - 2600)`. |
| `llm_reasoning_effort` | `"none"` | Turns off hidden thinking on reasoning models (empty = omitted). |
| `llm_lora_by_step` | `""` | Comma-separated `step:adapter_id` map (e.g. `extract:0,triage:1`); parsed by `secretary/llm/factory.py:parse_lora_by_step`. `"off"` / `"none"` -> `{}`. Malformed entry raises `ValueError` at startup. |
| `llama_server_bin` / `llm_model_file` / `llm_lora_files` | `""` | Optional managed `llama-server` paths (adapter files in id order). |
| `llm_draft` | `True` | Optional draft speculative-decoding file if present next to model. |
| `vision_base_url` | `http://127.0.0.1:8092/v1` | Separate local vision helper server (used by `point` / screen-reading). |
| `vision_model_file` / `vision_mmproj_file` | `""` | Files for managed vision server. |
| `ocr_base_url` | `""` | Optional loopback OCR model server for reading image files in `read`. |
| `agent_loop_enabled` | `True` | Enables general agent loop (`secretary/agent_loop/runner.py`). |
| `llm_planner_thinking` | `True` | Planner turns run with thinking enabled and `preserve_thinking`. |
| `agent_fast_pick` | `True` | Enables `short_reply` link fast-pick (`secretary/agent_loop/fast_pick.py`). |
| `llm_planner_model` / `llm_planner_base_url` | `""` | Overrides for planner model/loopback URL (empty = inherit base). |
| `llm_fast_model` | `""` | Optional small model for yes/no evidence checks (empty = `llm_model`). |
| `computer_use_enabled` | `True` | Switches planner tool list to computer-use subset. |
| `computer_use_mode` | `"live"` | `"live" \| "dry_run" \| "guide"`. |
| `computer_use_max_steps` | `30` | Max steps per computer-use task (base loop `MAX_STEPS = 12`). |
| `desktop_control_enabled` | `False` | Windows UI Automation / MSAA desktop actions (opt-in). |
| `desktop_allowed_apps` | `"explorer,outlook,pdf,word"` | Allowlisted desktop app IDs. |
| `llm_triage` / `llm_digest_summary` | `True` / `True` | Toggles for `triage` and `briefing` LLM calls. |
| `ai_on_demand` / `ai_idle_minutes` / `ai_evening_read` | `True` / `15` / `19:00` | Load/unload model on demand; hourly collects run without loading AI. |

---

## 2. Agent Tool Schemas (`secretary/agent_loop/schemas.py`)

Total: **22 tool schemas** (`12` in `BASE_TOOL_SCHEMAS` + `10` in `COMPUTER_USE_TOOL_SCHEMAS`), all with `extra="forbid"`.

### What the model actually sees
`tools_prompt_block(computer_use)` (`secretary/agent_loop/schemas.py:424`) serializes each tool as:
`- <name>(<field>*:<type>, ...): <TOOL_DESCRIPTIONS[name]>` (with enum literals expanded; `*` = required).

- When `computer_use=False`: exposes all **12** `BASE_TOOL_SCHEMAS` (`search`, `browse`, `download`, `read`, `fill_form`, `schedule`, `remember`, `vault`, `draft`, `tell_user`, `finish`, `ask_user`).
- When `computer_use=True`: exposes **21** tools — all except `browse` (replaced by `open`, `look`, `click`, `type`, `choose`, `press_key`, `scroll`, `back`, `switch_tab`, `point`).
- Nested object fields (such as `EvidenceItem` inside `FinishArgs.evidence`) are summarized as `evidence:array` in the signature and explained in prose instructions inside `tools_prompt_block`.

### Wrapper & Nested Schemas
- **`PlannerCall`** (expected output per turn; all fields seen as JSON contract):
  - `tool`: `str` (required, len 1–40)
  - `args`: `dict[str, Any]` (optional, default `{}`)
  - `reason`: `str` (optional, default `""`, max 240; auto-truncated on validate)
- **`EvidenceItem`** (element of `FinishArgs.evidence`; described in prose):
  - `requirement`: `str` (required, len 1–240)
  - `step`: `int | None` (optional, default `None`; `_tidy` accepts aliases `ok_ledger_step`, `ledger_step`, `ok_step` and digit strings)
  - `note`: `str` (optional, default `""`, max 200; auto-truncated)

### Base Tools (`BASE_TOOL_SCHEMAS` — 12)

| Tool | Field | Type / Constraints | Required | Default | Seen in prompt |
| --- | --- | --- | --- | --- | --- |
| `search` | `query` | `str` (1–240) | Yes | — | Yes (`query*:string`) |
| `search` | `scope` | `Literal["all","mail","deadlines","notes","opportunities","grades","finance","skipped","past","flagged"]` | No | `"all"` | Yes (enum) |
| `search` | `limit` | `int` (1–20) | No | `8` | Yes (`limit:integer`) |
| `browse` | `site` | `str` (1–80) | Yes | — | Only if `computer_use=False` |
| `browse` | `goal` | `str` (1–300) | Yes | — | Only if `computer_use=False` |
| `browse` | `url` | `str \| None` (max 500) | No | `None` | Only if `computer_use=False` |
| `download` | `site` | `str` (1–80) | Yes | — | Yes |
| `download` | `course` | `str` (max 40) | No | `""` | Yes |
| `download` | `week` | `str` (max 24) | No | `""` | Yes |
| `download` | `file_hint` | `str` (max 120) | No | `""` | Yes |
| `download` | `url` | `str \| None` (max 500) | No | `None` | Yes |
| `read` | `path` | `str` (1–300) | Yes | — | Yes |
| `read` | `question` | `str` (1–300) | Yes | — | Yes |
| `fill_form` | `kind` | `Literal["pdf","web"]` | Yes | — | Yes (enum) |
| `fill_form` | `target` | `str` (1–500) | Yes | — | Yes |
| `fill_form` | `fields` | `dict[str, str]` | No | `{}` | Yes (`fields:object`) |
| `schedule` | `kind` | `Literal["reminder","watch"]` | Yes | — | Yes (enum) |
| `schedule` | `title` | `str` (max 140) | No | `""` | Yes |
| `schedule` | `due_at` | `str` (max 80) | No | `""` | Yes |
| `schedule` | `site` | `str` (max 80) | No | `""` | Yes |
| `schedule` | `goal` | `str` (max 300) | No | `""` | Yes |
| `schedule` | `every_min` | `int` (15–1440) | No | `30` | Yes |
| `schedule` | `days` | `int` (1–30) | No | `7` | Yes |
| `remember` | `kind` | `Literal["profile","lesson","note"]` | Yes | — | Yes (enum) |
| `remember` | `key` | `str` (max 60) | No | `""` | Yes |
| `remember` | `value` | `str` (1–300) | Yes | — | Yes |
| `vault` | `action` | `Literal["list_keys","check_expiry"]` | Yes | — | Yes (enum) |
| `vault` | `key` | `str` (max 60) | No | `""` | Yes |
| `draft` | `to` | `str` (max 200) | No | `""` | Yes |
| `draft` | `subject` | `str` (1–200) | Yes | — | Yes |
| `draft` | `body` | `str` (1–2000) | Yes | — | Yes |
| `draft` | `item_id` | `str \| None` (max 20) | No | `None` | Yes |
| `draft` | `send` | `bool` | No | `False` | Yes |
| `tell_user` | `message` | `str` (1–1000; auto-clipped) | Yes | — | Yes |
| `tell_user` | `channel` | `Literal["chat","discord"]` | No | `"chat"` | Yes (enum) |
| `finish` | `answer` | `str` (1–2000; sentence-clipped) | Yes | — | Yes |
| `finish` | `sources` | `list[str]` (coerced to max 10 strings) | No | `[]` | Yes (`sources:array`) |
| `finish` | `evidence` | `list[EvidenceItem]` | No | `[]` | Yes (`evidence:array`; fields described in prose when `computer_use=True`) |
| `ask_user` | `question` | `str` (1–500) | Yes | — | Yes |

### Computer-Use Step Tools (`COMPUTER_USE_TOOL_SCHEMAS` — 10, shown when `computer_use=True`)

| Tool | Field | Type / Constraints | Required | Default | Seen in prompt |
| --- | --- | --- | --- | --- | --- |
| `open` | `site` | `str` (max 80) | No | `""` | Yes |
| `open` | `url` | `str` (1–500) | Yes | — | Yes |
| `look` | `target` | `Literal["browser","desktop"]` | No | `"browser"` | Yes (enum) |
| `look` | `app` | `str` (max 80) | No | `""` | Yes |
| `look` | `window_id` | `str` (max 80) | No | `""` | Yes |
| `click` | `target` | `Literal["browser","desktop"]` | No | `"browser"` | Yes (enum) |
| `click` | `n` | `int` (1–200) | Yes | — | Yes |
| `click` | `snapshot_hash` | `str` (1–64) | Yes | — | Yes |
| `click` | `allow_foreground` | `bool` | No | `False` | Yes |
| `type` | `target` | `Literal["browser","desktop"]` | No | `"browser"` | Yes (enum) |
| `type` | `n` | `int` (1–200) | Yes | — | Yes |
| `type` | `text` | `str` (max 500) | Yes | — | Yes |
| `type` | `snapshot_hash` | `str` (1–64) | Yes | — | Yes |
| `type` | `allow_foreground` | `bool` | No | `False` | Yes |
| `choose` | `target` | `Literal["browser","desktop"]` | No | `"browser"` | Yes (enum) |
| `choose` | `n` | `int` (1–200) | Yes | — | Yes |
| `choose` | `option` | `str` (1–200) | Yes | — | Yes |
| `choose` | `snapshot_hash` | `str` (1–64) | Yes | — | Yes |
| `press_key` | `target` | `Literal["browser","desktop"]` | No | `"browser"` | Yes (enum) |
| `press_key` | `key` | `str` (1–40) | Yes | — | Yes |
| `press_key` | `snapshot_hash` | `str` (1–64) | Yes | — | Yes |
| `press_key` | `in_form` | `bool` | No | `False` | Yes |
| `press_key` | `allow_foreground` | `bool` | No | `False` | Yes |
| `scroll` | `target` | `Literal["browser","desktop"]` | No | `"browser"` | Yes (enum) |
| `scroll` | `direction` | `Literal["up","down"]` | No | `"down"` | Yes (enum) |
| `scroll` | `app` | `str` (max 80) | No | `""` | Yes |
| `back` | — | (no args) | — | — | Yes |
| `switch_tab` | `direction` | `Literal["next","prev"]` | No | `"next"` | Yes (enum) |
| `point` | `target` | `Literal["browser","desktop"]` | No | `"browser"` | Yes (enum) |
| `point` | `description` | `str` (1–200) | Yes | — | Yes |
| `point` | `action` | `Literal["locate","click","type"]` | No | `"locate"` | Yes (enum) |
| `point` | `text` | `str` (max 500) | No | `""` | Yes |
| `point` | `snapshot_hash` | `str` (max 64) | No | `""` | Yes |
| `point` | `app` | `str` (max 80) | No | `""` | Yes |
| `point` | `allow_foreground` | `bool` | No | `False` | Yes |

*(Implementation note: `secretary/agent_loop/tools.py` enforces vault placeholders `vault:<key>`, path confinement under `notes_dir`, site host allowlists, and `run_download`'s rule that URLs come from a read page or the owner's message.)*

---

## 3. LLM `step` Names Used in the Codebase

Total: **20 named `step=` patterns** (19 structured/planner steps + 1 `short_reply` step), plus 1 standalone loopback OCR endpoint helper (`complete_image_ocr`).

| # | `step=` value | Method | Output Schema | Location | Purpose |
| --- | --- | --- | --- | --- | --- |
| 1 | `agent_plan_{step_num}` | `complete_planner_turn` (fallback `complete_json`) | `PlannerCall` | `secretary/agent_loop/runner.py:286, 307` | One agent-loop planning turn. |
| 2 | `agent_pick_{step_num}` | `short_reply` | choice text | `secretary/agent_loop/runner.py:274` -> `fast_pick.py:81` | Fast single-link pick when confident. |
| 3 | `agent_assess` | `complete_planner_turn` / `complete_json` | `EvidenceVerdict` / `AnswerVerdict` | `secretary/agent_loop/assessor.py:132, 147, 222` | Per-requirement evidence check and whole-answer second look. |
| 4a | `chat_group` | `complete_json` | `GroupPick` | `secretary/chat/ai_router.py:997` | Step 1 of AI-first chat router: pick numbered group (1..10, 13 health, 14 this PC, 11 `pc_apps` when allowed apps exist, 12 friends when Friends is on; the numbers are fixed). Asked once more without 13 when 13 or a number that is not listed was picked (when neither 11 nor 12 is listed: `NotHealthPick`, 1..10, after 13; `PlainGroupPick`, 1..10 and 14, after an unlisted number); after 13 the list leaves 14 out too. |
| 4d | `pc_command` | `complete_json` | `PcAsk` | `secretary/chat/pc_chat.py` `understand` | Only after group 14: the action on this PC and its names, from the owner's own message alone. Not trained. |
| 4b | `chat_action` | `complete_json` | `ActionPick` | `secretary/chat/ai_router.py:1050` | Step 2 of AI-first chat router (multi-action groups only): pick action number, verbatim `words`, optional `detail`. |
| 4c | `chat_intent_route` | `complete_json` | `FlatIntentCall` | `secretary/chat/service_routing.py:182` | Longer one-call form: reads a message or rule for a friend after group 12, and is the whole router when `settings.chat_ai_first=False`. |
| 4d | `chat_reminder` | `complete_json` | `ReminderWish` | `secretary/chat/ai_router.py` `checked_reminder` | Only after "add a reminder" was picked in step 2: is it a new one, or removing, finishing, changing or seeing one he has. Not trained. |
| - | `scam_second_look` | `complete_json` | `SecondLook` | `secretary/pipeline/scam_second_look.py` | Only for mail the scam check flagged. Not trained. |
| - | `same_item` | `complete_json` | `SameThing` | `secretary/pipeline/item_care.py` | Are two similar items one thing. Not trained. |
| - | `item_for_you` | `complete_json` | `ForYou` | `secretary/pipeline/item_care.py` | Is an item meant for this owner. Not trained. |
| - | `remind_before` | `complete_json` | `RemindAsk` | `secretary/chat/remind_chat.py` | Which listed thing to be reminded of, and how long before. Not trained. |
| - | `same_opportunity` | `complete_json` | `SameThing` | `secretary/pipeline/open_opportunities.py` | Are two similar opportunities one thing. Not trained. |
| 5 | `chat_smalltalk` | `complete_json` | `ChatReply` | `secretary/chat/smalltalk.py:111` | Short no-data conversational reply. |
| 6 | `chat_grade_focus` | `complete_json` | `GradeFocus` | `secretary/chat/grade_focus.py:49` | Resolve follow-up grade question to view/row index. |
| 7 | `triage` | `complete_json` | `TriageDecision` | `secretary/pipeline/triage.py:108` | Sort mail into `course_or_deadline` / `opportunity` / `promo_or_fyi`. |
| 8 | `extract` | `complete_json` | `ExtractResult` (every field required) | `secretary/pipeline/extract.py` `extract_from_text` | Extract structured items from one mail/LMS chunk, incl. `life_kind`, `invited_only`, `date_range`, bill fields. |
| 9 | `eligibility` | `complete_json` | `EligibilityResult` | `secretary/pipeline/eligibility.py:124` | Check opportunity rules against owner profile. |
| 10 | `scout` | `complete_json` | scout result schema | `secretary/pipeline/live_scout.py:376` | Extract structured facts from a public opportunity page. |
| 11 | `briefing` | `complete_json` | `Brief` | `secretary/pipeline/briefing.py:85` | 2–3 sentence morning digest opener (number-checked in code). |
| 12 | `weekly` | `complete_json` | weekly summary schema | `secretary/pipeline/weekly_review.py:143` | 2–3 sentence Sunday weekly recap (grades excluded from prompt). |
| 13 | `form_field_map` | `complete_json` | `FieldAnswers` | `secretary/pipeline/form_fill.py:339` | Map PDF form box labels (no values) to profile/vault keys. |
| 14 | `notes_answer` | `complete_json` | `NotesAnswer` | `secretary/pipeline/notes_answer.py:113` | Answer using only retrieved note passages with citation IDs. |
| 15 | `finance_extract` | `complete_json` | `_LLMStatement` | `secretary/collectors/finance_drop.py:369` | Fallback statement transaction extraction (verbatim quote verified). |
| 16 | `portal_links` | `complete_json` | `LinkChoice` | `secretary/collectors/portal/chooser.py:108` | Pick up to 5 portal link numbers to open. |
| 17 | `friend_ask` | `complete_json` | `FriendAsk` | `secretary/friends/converse.py:67` | Classify friend chat message & requested topic keys. |
| 18 | `friend_reply` | `complete_json` | `FriendReply` | `secretary/friends/converse.py:97` | Draft friend chat reply from code-filtered `facts` only. |
| 19 | `skill_draft` | `complete_json` | `SkillDraft` | `secretary/skills/draft.py:93` | Draft `SKILL.md` from owner's own message only. |
| 20 | `lecture_tips` | `complete_json` | tips schema | `secretary/lectures/tips.py:533` | Extract verbatim-quoted exam tips from lecture transcript chunks. |

Standalone non-`step=` helper:
- `complete_image_ocr` (`secretary/llm/client.py:621`, called from `secretary/agent_loop/tools.py:575`) — loopback OCR HTTP call for photos in `read` when `ocr_base_url` is set.

### Features that explicitly do **NOT** call the model
- **Proactive messages** (`secretary/pipeline/proactive.py`): deterministic SQLite rules only.
- **Promo unsubscribe** (`secretary/unsubscribe.py`): isolated runner triggered only by owner request/card; never chosen by model.
- **Health vault & lighter-day logic** (`secretary/pipeline/health.py`, `secretary/collectors/health_drop.py`): encrypted local summaries only; never sent to the model or logged.
- **Course file lookup/download** (`secretary/pipeline/course_files.py`): GET-only LMS lookup parsed from owner's own words.
- **Verification code detection & watcher** (`secretary/codes/detect.py`, `secretary/codes/watcher.py`): pure regex/IMAP IDLE watcher; never touches the model.
- **Written dates** (`secretary/pipeline/item_rules.py`): `period_end` / `written_dates` read the day the model's `date_range` answer points at; no word lists.
- **New weekly grades** (`secretary/pipeline/weekly_review.py`): formatted strictly by code, never placed in `facts` sent to the model.

---

## 4. System Prompts & Prompt Blocks

Total: **22 system prompts** + **3 user-message untrusted context/helper blocks** (`lesson_prompt.render_block`, `skills/format.render_prompt_block`, `fast_pick.choose`).

| Area | File & Symbol | Canary | Untrusted Wrapper Source(s) | What It Builds |
| --- | --- | --- | --- | --- |
| Agent loop (base) | `secretary/agent_loop/runner.py:112` `PLANNER_SYSTEM` | No | `owner:notes`, `desktop:windows`, `ledger`, `page:links`, `saved:items`, `friends:messages`, `friends:groups`, `pending:approvals`, `chat:history` | 12-tool planner rules + `tools_prompt_block(False)`. |
| Agent loop (CU) | `secretary/agent_loop/runner.py:122` `COMPUTER_USE_PLANNER_SYSTEM` | No | Same as above + `owner-skill` | 21-tool browser/desktop planner rules + `tools_prompt_block(True)`. |
| Agent fast pick | `secretary/agent_loop/fast_pick.py:53` (inline prompt block) | No | `page:links` | Numbered link list appended to planner messages for `short_reply`. |
| Evidence judge | `secretary/agent_loop/assessor.py:22` `ASSESS_SYSTEM` | No | `assess:step_{n}` | Checks if one observation proves one requirement (`EvidenceVerdict`). |
| Answer second look | `secretary/agent_loop/assessor.py:31` `SECOND_LOOK_SYSTEM` | No | `assess:prior`, `assess:steps`, `assess:answer` | Checks if final answer as a whole is backed by recorded steps (`AnswerVerdict`). |
| AI-first chat router (Step 1 & 2) | `secretary/chat/ai_router.py` `_STEP1_SYSTEM`, `_STEP2_SYSTEM` | Yes (`ai_router.py:996, 1049`) | `chat:history`, `app_about` | Two-step numbered group + action router (`GroupPick`, `ActionPick`); code verifies every copied word appears verbatim in the owner's message. Dev training export: `eval/chat_understanding/dev_train_sharegpt.jsonl` (210 dev examples). |
| Legacy intent router | `secretary/chat/intents.py` `build_intent_router_system_prompt(today_iso)` | Yes (`service_routing.py:171`) | `chat:history` | Fallback single-call router when `chat_ai_first=False`. |
| Smalltalk | `secretary/chat/smalltalk.py:59` `SYSTEM` | Yes (`smalltalk.py:105` via `inject_canary`) | `chat:student`, `chat:history` | Friendly 1–3 sentence no-data reply (no digits, no actions claimed). |
| Grade focus | `secretary/chat/grade_focus.py:19` `_PROMPT` | Yes | `chat:grades` | Resolves follow-up grade question to view + row index. |
| Mail triage | `secretary/pipeline/triage.py` `STUDENT_SYSTEM` (students) / `SYSTEM` (everyone else) | No | `outlook:{sender}` (+ optional `owner-corrections`) | Sorts one email into `course_or_deadline`, `opportunity`, or `promo_or_fyi`. |
| Item extraction | `secretary/pipeline/extract.py` `SYSTEM_PROMPT` (one prompt, `{owner_line}` names the kind of owner) | Yes (`build_extract_parts`) | Chunk `part` (+ optional `owner-corrections`) | Extracts structured items with `due_at`/`due_date`/`due_time`, `item_type`, `life_kind`, `invited_only`, `date_range`, `evidence_quote`. |
| Eligibility | `secretary/pipeline/eligibility.py:44` `SYSTEM` (`build_eligibility_messages`) | Yes | `{source}` | Checks opportunity eligibility rules against owner profile fields. |
| Live scout | `secretary/pipeline/live_scout.py:66` `SCOUT_SYSTEM_PROMPT` | No | `web:{host}` | Extracts concise facts & stated deadline from a public opportunity page. |
| Morning briefing | `secretary/pipeline/briefing.py:32` `SYSTEM` | No | `digest:facts` | 2–3 sentence (<60 words) digest opener from verified facts. |
| Weekly review | `secretary/pipeline/weekly_review.py:28` `WEEKLY_SYSTEM_PROMPT` | No | `weekly:facts` | 2–3 sentence (<65 words) Sunday recap (no URLs, no invented numbers). |
| Form field map | `secretary/pipeline/form_fill.py:310` `MAP_SYSTEM` | No | `pdf_form` | Maps box labels only (never values) to allowed profile/vault keys. |
| Notes Q&A | `secretary/pipeline/notes_answer.py:42` `SYSTEM` | No | `notes:passages` (`notes_cortex.py:125`) | 1–3 sentence grounded answer citing `[id=N]` passages only. |
| Finance fallback | `secretary/collectors/finance_drop.py:357` `_LLM_SYSTEM` | No | `finance:statement` | Copies verbatim statement lines as transactions (no balances/account numbers). |
| Portal chooser | `secretary/collectors/portal/chooser.py:38` `SYSTEM` | Yes | `{source}:page`, `{source}:links` | Picks up to 5 link numbers likely to hold academic info; never writes URLs. |
| Vision point | `secretary/collectors/portal/vision_cua.py:51` `VISION_POINT_SYSTEM` | No | Screenshot (untrusted data note) | Locates one visible element (`VisionPoint`, normalized 0–1000 x/y). |
| Friends ask | `secretary/friends/converse.py:22` `ASK_SYSTEM` | Yes | `friend-chat` | Classifies friend message & requested topic keys (no DB/mail/tools). |
| Friends reply | `secretary/friends/converse.py:28` `REPLY_SYSTEM` | Yes | `friend-chat` (+ code-built `Allowed facts`) | Writes short friend reply using ONLY provided facts & shared chat. |
| Skill draft | `secretary/skills/draft.py:23` `DRAFT_SYSTEM` | No | None (owner's typed message only) | Converts owner's request into `SKILL.md` fields; no mail/pages/history passed. |
| Skill runtime block | `secretary/skills/format.py:175` `render_prompt_block` | No | `SKILL_SOURCE` (user message only) | Wraps approved `SKILL.md` as untrusted data inside the planner's user message. |
| Lecture tips | `secretary/lectures/tips.py:137` `TIPS_SYSTEM_PROMPT` (`build_chunk_user_prompt:432`) | No | `lecture:{course or 'transcript'}` | Extracts verbatim-quoted exam tips (`in_exam`, `not_in_exam`, `format`, `date`, `emphasis`). |
| Lesson examples | `secretary/pipeline/lesson_prompt.py:58` `render_block` | No | `owner-corrections` (user message only) | Appends owner-approved triage/type correction examples as data, never system rules. |

*(All `UNTRUSTED_RULES`-appended prompts pair with random-tagged `<<<UNTRUSTED-{hex} source=...>>>` delimiters from `secretary/safety/untrusted.py:347`.)*

---

## 5. What Changed Since Commit `26cb446` (`26cb446..41d1255`, 50 commits)

### Unchanged
- `secretary/agent_loop/schemas.py`: **no diff** (all 22 tool schemas, `PlannerCall`, `EvidenceItem`, and `tools_prompt_block` are unchanged).
- `secretary/llm/`: **no diff**.
- Existing prompt texts in `pipeline/triage.py`, `pipeline/briefing.py`, `pipeline/eligibility.py`, `pipeline/form_fill.py`, `pipeline/notes_answer.py`, `pipeline/lesson_prompt.py`, `chat/smalltalk.py`, `chat/grade_focus.py`, `collectors/portal/chooser.py`, and `collectors/portal/vision_cua.py`: **no diff**.

### Modified in existing files
- **`secretary/config.py`**: added `health_drop_dir` (also in `_empty_dir_is_none`), `health_lighter_day`, `weekly_grades`, `friends_enabled`, `friends_port`, `friends_address`.
- **`secretary/agent_loop/runner.py`**: added `OWNER_STOP` ContextVar, `_saved_data_hint` (routes repeat/why questions to saved `search` data before browsing), `seen_search_sigs`, soft time-budget wrap-up (`_WRAP_UP_AT = 0.65`, `wrap_up_warned`), `active_skill` persistence across approval pauses, and saved-only finish check.
- **`secretary/agent_loop/assessor.py`**: `_second_look` now accepts `prior_context` (wrapped as `assess:prior`) and `today`; `_strip_list_markers` excludes markdown list markers from numeric grounding checks.
- **`secretary/agent_loop/tools.py` & `repeats.py`**: `run_search` recognizes repeat/conflict queries (`_REPEAT_QUERY_RE`) and appends `compare_repeats` output alongside up to 20 upcoming saved items; `repeats.py` adds `_all_dated` check.
- **`secretary/pipeline/extract.py`** (27 Dec): one prompt for students and everyone else; the model answers `life_kind`, `invited_only` and `date_range`; code (`item_rules.py`) reads the written dates and removes doubles. The period, class and invitation word lists are gone.
- **`secretary/pipeline/live_scout.py`**: raises `PageUnreadable` on empty extracted text; appends `"only the first part was read; check the rest of the page"` to `missing_info` when text exceeds `MAX_TEXT_CHARS`.
- **`secretary/pipeline/weekly_review.py`**: adds `show_grades` / `New grades this week` strictly in code (never in `facts` sent to the model; gated on `weekly_grades`, off by default in Discord).
- **`secretary/chat/ai_router.py`, `intents.py`, `routing.py`, & `service_routing.py` (28 Dec — AI-first chat routing)**:
  - Replaced pre-AI keyword detectors for the 7 passing groups (`correction_undo`, `notes_files`, `website`, `pc_apps`, `app_help`, `just_talking`, `scam`) with two-step AI-first routing (`ai_router.route`: `chat_group` -> `chat_action`), verifying every copied word verbatim and enforcing all safety/approval checks in code.
  - Kept ONLY the 5 pre-AI safety/control guards (`_pre_ai_guards`: personal details/IDs, verification codes & injection, explicit T3 refusals, stop/buttons/yes-no to a shown card, and typed health numbers/health undo) plus temporary deterministic detectors for the 3 non-passing groups (`calendar_and_tasks`, `mail`, `settings`) until fine-tuned on `eval/chat_understanding/dev_train_sharegpt.jsonl`.
  - Removed `_off_topic_route`, `_live_site_after_model`, `_MISREAD_FOR_APPS`, `_needs_an_app`, `_means_an_app`, and 11 pre-AI keyword detectors from `intents.py` (`1,731 -> 1,355` lines) and `routing.py` (`798 -> 576` lines).
  - Added Step 5 AI-off behavior (`_route_when_ai_off`): only the small offline set + 3 non-passing group detectors run when the AI is off; everything else says the AI is off and offers **Start the AI**.
- **`secretary/chat/service_loop.py`**: adds read-only untrusted context notes for `friends:messages`, `friends:groups`, and `pending:approvals`; attaches matched approved skills via `skills/format.render_prompt_block` inside the user-side task note.

### New LLM-calling modules
- `secretary/friends/converse.py`: `ASK_SYSTEM` (`friend_ask`), `REPLY_SYSTEM` (`friend_reply`).
- `secretary/skills/draft.py`: `DRAFT_SYSTEM` (`skill_draft`); `secretary/skills/format.py`: `render_prompt_block`.
- `secretary/lectures/tips.py`: `TIPS_SYSTEM_PROMPT` (`lecture_tips`), `build_chunk_user_prompt`.

### New non-LLM modules
- `secretary/pipeline/proactive.py`, `secretary/unsubscribe.py`, `secretary/pipeline/health.py`, `secretary/collectors/health_drop.py`, `secretary/pipeline/course_files.py`, `secretary/pipeline/item_rules.py`, and `secretary/codes/*` (verification code detection/watcher/UI).
