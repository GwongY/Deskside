# Campus Secretary Agent

A local-first agent that reads campus mail and course pages (Outlook, Blackboard, Canvas), extracts
deadlines and events with a local LLM (LM Studio), stores them in SQLite and sends you a Discord
daily digest, 48-hour alerts and slash commands. Every extracted item must carry a verbatim evidence
quote from the source text, and untrusted page text is treated as data, never as instructions.

## Setup (Windows, uv)

```bash
uv venv .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
cp .env.example .env     # Git Bash; then edit .env (never commit it)
```

PowerShell / cmd equivalents for the copy step:

```powershell
Copy-Item .env.example .env     # PowerShell
copy .env.example .env          # cmd
```

All commands below call the venv's Python directly, so they work in a plain Windows shell
without activating the venv. Forward slashes work in PowerShell and Git Bash; in cmd use
`.venv\Scripts\python`.

Keys in `.env` (see `.env.example` for defaults):

| Key | Meaning |
| --- | --- |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_TIMEOUT_S` | LM Studio endpoint and exact model id (`curl http://127.0.0.1:1234/v1/models`) |
| `DB_PATH`, `DATA_LABEL` | SQLite file and its label (`real` or `simulated`) |
| `TIMEZONE`, `DIGEST_TIME` (07:30), `DIGEST_WEEKDAYS_ONLY` (true), `COLLECT_INTERVAL_MIN` | schedule: the digest goes out on weekday mornings and lists the next 14 days; `/week` shows 7 |
| `DISCORD_BOT_TOKEN` | **secret** bot token |
| `DISCORD_OWNER_ID` | your numeric Discord user id; until set, every command is refused and DMs are off |
| `FIXTURE_PAGES_DIR` | folder of simulated pages (leave empty for real use) |

## Tests

```bash
.venv/Scripts/python -m pytest          # offline; never touches Discord or LM Studio
.venv/Scripts/python -m pytest -m live  # needs LM Studio running at LLM_BASE_URL
```

## Running

Start LM Studio and load the model **fully on the GPU** first. The 27B model (15.3 GB) only just
fits in 16 GB; if it spills into system RAM, each message takes 4–30 s instead of about 2 s.
A 4096-token context is plenty (one message is about 550 tokens).

```bash
lms server start
lms load huihui-qwen3.8-27b-abliterated --gpu max -c 4096 -y
```

```bash
.venv/Scripts/python -m secretary collect                          # fetch pages, extract, store
.venv/Scripts/python -m secretary --now 2026-11-25T09:00+08:00 digest   # print the digest as of a given time
.venv/Scripts/python -m secretary bot                              # run the Discord bot (collect + digest loops)
.venv/Scripts/python -m secretary eval                             # measure every metric -> eval/report.md (~5 min)
```

## Discord setup

1. Discord Developer Portal -> New Application.
2. Bot -> Reset Token; put the token in `.env` as `DISCORD_BOT_TOKEN`. No privileged intents are needed.
3. OAuth2 -> URL Generator: scopes `bot` and `applications.commands`, permission Send Messages.
   Open the URL and invite the bot to a private server you own.
4. In Discord: Settings -> Advanced -> Developer Mode on, right-click your name -> Copy User ID,
   and put it in `.env` as `DISCORD_OWNER_ID`.
5. Run `.venv/Scripts/python -m secretary bot`. Commands: `/today`, `/week`, `/digest`, `/done item_id`,
   `/pause`, `/resume`, `/status`. Only the owner id can use them; anyone else gets "Not authorised"
   and their numeric id is logged as a warning.

## Simulated vs real data

Keep them in separate databases so demo data never mixes with your real mail:

- Simulated: `DB_PATH=data/sim.db`, `DATA_LABEL=simulated`, `FIXTURE_PAGES_DIR=tests/fixtures/pages`
- Real: `DB_PATH=data/secretary.db`, `DATA_LABEL=real`, `FIXTURE_PAGES_DIR=` (empty)

`eval/real_log.csv` (git-ignored) is the dogfood log of what the agent caught or missed.

## Safety rules

- The agent never types passwords; you sign in to Chrome yourself.
- Private text (mail, pages) is only ever sent to the local model; a non-local model URL is refused.
- The bot is owner-only. The token, email bodies and cookies are never logged.
- Page text that tries to give instructions is flagged `suspicious` and never changes any state.
