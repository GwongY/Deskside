"""All configuration comes from environment variables or .env (never committed)."""
from __future__ import annotations

from datetime import time
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    llm_base_url: str = "http://127.0.0.1:8080/v1"
    llm_model: str = "nanbeige4.3-3b-q4_k_m"
    llm_timeout_s: float = 300.0
    llm_context_tokens: int = 16384  # the context length the model is loaded with
    llm_reasoning_effort: str = "none"  # "none" turns off hidden thinking on reasoning models; empty = not sent
    # Campus LoRA experts (docs/LOYAL_UPGRADES_SPEC.md 7): which llama-server adapter id each pipeline step uses,
    # e.g. "extract:0,triage:1". Empty = no adapters (the base model for every step). Steps not listed run the base.
    llm_lora_by_step: str = ""
    # Model server started from the dashboard (Settings -> Model): llama-server, the base .gguf and the expert
    # .gguf files in adapter-id order (comma separated). Empty = start it yourself (LM Studio, a script).
    llama_server_bin: str = ""
    llm_model_file: str = ""
    llm_lora_files: str = ""
    # Speed-up file: a small draft model next to the model file (same name + "-Dflash2-") that guesses ahead. The big
    # model still decides every word. Used when the file is there and the graphics card has room; false = never.
    llm_draft: bool = True
    # The screen-reading helper (vision model, e.g. Fara1.5-4B) the browser agent asks when a page's text is not
    # enough. Its own llama-server on this PC; Settings -> Model starts it from these two files.
    vision_base_url: str = "http://127.0.0.1:8092/v1"
    vision_model_file: str = ""
    vision_mmproj_file: str = ""

    # General agent loop (docs/AGENT_LOOP_DESIGN.md): planner runs thinking on with preserve_thinking.
    agent_loop_enabled: bool = True
    llm_planner_thinking: bool = True
    # When False (default), thinking planner turns run the plain base model (all LoRA scales 0.0) while
    # non-thinking planner turns (`agent_plan_*`) use any configured planner expert.
    llm_planner_thinking_expert: bool = False
    agent_fast_pick: bool = True  # pick the next link with a few words when the model is sure (agent_loop/fast_pick.py)
    agent_multi_step: bool = False  # code-triggered non-thinking batch fill on multi-filter pages (agent_loop/fast_filter.py)
    agent_fast_filter: bool = True  # fill the search and filter boxes of a page in one short step (agent_loop/fast_filter.py)
    agent_planner_thinking_tokens: int = 1400  # thinking budget for planner calls (short trial uses 600)
    agent_thinking_stop: int = 0  # words (tokens) of thinking after which the model must answer; 0 = only the limit above
    agent_read_together: bool = True  # before "it is not there" is accepted, the likely pages are read at the same time
    agent_smart_planner: bool = True  # answer quickly first; think when stuck, before a question or a "not there" (runner.py)
    agent_quick_planner: bool = False  # start non-thinking, escalate to thinking on error/format/finish failure
    llm_planner_model: str = ""  # empty = use llm_model
    llm_planner_base_url: str = ""  # empty = use llm_base_url (must be loopback)
    llm_fast_model: str = ""  # optional small model for yes/no evidence checks (empty = llm_model)
    ocr_base_url: str = ""  # optional loopback-only OCR model server for reading letter photos

    # Closer to true computer use (docs/AGENT_LOOP_DESIGN.md §9)
    computer_use_enabled: bool = True
    computer_use_mode: Literal["live", "dry_run", "guide"] = "live"
    computer_use_max_steps: int = 30
    desktop_control_enabled: bool = False  # off until owner opts in (Windows UI Automation / MSAA)
    apps_from_phone: bool = False  # a Discord message from the owner may use the apps added below; turned on at the PC only
    desktop_allowed_apps: str = "explorer,outlook,pdf,word"
    ai_chat_apps: str = "gemini,muse"  # added apps where he only talks to an AI: his own words are sent there without a card

    # Hold a key and speak (docs/VOICE_SPEC.md); off until the owner turns it on
    voice_enabled: bool = False  # "Turn on talking" (Settings, AI): the talk key, the owner's apps, and basic steps without a card
    voice_button: str = "right ctrl"  # any key or up to three together: secretary/voice/buttons.py
    use_owner_cursor: bool = False  # when a click in the background fails, use the owner's own mouse without asking first
    voice_replies: bool = True  # out loud too, only when it matters: a question, a problem, or an answer that was asked for
    voice_tts_url: str = ""  # optional loopback local TTS server on 127.0.0.1 (e.g. Qwen3-TTS / CosyVoice3)
    voice_tts_model: str = "hk-cantonese-cc0-qwen3-tts"  # model name sent to local /v1/audio/speech endpoint

    page_width: Literal["wide", "normal"] = "wide"  # the middle column of every screen
    theme: str = "system"  # system | dark | white | a colour of the owner's own as #rrggbb
    water: bool = True  # the moving water behind the panels

    llm_triage: bool = True  # model second opinion on mail the promo rules kept (fails open)
    llm_digest_summary: bool = True  # 2-3 sentence opening line on the digest, checked against facts
    chat_ai_first: bool = True  # local AI routes chat first (chat/ai_router.py) for passing groups

    @property
    def chunk_tokens(self) -> int:
        """Mail text per model call: the context minus the prompt (~600) and the reply (2000)."""
        return max(500, self.llm_context_tokens - 2600)

    db_path: Path = Path("data/secretary.db")
    finance_db_path: Path = Path("data/finance.db")
    vault_drop_dir: Path = Path("data/vault_drop")
    vault_shred_drop: bool = True  # shred raw PDF/CSV statements in vault_drop/ after successful ingest
    data_label: Literal["real", "simulated"] = "real"
    timezone: str = "Asia/Hong_Kong"

    # Private Cortex (optional read-only local context; never leaves this PC)
    dev_repo_path: Path | None = None
    notes_dir: Path | None = None
    # Health vault drop folder (optional; never deleted by the app) and Home lighter-day suggestion (off by default).
    health_drop_dir: Path | None = None
    health_lighter_day: bool = False
    # Lecture transcripts (docs/LOYAL_UPGRADES_SPEC.md C2): a local folder holding a CTranslate2 Whisper model,
    # e.g. faster-whisper-large-v3-turbo. Loaded from disk only; nothing is downloaded at run time.
    whisper_model_dir: Path | None = None
    # Discord is a cloud service: by default note questions get "open the desktop app". True = reply with
    # file name + location only (never a snippet or an answer).
    notes_in_discord: bool = False

    # PCPD / TC260 data lifecycle controls
    retention_raw_days: int = 30  # auto-purge raw email bodies older than N days while keeping hashed items
    policy_version: str = "hk-pcpd-2026.1"

    digest_time: time = time(7, 30)  # matches Bosco's weekday morning briefing
    digest_weekdays_only: bool = True  # no scheduled digest on Sat/Sun (/digest still works)
    collect_interval_min: int = 60
    # The AI is loaded only when there is work (secretary/llm/on_demand.py): the hourly checks run without it, waiting
    # messages are read shortly before the digest and once in the evening, and it is unloaded when idle.
    ai_on_demand: bool = True
    ai_idle_minutes: int = 15
    ai_evening_read: time = time(19, 0)
    ai_read_on_collect: bool = False  # wake the on-demand AI right after collect finds new mail

    discord_bot_token: str = ""  # SECRET: never log
    discord_owner_id: int = 0
    # A DM from an account that is not approved (secretary/bot/pairing.py). "auto": a pairing code while no
    # owner exists yet, then one polite decline; "pair" / "decline" / "ignore" fix one behaviour.
    discord_unknown_dm: Literal["auto", "pair", "decline", "ignore"] = "auto"
    # Discord is a cloud service. "minimal": proactive DMs carry counts only, no mail-derived text.
    # The owner's choice in chat / dashboard Settings (setting `discord_detail`) wins over this value.
    discord_detail: Literal["full", "minimal"] = "full"
    # Off by default: leave new grades out of Discord's weekly review unless the owner turns this on.
    weekly_grades: bool = False
    # Network ledger: block connections to destinations the app has no reason to use (secretary/safety/egress.py).
    egress_enforce: bool = True
    scam_show_careful: bool = True  # show medium-severity AI "be careful" warnings (high-severity scams always show)
    # Offline switch (docs/LOYAL_UPGRADES_SPEC.md A3): loopback only. Gmail, Discord, the scout and portal reads through
    # Chrome stop; the dashboard, local model, notes, timetable, study plan and exports keep working.
    offline_mode: bool = False
    # Per-account vaults (docs/LOYAL_UPGRADES_SPEC.md B4): processed message bodies move into one encrypted file per
    # mail or portal account after each collect. Off until the owner runs `secretary vaults migrate`.
    account_vaults: bool = False
    # The Sign in button, pressed by the agent on its own during a read when the school session is still open or
    # Chrome has already filled in the name and password. Off = a card every time. A password is never read or typed.
    polyu_sso_auto: bool = True
    fixture_pages_dir: Path | None = None
    chrome_cdp_url: str = "http://127.0.0.1:9333"
    # Extra words the portal reader never clicks (comma separated). They add to the fixed danger list
    # (sign out, delete, submit, pay, settings, ...), which can never be made shorter.
    portal_danger_words: str = ""
    # `secretary chrome`: the agent Chrome's own profile folder (git-ignored) and, if not in the usual
    # place, the path to chrome.exe. Same folder every start = stays signed in, like everyday Chrome.
    chrome_profile_dir: Path = Path("chrome-profile")
    chrome_path: str = ""

    # Gmail (PolyU Outlook auto-forwards here). Both empty -> mail collection is skipped.
    gmail_address: str = ""
    gmail_app_password: str = ""  # SECRET: Google app password, never log
    gmail_query: str = "newer_than:7d {polyu.edu.hk connect.polyu.hk}"  # Gmail search syntax
    gmail_max_messages: int = 30

    # Sending email through classic Outlook (T2S, one signed approval per email).
    # drafts (default): approved mail is saved to Outlook Drafts |
    # send: approved mail is sent (and saved to Drafts instead if sending fails).
    email_send_mode: Literal["drafts", "send"] = "drafts"
    outlook_send_account: str = ""  # the Outlook account to send from, e.g. your PolyU address
    email_send_max_per_day: int = 5  # approved sends per Hong Kong day
    friends_enabled: bool = False  # off by default: with it off, no friend listener port is opened
    friends_port: int = 8770
    friends_address: str = ""  # address put in invites; empty means http://127.0.0.1:<friends_port>
    ai_room_enabled: bool = False  # off by default: with it off, no AI group MCP port is opened
    ai_room_port: int = 8771
    ai_room_host: str = ""  # saved *.ts.net host name for Tailscale Funnel (empty = loopback only in tests)
    claude_calls_per_day: int = 10  # env CLAUDE_CALLS_PER_DAY; at limit, Owner must press "Call anyway"

    @field_validator("email_send_mode", mode="before")
    @classmethod
    def _coerce_legacy_send_mode(cls, v):
        return "drafts" if isinstance(v, str) and v.strip().lower() == "off" else v

    @property
    def email_send_ready(self) -> bool:
        return bool(self.outlook_send_account.strip())

    @property
    def gmail_configured(self) -> bool:
        return bool(self.gmail_address.strip() and self.gmail_app_password.strip())

    @field_validator("fixture_pages_dir", "dev_repo_path", "notes_dir", "whisper_model_dir", "health_drop_dir", mode="before")
    @classmethod
    def _empty_dir_is_none(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)
