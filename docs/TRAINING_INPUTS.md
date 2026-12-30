# Training Inputs Reference

Updated from `feature/training` (base `origin/main` at `13bc70e`).
This document lists **what the local model actually sees today**: serving settings, tool schemas (short step form), LLM `step` names, system prompts with untrusted-data wrappers, non-LLM features, and recent agent/mail/chat changes.

Where any document and the code differ, the code wins. No personal data, real emails, private logs, or real school/person names are included.

---

## 1. Model & Serving Settings (`secretary/config.py`)

| Setting | Default | Notes |
| --- | --- | --- |
| `llm_base_url` | `http://127.0.0.1:8080/v1` | Loopback-only guard enforced by `secretary/llm/client.py`. |
| `llm_model` | `nanbeige4.3-3b-q4_k_m` | Base local model identifier. |
| `llm_timeout_s` | `300.0` | Per-call timeout (seconds). |
| `llm_context_tokens` | `16384` | `chunk_tokens = max(500, llm_context_tokens - 2600)`. |
| `llm_reasoning_effort` | `"none"` | Turns off hidden thinking on reasoning models (empty = omitted). |
| `llm_lora_by_step` | `""` | Comma-separated `step:adapter_id` map (supports exact matches and trailing `*` prefixes such as `agent_plan_*:0`); parsed by `secretary/llm/factory.py:parse_lora_by_step`. `"off"` / `"none"` -> `{}`. Malformed entry raises `ValueError` at startup. |
| `llama_server_bin` / `llm_model_file` / `llm_lora_files` | `""` | Optional managed `llama-server` paths (adapter files in id order). |
| `llm_draft` | `True` | Optional draft speculative-decoding file (`-Dflash2-`) if present next to model. |
| `vision_base_url` | `http://127.0.0.1:8092/v1` | Separate local vision helper server (used by `point` / screen-reading). |
| `vision_model_file` / `vision_mmproj_file` | `""` | Files for managed vision server. |
| `ocr_base_url` | `""` | Optional loopback OCR model server for reading image files in `read`. |
| `agent_loop_enabled` | `True` | Enables general agent loop (`secretary/agent_loop/runner.py`). |
| `llm_planner_thinking` | `True` | Planner turns may run with thinking enabled and `preserve_thinking`. |
| `agent_smart_planner` | `True` | Answer quickly (non-thinking) first; think when stuck, before `ask_user`, or before "not there". |
| `agent_quick_planner` | `False` | Start non-thinking, escalate to thinking on error/format/finish failure. |
| `agent_fast_pick` | `True` | Enables `short_reply` link fast-pick (`secretary/agent_loop/fast_pick.py`). |
| `agent_fast_filter` | `True` | Fill search and filter boxes in one short step (`secretary/agent_loop/fast_filter.py`). |
| `agent_multi_step` | `False` | Code-triggered non-thinking batch fill on multi-filter pages (`agent_loop/fast_filter.py`). |
| `agent_planner_thinking_tokens` | `1400` | Thinking budget for planner calls (`THINKING_MAX_TOKENS = 1400`). |
| `agent_thinking_stop` | `0` | Token count after which thinking must stop; `0` = use `agent_planner_thinking_tokens` only. |
| `agent_read_together` | `True` | Before "it is not there" is accepted, likely pages are read together. |
| `llm_planner_model` / `llm_planner_base_url` | `""` | Overrides for planner model/loopback URL (empty = inherit base). |
| `llm_fast_model` | `""` | Optional small model for yes/no evidence checks (empty = `llm_model`). |
| `computer_use_enabled` | `True` | Switches planner tool list to computer-use subset. |
| `computer_use_mode` | `"live"` | `"live" \| "dry_run" \| "guide"`. |
| `computer_use_max_steps` | `30` | Max steps per computer-use task (base loop `MAX_STEPS = 12`). |
| `desktop_control_enabled` | `False` | Windows UI Automation / MSAA desktop actions (opt-in). |
| `apps_from_phone` | `False` | Allow Discord messages from owner to use added desktop apps (enabled on PC only). |
| `desktop_allowed_apps` | `"explorer,outlook,pdf,word"` | Allowlisted desktop app IDs. |
| `ai_chat_apps` | `"gemini,muse"` | Added apps where owner talks to an AI: owner's own verbatim words send without a card (`gate._to_an_ai_chat`). |
| `llm_triage` / `llm_digest_summary` | `True` / `True` | Toggles for `triage` and `briefing` LLM calls. |
| `chat_ai_first` | `True` | Local AI routes chat first (`secretary/chat/ai_router.py`) for passing groups. |
| `ai_on_demand` / `ai_idle_minutes` / `ai_evening_read` | `True` / `15` / `19:00` | Load/unload model on demand; hourly collects run without loading AI. |

---

## 2. Agent Tool Schemas & Short Step Form (`secretary/agent_loop/schemas.py`)

Total: **22 tool schemas** (`12` in `BASE_TOOL_SCHEMAS` + `10` in `COMPUTER_USE_TOOL_SCHEMAS`), all with `extra="forbid"`.

### Short Step Form (`FILLED_BY_CODE` & `_filled_in`)
What the planner writes is intentionally shorter than the full internal schema; code fills in omitted fields from the newest `look` observation (`runner._filled_in`):

- `click`, `type`, `choose`, `press_key`: **omit** `target`, `snapshot_hash`, `allow_foreground`. Example: `{"tool": "click", "args": {"n": 4}, "reason": "Select Study group chat"}`.
- `scroll`, `point`: **omit** `target`, `app`, `snapshot_hash`, `allow_foreground`.
- `look`: still takes `target`, `app`, and `window_id`.
- `finish`: **omit** `sources`. Its `evidence` entries have only `requirement` and `step` (no `note`).
- `reason`: under 8 words.

### Finish Forms
1. **Standard `PlannerCall`**: `{"tool": ..., "args": {...}, "reason": "..."}`.
2. **`FinishCall` (`_finish_form`)**: used in `_default_planner` when `quick is not None` and `smart_planner` is on and `_is_question(owner_request)` and not thinking — requires **only** `{"tool": "finish", "args": {"answer": "...", "evidence": [{"requirement": "...", "step": 2}]}}` with no `reason`, no `sources`, and no `note`.
3. **Code-recorded app finish (`_seen_by_code`)**: in an app task where code already recorded what was done, the planner writes one short sentence and generation is cut once `_answer_written(text)` is complete; history keeps `{"tool": "finish", "args": {"answer": "..."}}`.

### What the Planner Sees in Context (`runner.py`)
- **Step list / ledger**: attached **only** on the last outgoing user message via `_with_live_ledger`; steps still visible above are shortened (`to_planner_summary(shown_above)`). Old tool results are pruned in groups (`_old_results_to_cut`, `MAX_PLANNER_CHARS = 30_000`, `CUT_TO_CHARS = 20_000`).
- **Windows >200 controls (`surface._numbers`)**: boxes (`edit`, `combobox`) are numbered first, then buttons and links, then passive elements; repeated buttons rank lower.
- **Code-taken steps without asking the planner**: `_send_it_now`, `_type_it_now`, `_send_once_more` (e.g. `"ask gemini ..."`, `"tell X on APP ..."`, typing/sending the owner's verbatim words). The planner is not called for these steps, but its conversation history includes them exactly as the runner writes them.
- **Task notes & send-backs**:
  - `_apps_note`: allowed apps note in the task message for goal-only requests; box marks in `look`.
  - `"Dates worked out for you: ..."` from `secretary/agent_loop/named_days.py` only when a Hong Kong holiday is named.
  - `"owner:<first words>"` for several quoted texts, `"Pressed so far"`, `"also read: url="`, `life_kind` beside saved items, and one-time send-back messages (including when a button is pressed beside an empty box).
  - **Guided tasks (`secretary/agent_loop/lead_there.py`)**: for `payment`, `sign_in`, `submission`, `drop`, `delete`, the first user message ends with `NOTE` (with the named site if present). `LOOK_ON` is sent once if `finish` names no button on the page; `NOT_IN_WORDS` or `NOT_THIS` after a skipped step. No approval card is made; any step that would need a card ends the task.

### Base Tools (`BASE_TOOL_SCHEMAS` — 12)

| Tool | Fields shown to planner (`*` = required) | Notes |
| --- | --- | --- |
| `search` | `query*:string`, `scope:enum`, `limit:integer` | `scope`: `all\|mail\|deadlines\|notes\|opportunities\|grades\|finance\|skipped\|past\|flagged` |
| `browse` | `site*:string`, `goal*:string`, `url:string` | Shown only when `computer_use=False` |
| `download` | `site*:string`, `course:string`, `week:string`, `file_hint:string`, `url:string` | URL must come from a read page or owner's message |
| `read` | `path*:string`, `question*:string` | Path confined under `notes_dir` / downloads |
| `fill_form` | `kind*:pdf\|web`, `target*:string`, `fields:object` | Vault placeholders `vault:<key>` enforced in code |
| `schedule` | `kind*:reminder\|watch`, `title`, `due_at`, `site`, `goal`, `every_min`, `days` | |
| `remember` | `kind*:profile\|lesson\|note`, `key`, `value*` | |
| `vault` | `action*:list_keys\|check_expiry`, `key` | Never returns raw vault values |
| `draft` | `to`, `subject*`, `body*`, `item_id`, `send:boolean` | `send=True` requires T2 card |
| `tell_user` | `message*:string`, `channel:chat\|discord` | |
| `finish` | `answer*:string`, `evidence:array` | `sources` omitted (`FILLED_BY_CODE`); `evidence` items have `requirement` + `step` |
| `ask_user` | `question*:string` | Only when only the owner knows a missing detail |

### Computer-Use Step Tools (`COMPUTER_USE_TOOL_SCHEMAS` — 10, shown when `computer_use=True`)

| Tool | Fields shown to planner (`*` = required) | Omitted (`FILLED_BY_CODE`) |
| --- | --- | --- |
| `open` | `site:string`, `url*:string` | — |
| `look` | `target:browser\|desktop`, `app:string`, `window_id:string` | — |
| `click` | `n*:integer` | `target`, `snapshot_hash`, `allow_foreground` |
| `type` | `n*:integer`, `text*:string` | `target`, `snapshot_hash`, `allow_foreground` |
| `choose` | `n*:integer`, `option*:string` | `target`, `snapshot_hash`, `allow_foreground` |
| `press_key` | `key*:string`, `in_form:boolean` | `target`, `snapshot_hash`, `allow_foreground` |
| `scroll` | `direction:up\|down` | `target`, `app`, `snapshot_hash`, `allow_foreground` |
| `back` | *(no args)* | — |
| `switch_tab` | `direction:next\|prev` | — |
| `point` | `description*:string`, `action:locate\|click\|type`, `text:string` | `target`, `app`, `snapshot_hash`, `allow_foreground` |

---

## 3. LLM `step` Names Used in the Codebase

### Trained Experts vs. Plain Steps
- **`agent` expert**: `agent_plan_{step_num}` (prefix `agent_plan_*` — must **not** match exact `agent_plan` in `tools.py`).
- **`apps` expert**: `app_choice`, `app_missing`.
- **`mail` expert**: `extract`, `triage`, `eligibility`.
- **`chat` expert**: `chat_group`, `chat_action` (lowest priority; trained only if plain model fails).
- **Always plain**: `agent_assess`, `agent_lead`, `agent_pick_*`, `agent_filter_*`, `app_about`, `app_writes`, `app_send`, `app_first`, `app_door`, `app_or_self`, `agent_plan` (exact, in `tools.py`), `pc_command`, `chat_intent_route`, `chat_smalltalk`, `chat_grade_focus`, `finance_extract`, `lecture_tips`, `form_field_map`, `portal_links`, `scout`, `briefing`, `weekly`, `notes_answer`, `friend_ask`, `friend_reply`, `skill_draft`, and scam checking.

| `step=` value | Method | Output Schema / Prefix | Location | Purpose |
| --- | --- | --- | --- | --- |
| `agent_plan_{step_num}` | `complete_planner_turn` / `complete_json` | `PlannerCall` / `FinishCall` | `secretary/agent_loop/runner.py` | One agent-loop planning turn (`agent` expert). |
| `agent_plan` *(exact)* | `complete_json` | `_Named` | `secretary/agent_loop/tools.py:1213` | Match named site/target helper (stays plain). |
| `agent_pick_{step_num}` | `short_reply` | choice text | `secretary/agent_loop/fast_pick.py` | Fast single-link pick when confident (plain). |
| `agent_filter_{step_num}` | `complete_json` | filter batch | `secretary/agent_loop/fast_filter.py` | Fill search/filter boxes in one short step (plain). |
| `agent_assess` | `complete_planner_turn` / `complete_json` | `EvidenceVerdict` / `AnswerVerdict` | `secretary/agent_loop/assessor.py` | Per-requirement check (reason only after `"no"`) & second look (plain). |
| `agent_lead` | `short_reply` | yes/no | `secretary/agent_loop/lead_there.py` | Decide whether a control is the final guided button (plain). |
| `app_choice` | `short_reply` | `begin="Apps: **"` | `secretary/agent_loop/app_choice.py` | Pick allowed PC apps for a goal-only request (`apps` expert). |
| `app_missing` | `short_reply` | `begin="Missing: **"` | `secretary/agent_loop/app_choice.py` | Name a missing detail only the owner knows (`apps` expert). |
| `app_about` | `short_reply` | `begin="About: **"` | `secretary/agent_loop/app_choice.py` | Check if request is about an app (plain). |
| `app_writes` | `short_reply` | `begin="Result: **"` | `secretary/agent_loop/app_choice.py` | Check if app action writes/changes state (plain). |
| `app_send` | `short_reply` | `begin="Then: **"` | `secretary/agent_loop/app_choice.py` | Check whether owner's text should be sent (plain). |
| `app_first` | `short_reply` | `begin="First: **"` | `secretary/agent_loop/app_choice.py` | Pick first step in app flow (plain). |
| `app_door` | `short_reply` | `begin="Press: **"` | `secretary/agent_loop/app_choice.py` | Pick opening control/door in app (plain). |
| `app_or_self` | `short_reply` | `begin="Reply: **the "` | `secretary/agent_loop/app_choice.py` | Decide app vs self reply (plain). |
| `chat_group` | `complete_json` | `GroupPick` / `NotHealthPick` / `PlainGroupPick` | `secretary/chat/ai_router.py` | Step 1 of AI-first chat router (`chat` expert). |
| `chat_action` | `complete_json` | `ActionPick` | `secretary/chat/ai_router.py` | Step 2 of AI-first chat router (`chat` expert). |
| `chat_reminder` | `complete_json` | `ReminderWish` | `secretary/chat/ai_router.py` | Only after "add a reminder" in step 2 (plain). |
| `pc_command` | `complete_json` | `PcAsk` | `secretary/chat/pc_chat.py` | Group 14 local PC command parser (plain). |
| `chat_intent_route` | `complete_json` | `FlatIntentCall` | `secretary/chat/service_routing.py` | Friends/legacy one-call router (plain). |
| `scam_second_look` | `complete_json` | `SecondLook` | `secretary/pipeline/scam_second_look.py` | Only for mail the scam check flagged (plain). |
| `same_item` | `complete_json` | `SameThing` | `secretary/pipeline/item_care.py` | Are two similar items one thing (plain). |
| `item_for_you` | `complete_json` | `ForYou` | `secretary/pipeline/item_care.py` | Is an item meant for this owner (plain). |
| `remind_before` | `complete_json` | `RemindAsk` | `secretary/chat/remind_chat.py` | Which listed thing to be reminded of, and how long before (plain). |
| `same_opportunity` | `complete_json` | `SameThing` | `secretary/pipeline/open_opportunities.py` | Are two similar opportunities one thing (plain). |
| `chat_smalltalk` | `complete_json` | `ChatReply` | `secretary/chat/smalltalk.py` | Short no-data conversational reply (plain). |
| `chat_grade_focus` | `complete_json` | `GradeFocus` | `secretary/chat/grade_focus.py` | Resolve follow-up grade question (plain). |
| `triage` | `complete_json` | `TriageDecision` | `secretary/pipeline/triage.py` | Sort mail into `course_or_deadline` / `opportunity` / `promo_or_fyi` (`mail` expert). |
| `extract` | `complete_json` | `ExtractResult` | `secretary/pipeline/extract.py` | Extract structured items incl. `life_kind`, `invited_only`, `date_range`, bill fields (`mail` expert). |
| `eligibility` | `complete_json` | `EligibilityResult` | `secretary/pipeline/eligibility.py` | Check opportunity rules against owner profile (`mail` expert). |
| `scout` | `complete_json` | scout schema | `secretary/pipeline/live_scout.py` | Extract facts from public opportunity page (plain). |
| `briefing` / `weekly` | `complete_json` | `Brief` / weekly | `secretary/pipeline/briefing.py`, `weekly_review.py` | Digest & weekly openers (plain). |
| `form_field_map` | `complete_json` | `FieldAnswers` | `secretary/pipeline/form_fill.py` | Map PDF form labels to profile/vault keys (plain). |
| `notes_answer` | `complete_json` | `NotesAnswer` | `secretary/pipeline/notes_answer.py` | Answer from retrieved notes with citations (plain). |
| `finance_extract` | `complete_json` | `_LLMStatement` | `secretary/collectors/finance_drop.py` | Statement transaction fallback (plain). |
| `portal_links` | `complete_json` | `LinkChoice` | `secretary/collectors/portal/chooser.py` | Pick up to 5 portal link numbers (plain). |
| `friend_ask` / `friend_reply` | `complete_json` | `FriendAsk` / `FriendReply` | `secretary/friends/converse.py` | Friend chat classification & reply (plain). |
| `skill_draft` | `complete_json` | `SkillDraft` | `secretary/skills/draft.py` | Draft `SKILL.md` from owner message (plain). |
| `lecture_tips` | `complete_json` | tips schema | `secretary/lectures/tips.py` | Extract verbatim exam tips from transcripts (plain). |

Standalone non-`step=` helper: `complete_image_ocr` (`secretary/llm/client.py`, called from `tools.py`).

### Features that explicitly do **NOT** call the model
- Proactive messages (`secretary/pipeline/proactive.py`), promo unsubscribe (`secretary/unsubscribe.py`), health vault & lighter-day (`secretary/pipeline/health.py`, `health_drop.py`), course file lookup (`secretary/pipeline/course_files.py`), verification code watcher (`secretary/codes/`), written-date & dedupe rules (`secretary/pipeline/item_rules.py`), undated task follow-up (`secretary/pipeline/date_followup.py`), holiday date calculation (`secretary/agent_loop/named_days.py`), and weekly new grades formatting (`secretary/pipeline/weekly_review.py`).

---

## 4. Key Prompt Sources (Always Read From Code)

- **Agent planner**: `secretary/agent_loop/runner.py` (`PLANNER_SYSTEM`, `COMPUTER_USE_PLANNER_SYSTEM`), `schemas.py` (`tools_prompt_block`, `FILLED_BY_CODE`, `FinishCall`), `lead_there.py` (`NOTE`, `LOOK_ON`, `NOT_IN_WORDS`, `NOT_THIS`), `named_days.py` (`day_note`).
- **App choice**: `secretary/agent_loop/app_choice.py` (`apps_needed`, `missing_part`, and their message builders).
- **Mail**: `secretary/pipeline/extract.py` (`build_extract_parts`, `SYSTEM_PROMPT`, `ExtractResult`), `secretary/pipeline/triage.py` (`STUDENT_SYSTEM`, `SYSTEM`, `TriageDecision`), `secretary/pipeline/eligibility.py` (`build_eligibility_messages`, `EligibilityResult`).
- **Chat**: `secretary/chat/ai_router.py` (`_STEP1_SYSTEM`, `_STEP2_SYSTEM`, `GROUPS`, `PC_APPS=11`, `FRIENDS=12`, `HEALTH=13`, `THIS_PC=14`, `GroupPick`, `NotHealthPick`, `PlainGroupPick`, `ActionPick`).

*(All `UNTRUSTED_RULES`-appended prompts pair with random-tagged `<<<UNTRUSTED-{hex} source=...>>>` delimiters from `secretary/safety/untrusted.py`.)*
