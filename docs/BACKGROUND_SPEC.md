# Background work without a loaded AI

Goal: the agent works by itself all day (mail, sites, reminders, morning summary) without filling the graphics card.
Only sorting and reading messages and chatting need the model, so the model is loaded only for those.

## What runs when

| When | What | AI loaded |
|---|---|---|
| Every `COLLECT_INTERVAL_MIN` (60) | Store new mail and site pages, mail warnings (rules only), alerts on known items | No |
| 20 minutes before the digest, and at `AI_EVENING_READ` (19:00) | Fetch again; if anything waits: load, read all of it, unload | Only if something waits |
| The digest | The summary sentence; then unload if it was loaded only for this | Already loaded, or skipped |
| Chat (app or Discord) | Loads it; this first answer uses keywords | Until idle for `AI_IDLE_MINUTES` (15) |
| Any time it is loaded | Waiting messages are read too | Already loaded |

A reading time missed while the PC was off is caught up, at the earliest 10 minutes after the bot starts. If the
graphics card has less than 6 GB free or is working at 40% or more (three looks in a row), reading waits and looks again every 15 minutes.
Known limit: a message that arrives after a reading time waits for the next one, so a same-day deadline sent at noon is
noticed in the evening unless the app is opened.

## Code

- `secretary/llm/on_demand.py`: `start`, `stop`, `wait_ready`, `tick` (idle unload), `wake_for_chat`. State in
  `data/ai-on-demand.json` (process id, reason `read` or `chat`), shared by the bot, the dashboard and
  `scripts/open_app.py`. Starts llama-server with the files set in Settings, AI files, and the campus experts when they are set up. A model started by hand is used and
  never stopped; a reused process id is recognised. `data/ai-turned-off`: the owner pressed Turn off, so chat does not
  load it again and reading times do not either: new mail is stored and waits.
- `pipeline/collect.py`: `defer_ai=True` stores pages only; `read_waiting` reads them later. `raw_item.received_at`
  keeps the arrival time, so "due tomorrow" is still counted from the right day.
- `bot/discord_bot.py`: `_read_tick` every minute; the last finished reading time is `setting.last_ai_read`.
- `bot/process.py`: `set_autostart` writes `Campus Secretary background.cmd` to the Windows Startup folder, which runs
  `secretary background`. Settings, Reminders, **Work in the background** (`POST /api/background`) switches both.
- `AI_ON_DEMAND=false` turns all of it off: every collect calls the model at once, as before.
- `tests/test_ai_on_demand.py`; `tests/conftest.py` makes sure no test loads the real model.
