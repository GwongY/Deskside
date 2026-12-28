# Settings round 3: plan (nothing is built yet)

Bosco's words (28 Dec): "Remove that on/off option, merge into ai on/off. Ensure this button toggle all ai without tons of
buttons just for on/off (tell me if there is others not for ai). I suggest minimisation for settings." and "For moving
background settings, enable system / dark / white / customise alongside moving water, delete stale one."

## 1. One AI switch
- It exists: `loadTalk` in `17g_voice.js`, `_ai(on)` in `dashboard/routes/voice.py`, `on_demand.set_owner_off`. Rename it "AI".
  Merge the voice thread's work (microphone, live call) first and keep both.
- Off must also call `server.stop_vision`. `server.resume_after_restart` must not restart the helper when
  `on_demand.turned_off` (import it inside the function: `on_demand` imports `server`).
- Off must hold at reading times too: `_read_tick` in `bot/discord_bot.py` returns before loading; mail waits, and the text says so.
- `scripts/open_app.py start_model` turns the AI on again at every start: it should respect Off.
- `on` = AI set up and not `turned_off`. If talking was never enabled, show one "Turn on talking" button, not a second switch.
- Key, spoken replies and cursor go in one fold, "Talking and using apps".
- `13_settings.js loadModelServer`: remove Start (base/experts), Stop, Start helper, Stop helper. Keep downloads and paths.
  The computer-use thread was asked to make the helper start by itself and to respect Off; nothing starts it until then.
- Texts to change: `chat/portal_answers.py` 384-387, `friends/ai_room.py` 1015, `llm/server.py` 303 and 427,
  `dashboard/setup_status.py` (says "Resting" even when turned off).

## 2. Short Settings
- Basic: AI, Mail account, Reminders (with "Work in the background"), Look. Setup checklist only when an essential is missing.
- Advanced: about six folds that load when opened (AI files, Websites, Mail, Discord, Your data and privacy, For experts),
  instead of the long list and `settingsNav`. `openSettingsSection(title)` must open the fold holding that title.

## 3. Look
- Settings `theme` (system | dark | white | custom), `theme_colour` (#rrggbb), `water` (bool): copy how `page_width` works
  (config, `settings_edit.SPECS` and `_GROUPS`, `settings_chat.WORDS`, `LookPayload`, `PUT /api/look`, `/api/home`).
- Page: `01_core.js` (theme, motionOn), `02_water.js` (a tint uniform), listener in `18_lock_and_start.js`. Custom sets `--bg`;
  light or dark text is chosen from the colour's brightness.
- Move the old choice `cs.motion` (localStorage) once. Remove the separate "Moving background" and "Page width" sections
  (`tests/test_dashboard.py` line 361 expects the words "Moving background"; `test_dashboard_home.py` lists the home keys).

## 4. On/off switches that are not AI (Bosco asked for this list)
- Keep in basic: work in the background, reminders, Windows notifications and their details, moving water.
- Keep in advanced: verification codes, offline mode, blocking unexpected connections, account vaults, PIN lock,
  resume school sign-in, each website, each skill, Friends, notes in Discord, short Discord messages.
- Could be changed by chat only: weekly grades on Discord, lighter study day, skip holidays, each kind of proactive message.
