"""Settings by chat (owner only): read them, and change the ones on a fixed allowlist.

- `describe_settings` / `describe_one` answer "show my settings", "what model am I using". A secret is never
  shown: any field whose name holds password, token, secret or key reads "set" or "not set", whatever it is.
- `plan_change` checks one requested change (allowlisted key, typed value) and says what the card shows.
  Every change ends in an approval card naming the old and the new value; a change that loosens a
  protection (egress blocking, retention, email sending, notes in Discord, the model's address) is marked
  as a safety setting on that card. Nothing here can turn on a T3 action: there is no such setting.
- `apply_change` runs after the signed approval: it re-reads the current value, refuses if it moved since
  the card, writes it, audits it and records an undo entry (kind `setting_change`).

Where changes live: the `setting` table (the same place the owner's routine, study and Discord-detail
choices already live). `.env` values are read first; a key `override.<field>` in `setting` is applied on
top of them at start-up (`apply_overrides`) and at once in this process when the owner changes it.
Other running processes (the Discord bot when the change was made in the dashboard) pick it up when
they restart; settings marked `restart` are only read at start-up anyway.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from typing import Any, Callable

from secretary.store import repo

OVERRIDE_PREFIX = "override."
SECRET_WORDS = ("password", "token", "secret", "key")
_SECRET_LABELS = {"discord_bot_token": "Discord bot token", "gmail_app_password": "Gmail app password"}
_SECRET_WHERE = {"discord_bot_token": "Settings -> Discord bot (Bot token)",
                 "gmail_app_password": "Settings -> Mail account (App password)"}
# Read-only facts: shown, never changed by chat (paths and identity: changed in .env only)
_ENV_ONLY = {
    "db_path": "database file", "finance_db_path": "private vault file", "vault_drop_dir": "vault drop folder",
    "data_label": "data label", "timezone": "time zone", "policy_version": "policy version",
    "dev_repo_path": "dev repo folder", "fixture_pages_dir": "fixture pages folder",
    "chrome_cdp_url": "Chrome debugging address", "portal_danger_words": "extra portal danger words",
    "discord_owner_id": "Discord owner id",
    "gmail_query": "Gmail search", "digest_weekdays_only": "weekday-only digest",
    "ai_on_demand": "load the AI only when needed", "ai_idle_minutes": "minutes before an idle AI is unloaded",
}


class SettingEditError(ValueError):
    """A change was refused. The text is a fixed, owner-facing sentence (never a stored secret)."""


# Numbers whose names happen to contain a secret word (a model's context length is not a credential).
_NOT_SECRET = {"llm_context_tokens"}


def is_secret_name(name: str) -> bool:
    low = (name or "").lower()
    if low in _NOT_SECRET:
        return False
    return any(w in low for w in SECRET_WORDS)


# ---------------------------------------------------------------- value types

_TRUE = {"on", "true", "yes", "enable", "enabled", "1", "y", "開", "开"}
_FALSE = {"off", "false", "no", "disable", "disabled", "0", "n", "關", "关"}
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/@+-]{1,120}$")
_PLAIN_EMAIL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$")
_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def _parse_bool(raw: str) -> bool:
    t = raw.strip().casefold().rstrip(".!")
    if t in _TRUE:
        return True
    if t in _FALSE:
        return False
    raise SettingEditError("Say on or off.")


def _parse_number(raw: str, *, integer: bool, lo: float, hi: float, unit: str) -> float | int:
    t = raw.strip().casefold().rstrip(".!")
    t = re.sub(r"\s*(?:minutes?|mins?|seconds?|secs?|s|days?|hours?|hrs?|h|messages?|emails?|tokens?|per\s+day)$",
               "", t).strip()
    if not _NUM_RE.match(t):
        raise SettingEditError(f"Give a number from {lo:g} to {hi:g}{unit}.")
    val = float(t)
    if integer and val != int(val):
        raise SettingEditError(f"Give a whole number from {lo:g} to {hi:g}{unit}.")
    if not lo <= val <= hi:
        raise SettingEditError(f"Give a number from {lo:g} to {hi:g}{unit}.")
    return int(val) if integer else val


def _parse_clock(raw: str) -> str:
    t = raw.strip().casefold().rstrip(".!")
    if m := re.fullmatch(r"(\d{1,2})[:.](\d{2})", t):
        h, mi = int(m.group(1)), int(m.group(2))
    elif m := re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)", t):
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if not 1 <= h <= 12:
            raise SettingEditError("Give a time like 07:30.")
        h = h % 12 + (12 if m.group(3) == "pm" else 0)
    else:
        raise SettingEditError("Give a time like 07:30.")
    if h > 23 or mi > 59:
        raise SettingEditError("Give a time like 07:30.")
    return f"{h:02d}:{mi:02d}"


def _parse_days(raw: str) -> str:
    from secretary.prefs import format_days, parse_days

    try:
        return format_days(parse_days(raw.strip().rstrip(".!")))
    except ValueError:
        raise SettingEditError("Days look like mon-fri, mon,thu, daily, weekends or none.") from None


@dataclass(frozen=True)
class Spec:
    key: str                       # the name shown and signed (the Settings field for override keys)
    label: str
    kind: str                      # bool | int | float | clock | days | choice | model | local_url | email | ... (*_off: may be empty)
    store: str                     # override | routine | study | discord_detail
    aliases: tuple[str, ...] = ()
    safety: bool = False           # a protection: the card says so
    lo: float = 0
    hi: float = 0
    unit: str = ""
    choices: tuple[str, ...] = ()
    restart: bool = False          # read only when the app starts
    loosens: Callable[[Any, Any], bool] | None = None  # (old, new) -> True when the change lowers protection
    warn: str = ""
    private_value: bool = False    # the value is not written into the audit or the timeline

    def parse(self, raw: str) -> Any:
        raw = (raw or "").strip().strip("\"'`")
        if not raw or len(raw) > (1200 if self.kind == "gguf_list" else 260 if self.kind in
                                  ("folder", "llama_exe", "gguf", "chrome_exe") else 200):
            raise SettingEditError("Give the new value after 'to'.")
        if self.kind == "bool":
            return _parse_bool(raw)
        if self.kind in ("int", "float"):
            return _parse_number(raw, integer=self.kind == "int", lo=self.lo, hi=self.hi, unit=self.unit)
        if self.kind == "clock":
            return _parse_clock(raw)
        if self.kind == "days":
            return _parse_days(raw)
        if self.kind == "choice":
            t = raw.casefold().rstrip(".!")
            if t not in self.choices:
                raise SettingEditError(f"Choose one of: {', '.join(self.choices)}.")
            return t
        if self.kind == "theme":
            t = raw.casefold().rstrip(".!")
            t = {"light": "white", "windows": "system", "same as windows": "system", "auto": "system", "black": "dark"}.get(t, t)
            if t not in ("system", "dark", "white") and not re.fullmatch(r"#[0-9a-f]{6}", t):
                raise SettingEditError("Choose system, dark, white, or a colour like #1e3a5f.")
            return t
        if self.kind == "key":
            from secretary.voice import buttons

            try:
                return buttons.word_of(buttons.parse(raw.rstrip("!")))
            except buttons.ButtonError as exc:
                raise SettingEditError(str(exc)) from None
        if self.kind in ("model_off", "local_url_off") and raw.casefold().rstrip(".!") in ("off", "none", "no", "same"):
            return "off"
        if self.kind in ("model", "model_off"):
            if not _MODEL_RE.match(raw):
                raise SettingEditError("A model name is letters, digits and . _ - : / only (up to 120).")
            return raw
        if self.kind in ("local_url", "local_url_off"):
            from secretary.llm.client import is_local

            url = raw.rstrip("/")
            if self.kind == "local_url_off" and "://" not in url:
                url = "http://" + url
            if not re.match(r"^https?://", url, re.I) or not is_local(url):
                raise SettingEditError("The model must run on this PC: give an http://127.0.0.1:<port>/v1 address.")
            return url
        if self.kind == "email":
            # same shape as the sender's own check; the sender module stays importable only by the chat executor
            if not _PLAIN_EMAIL_RE.match(raw) or ".." in raw:
                raise SettingEditError("Give one plain email address.")
            return raw.lower()
        if self.kind == "folder":
            if raw.casefold() in ("off", "none", "no"):
                return "off"
            p = Path(raw).expanduser()
            if not p.is_absolute() or not p.is_dir():
                raise SettingEditError("Give the full path of a folder on this PC, e.g. C:\\Users\\you\\Notes, or off.")
            return str(p)
        if self.kind == "llama_exe":
            if raw.casefold() in ("off", "none", "no"):
                return "off"
            p = Path(raw).expanduser()
            if p.name.casefold() not in ("llama-server", "llama-server.exe") or not p.is_absolute() or not p.is_file():
                raise SettingEditError("Give the full path of llama-server.exe on this PC, or off.")
            return str(p)
        if self.kind == "chrome_exe":
            if raw.casefold() in ("off", "none", "no", "auto"):
                return "off"
            p = Path(raw).expanduser()
            if p.name.casefold() not in ("chrome.exe", "chrome", "google-chrome", "google chrome", "chromium",
                                         "chromium.exe", "msedge.exe") or not p.is_absolute() or not p.is_file():
                raise SettingEditError("Give the full path of chrome.exe on this PC, or auto to find it.")
            return str(p)
        if self.kind in ("gguf", "gguf_list"):
            if raw.casefold() in ("off", "none", "no"):
                return "off"
            parts = [x.strip().strip("\"'") for x in raw.split(",") if x.strip()] if self.kind == "gguf_list" else [raw]
            if not parts or len(parts) > 8:
                raise SettingEditError("Give one to eight .gguf files, comma separated, or off.")
            for x in parts:
                p = Path(x).expanduser()
                if p.suffix.casefold() != ".gguf" or not p.is_absolute() or not p.is_file():
                    raise SettingEditError("Give the full path of a .gguf file on this PC" +
                                           (", comma separated in adapter order, or off." if self.kind == "gguf_list"
                                            else ", or off."))
            return ",".join(str(Path(x).expanduser()) for x in parts)
        if self.kind == "lora":
            t = raw.casefold().replace(" ", "")
            if t in ("off", "none", "no"):
                return "off"
            from secretary.llm.factory import parse_lora_by_step

            try:
                steps = parse_lora_by_step(t)
            except ValueError:
                raise SettingEditError("Give step:adapter pairs, e.g. triage:1 or extract:0,triage:1, or off.") from None
            unknown = sorted(set(steps) - _EXPERT_STEPS)
            if not steps or unknown or any(i > 7 for i in steps.values()):
                raise SettingEditError("Steps can be extract, triage and eligibility, with adapter numbers 0 to 7.")
            return ",".join(f"{k}:{v}" for k, v in steps.items())
        if self.kind == "desktop_apps":
            from secretary.collectors.desktop.policy import parse_allowed_apps

            try:
                apps = parse_allowed_apps(raw)
            except ValueError as exc:
                raise SettingEditError(str(exc)) from None
            return ",".join(apps) if apps else "off"
        raise SettingEditError("That setting cannot be changed by chat.")

    def show(self, value: Any) -> str:
        if value is None or value == "":
            return "(not set)"
        if self.kind == "bool":
            return "on" if value else "off"
        if isinstance(value, float):
            return f"{value:g}{self.unit}"
        if self.kind == "key":
            from secretary.voice import buttons

            return buttons.name_of(str(value))
        return f"{value}{self.unit}" if self.kind in ("int",) else str(value)


def _bool_off(old: Any, new: Any) -> bool:
    return bool(old) and not bool(new)


def _desktop_apps_loosens(old: Any, new: Any) -> bool:
    def _to_set(val: Any) -> set[str]:
        parts = [p.strip().lower() for p in str(val or "").split(",") if p.strip()]
        return {p for p in parts if p not in ("off", "none")}

    return bool(_to_set(new) - _to_set(old))


def _bool_on(old: Any, new: Any) -> bool:
    return not bool(old) and bool(new)


def _more(old: Any, new: Any) -> bool:
    try:
        return float(new) > float(old)
    except (TypeError, ValueError):
        return True


_SEND_ORDER = {"drafts": 0, "send": 1}
_EXPERT_STEPS = {"extract", "triage", "eligibility"}

SPECS: tuple[Spec, ...] = (
    # --- the local model (read at start-up) ---
    Spec("llm_model", "model name", "model", "override", ("model", "model name", "llm model", "llm", "模型"),
         restart=True),
    Spec("llm_base_url", "model address", "local_url", "override",
         ("model address", "model url", "base url", "llm base url", "llm url", "model base url"),
         safety=True, restart=True, loosens=lambda o, n: o != n,
         warn="Everything the assistant reads is sent to this address. It must stay on this PC."),
    Spec("llm_timeout_s", "model timeout", "float", "override", ("model timeout", "llm timeout", "timeout"),
         lo=10, hi=3600, unit=" s", restart=True),
    Spec("llm_context_tokens", "model context length", "int", "override",
         ("context length", "context tokens", "model context", "llm context tokens"), lo=2048, hi=262144,
         restart=True),
    Spec("llm_reasoning_effort", "model reasoning effort", "choice", "override",
         ("reasoning effort", "reasoning", "thinking"), choices=("none", "low", "medium", "high"), restart=True),
    Spec("llm_triage", "model check on kept mail", "bool", "override", ("triage", "llm triage", "mail triage")),
    Spec("llm_digest_summary", "digest summary line", "bool", "override",
         ("digest summary", "summary line", "llm digest summary")),
    Spec("llm_lora_by_step", "campus experts", "lora", "override",
         ("campus experts", "campus expert", "experts", "expert", "lora", "loras", "mail sorting expert",
          "sorting expert", "llm lora by step"), restart=True,
         warn="The model server must load the expert files in this order (its --lora list), or a step gets the "
              "wrong expert."),
    Spec("llama_server_bin", "model server program", "llama_exe", "override",
         ("model server program", "llama server", "llama-server", "llama server path", "llama_server_bin"),
         safety=True, loosens=lambda o, n: bool(n) and o != n,
         warn="The dashboard's Start button runs this program on this PC. It must be llama-server."),
    Spec("llm_model_file", "model file", "gguf", "override",
         ("model file", "base model file", "gguf", "llm model file")),
    Spec("llm_lora_files", "expert files", "gguf_list", "override",
         ("expert files", "lora files", "campus expert files", "llm lora files")),
    Spec("vision_model_file", "vision model file", "gguf", "override",
         ("vision model file", "vision model", "vision helper", "fara model", "screen reading model")),
    Spec("vision_mmproj_file", "vision projector file", "gguf", "override",
         ("vision projector file", "mmproj", "mmproj file", "vision mmproj", "vision projector")),
    # --- helpers for computer use: empty = the main model does the job (planner), or photos are not read ---
    Spec("ocr_base_url", "photo-reading address", "local_url_off", "override",
         ("photo-reading address", "photo reading address", "photo reading", "photo-reading model address", "ocr address",
          "ocr url", "ocr base url", "ocr"),
         safety=True, loosens=lambda o, n: n != "off" and o != n,
         warn="Photos from your notes folder are sent to this address to be read. It must stay on this PC."),
    Spec("llm_planner_base_url", "planner address", "local_url_off", "override",
         ("planner address", "planner url", "planner model address", "llm planner base url"),
         safety=True, loosens=lambda o, n: n != "off" and o != n,
         warn="Your requests and the pages I read for them are sent to this address. It must stay on this PC."),
    Spec("llm_planner_model", "planner model", "model_off", "override",
         ("planner model", "planner model name", "planning model", "llm planner model")),
    Spec("llm_planner_thinking", "planner thinking", "bool", "override",
         ("planner thinking", "think before each step", "llm planner thinking")),
    # --- notes (read-only local folder) ---
    Spec("whisper_model_dir", "speech model folder", "folder", "override",
         ("speech model folder", "whisper model folder", "whisper model dir", "whisper_model_dir",
          "transcription model folder", "transcript model folder")),
    Spec("chrome_path", "Chrome program", "chrome_exe", "override",
         ("chrome program", "chrome path", "chrome_path", "chrome exe", "chrome.exe"),
         safety=True, loosens=lambda o, n: bool(n) and o != n,
         warn="Agent Chrome is started with this program. It must be Chrome (or Chromium/Edge)."),
    Spec("notes_dir", "notes folder", "folder", "override",
         ("notes folder", "notes dir", "notes directory", "notes_dir", "transcripts folder", "筆記"),
         restart=True),
    Spec("health_drop_dir", "health export folder", "folder", "override",
         ("health folder", "health drop folder", "health export folder", "health_drop_dir")),
    Spec("health_lighter_day", "lighter study day suggestion", "bool", "override",
         ("lighter day", "lighter study day", "health lighter day", "health_lighter_day")),
    # --- routine (the owner's routine choices; the same values /routine changes) ---
    Spec("digest_time", "digest time", "clock", "routine", ("digest time", "daily digest time", "briefing time",
                                                             "morning digest time", "摘要時間")),
    Spec("digest_days", "digest days", "days", "routine", ("digest days", "digest weekdays")),
    Spec("window_days", "alert window", "int", "routine",
         ("alert window", "look ahead", "look-ahead", "lookahead", "window", "digest window", "window days"),
         lo=1, hi=60, unit=" days"),
    Spec("opps_days", "opportunity days", "days", "routine", ("opportunity days", "opps days")),
    Spec("collect_interval_min", "collect interval", "int", "override",
         ("collect interval", "check interval", "collection interval", "how often you check"), lo=5, hi=1440,
         unit=" min", restart=False),
    Spec("ai_evening_read", "evening reading time", "clock", "override",
         ("evening reading time", "evening read", "ai evening read", "夜晚讀信時間")),
    Spec("ai_read_on_collect", "read new mail right away", "bool", "override",
         ("read new mail right away", "read mail immediately", "instant mail read", "ai read on collect",
          "有新電郵即刻讀", "即時讀信")),
    Spec("gmail_max_messages", "mail per run", "int", "override",
         ("mail per run", "gmail max messages", "max messages", "emails per run"), lo=1, hi=200),
    # --- Discord ---
    Spec("discord_detail", "Discord detail", "choice", "discord_detail",
         ("discord detail", "discord detail level", "discord mode"), choices=("full", "minimal"),
         loosens=lambda o, n: o == "minimal" and n == "full", safety=False),
    Spec("discord_minimal", "Discord minimal mode", "bool", "discord_detail",
         ("discord minimal", "discord minimal mode", "minimal mode"), loosens=_bool_off),
    Spec("notes_in_discord", "notes in Discord", "bool", "override", ("notes in discord", "discord notes"),
         safety=True, loosens=_bool_on,
         warn="Discord is a cloud service: note file names and places would be sent there."),
    Spec("weekly_grades", "grades in Discord weekly review", "bool", "override",
         ("weekly grades", "grades in weekly", "grades in discord weekly", "discord weekly grades", "weekly_grades"),
         safety=True, loosens=_bool_on,
         warn="Discord is a cloud service: new grades (course, item and mark) will be sent in your weekly review."),
    # --- protections (safety settings: the card says so) ---
    Spec("egress_enforce", "egress blocking", "bool", "override",
         ("egress", "egress blocking", "egress enforce", "egress_enforce", "network blocking", "connection blocking",
          "block unexpected connections"),
         safety=True, loosens=_bool_off,
         warn="With this off, connections to unexpected places are only counted, not blocked."),
    Spec("scam_show_careful", "low-confidence scam warnings", "bool", "override",
         ("careful warnings", "scam careful warnings", "be careful warnings", "low confidence scam warnings",
          "scam_show_careful", "小心留意警告", "低信心詐騙警告"),
         safety=True, loosens=_bool_off,
         warn="With this off, medium 'Be careful' AI notices are hidden. High-severity scam and phishing warnings stay on."),
    Spec("offline_mode", "offline mode", "bool", "override",
         ("offline", "offline mode", "offline switch", "airplane mode", "no internet", "offline_mode", "離線"),
         safety=True, loosens=_bool_off,
         warn="With offline mode off, the assistant can reach Gmail, Discord, the scout and your sites again."),
    # shown as "school": other students are not at PolyU; the old PolyU phrases still work as aliases
    Spec("polyu_sso_auto", "resume my school sign-in automatically", "bool", "override",
         ("resume my school sign-in automatically", "school sign-in resume", "resume school sign-in",
          "resume my polyu sign-in automatically", "polyu sign-in resume", "polyu sso", "polyu login resume",
          "auto polyu login", "resume polyu sign-in", "自動登入 polyu", "自動登入學校"),
         safety=True, loosens=_bool_on,
         warn="With this on, I press your school's Login button myself when the page has no password or code box "
              "and your school sign-in is already open in Agent Chrome. I never type a password."),
    Spec("account_vaults", "account vaults", "bool", "override",
         ("account vaults", "account vault", "vaults", "per-account vaults", "encrypted vaults"),
         safety=True, loosens=_bool_off, restart=True,
         warn="With this off, text of new mail stays in the main database, not in its account's encrypted file."),
    Spec("retention_raw_days", "message retention", "int", "override",
         ("retention", "retention days", "raw retention", "retention_raw_days", "message retention",
          "keep message bodies"), lo=1, hi=365, unit=" days", safety=True, loosens=_more,
         warn="Message bodies are kept longer on this PC before they are blanked."),
    Spec("email_send_mode", "email sending", "choice", "override",
         ("email sending", "email send mode", "send mode", "email_send_mode", "sending mode", "outlook sending"),
         choices=("drafts", "send"), safety=True,
         loosens=lambda o, n: _SEND_ORDER.get(str(n), 1) > _SEND_ORDER.get(str(o), 0),
         warn="Approved emails will be saved or sent from your Outlook. Each one still needs its own approval."),
    Spec("email_send_max_per_day", "daily email limit", "int", "override",
         ("daily email limit", "email limit", "emails per day", "email send max per day", "send limit"),
         lo=0, hi=20, safety=True, loosens=_more, warn="More emails a day can be sent after approval."),
    Spec("outlook_send_account", "Outlook send account", "email", "override",
         ("outlook account", "outlook send account", "send account", "sending account"), safety=True,
         loosens=lambda o, n: o != n, private_value=False,
         warn="Approved emails will go out from this Outlook account."),
    # --- computer use (docs/AGENT_LOOP_DESIGN.md §9) ---
    Spec("computer_use_enabled", "step-by-step computer use", "bool", "override",
         ("computer use", "step tools", "computer_use_enabled"), safety=True, loosens=_bool_on,
         warn="With this on, the planner can use look, click, type and scroll tools in Agent Chrome. "
              "Every changing step still asks for approval and T3 stays blocked."),
    Spec("computer_use_mode", "computer use mode", "choice", "override",
         ("computer use mode", "cu mode", "dry run mode", "guide mode", "computer_use_mode"),
         choices=("live", "dry_run", "guide"), safety=True,
         loosens=lambda o, n: o != "live" and n == "live",
         warn="Live mode performs approved steps; dry_run and guide modes never click or type."),
    Spec("desktop_control_enabled", "desktop app control", "bool", "override",
         ("desktop control", "desktop apps", "desktop_control_enabled"), safety=True, loosens=_bool_on,
         warn="With this on, the assistant may read or act (in the background, through approval cards) "
              "in the allowed Windows apps only."),
    Spec("apps_from_phone", "apps from your phone", "bool", "override",
         ("apps from my phone", "control apps from phone", "phone control", "control my pc from my phone", "apps_from_phone"),
         safety=True, loosens=_bool_on,
         warn="With this on, a message you send the bot on Discord may open and use the Windows apps you added, also when you "
              "are away from the PC. Sending or changing something still waits for your Approve on the phone, except your own words to "
              "an AI chat app. What I tell you "
              "about the app goes through Discord, which is a cloud service. Anyone who can use your Discord account could ask too."),
    Spec("desktop_allowed_apps", "allowed desktop apps", "desktop_apps", "override",
         ("allowed desktop apps", "desktop allowed apps", "desktop_allowed_apps"), safety=True,
         loosens=_desktop_apps_loosens,
         warn="Built in: explorer (notes folder), outlook (read-only), pdf and word. You can add other apps by name, such as "
              "gemini. In an app you add, and only when you name it in a request, I may open it and work in it in the "
              "background; sending or changing something there still asks first, except your own words to an AI chat app. If it only reacts to your own mouse and "
              "keyboard, I ask before using them, once per task. Settings, terminals, browsers, "
              "code editors, installers, password and money apps stay blocked."),
    Spec("ai_chat_apps", "AI chat apps", "desktop_apps", "override",
         ("ai chat apps", "ai apps", "ai_chat_apps"), safety=True, loosens=_desktop_apps_loosens,
         warn="In these apps you talk to an AI and not to a person. When you ask me to send your own words there, I send them "
              "without asking again. Words I wrote, files, and anything I took from your mail or notes still wait for your yes. "
              "Do not list an app where you write to people."),
    # --- study planner ---
    Spec("study_window_start", "study window start", "clock", "study", ("study start", "study window start")),
    Spec("study_window_end", "study window end", "clock", "study", ("study end", "study window end")),
    Spec("study_days", "study days", "days", "study", ("study days",)),
    Spec("study_max_hours", "daily study cap", "float", "study",
         ("study cap", "daily study cap", "max study hours", "study hours per day"), lo=0.5, hi=12, unit=" h"),
    Spec("study_block_minutes", "study block length", "int", "study",
         ("block length", "study block", "study block length", "block minutes"), lo=30, hi=180, unit=" min"),
    Spec("study_gap_minutes", "gap between blocks", "int", "study", ("study gap", "gap between blocks", "gap"),
         lo=0, hi=60, unit=" min"),
    Spec("study_prefer", "preferred study time", "choice", "study",
         ("preferred study time", "study preference", "study prefer"), choices=("morning", "afternoon", "evening")),
    Spec("study_finish_buffer", "finish buffer", "float", "study",
         ("finish buffer", "study buffer", "finish before deadline"), lo=0, hi=72, unit=" h"),
    Spec("study_skip_holidays", "skip public holidays", "bool", "study",
         ("skip public holidays", "skip holidays", "study on holidays")),
    # --- proactive messages (pipeline/proactive.py) ---
    Spec("proactive_enabled", "proactive messages", "bool", "proactive",
         ("proactive", "proactive messages", "proactive alerts", "主動訊息", "主動提醒")),
    Spec("proactive_start", "time-to-start alerts", "bool", "proactive",
         ("time to start", "time-to-start", "time to start alerts", "start alerts", "when to start",
          "幾時開始提醒")),
    Spec("proactive_gap", "free-gap alerts", "bool", "proactive",
         ("free gap", "free gaps", "free gap alerts", "gap alerts", "timetable gap", "空堂提醒")),
    Spec("proactive_missed", "missed-block alerts", "bool", "proactive",
         ("missed block", "missed blocks", "missed block alerts", "missed study blocks", "漏咗溫書提醒")),
    Spec("proactive_updates", "new documents or grades alerts", "bool", "proactive",
         ("new grades", "new documents", "new grades or documents", "grade alerts", "document alerts",
          "updates alerts", "新成績提醒", "新文件提醒")),
    Spec("proactive_clash", "calendar clash alerts", "bool", "proactive",
         ("clash alerts", "calendar clashes", "overlap alerts", "撞期提醒")),
    Spec("proactive_event", "reminders before your events", "bool", "proactive",
         ("event reminders", "calendar reminders", "reminders before events", "日曆提醒")),
    Spec("proactive_life", "bill, renewal and appointment reminders", "bool", "proactive",
         ("bill reminders", "stop bill reminders", "life reminders", "renewal reminders",
          "pickup reminders", "home and life reminders", "交費提醒", "唔使提我交費", "繳費提醒")),
    Spec("proactive_mail", "new important email notifications", "bool", "proactive",
         ("new email notifications", "important email alerts", "mail notifications", "new mail alerts",
          "新電郵通知", "重要電郵通知")),
    Spec("proactive_urgent", "urgent deadline notifications", "bool", "proactive",
         ("urgent alerts", "urgent deadline notifications", "urgent notifications", "緊急死線通知")),
    Spec("win_notify_enabled", "Windows notifications", "bool", "proactive",
         ("windows notifications", "windows notification", "desktop notifications", "pc notifications",
          "Windows 通知", "電腦通知")),
    Spec("win_notify_show_titles", "show full titles in Windows notifications", "bool", "proactive",
         ("windows notification titles", "show titles in notifications", "notification titles",
          "通知顯示標題")),
    Spec("proactive_daily_limit", "daily proactive message limit", "int", "proactive",
         ("proactive limit", "proactive daily limit", "daily proactive limit", "max proactive messages",
          "主動訊息上限"), lo=0, hi=20),
    Spec("proactive_quiet_start", "proactive quiet hours start", "clock", "proactive",
         ("quiet start", "quiet hours start", "no messages after", "messages after", "靜音開始時間")),
    Spec("proactive_quiet_end", "proactive quiet hours end", "clock", "proactive",
         ("quiet end", "quiet hours end", "no messages before", "messages before", "靜音結束時間")),
    # --- hold-to-talk (secretary/voice/) ---
    Spec("voice_enabled", "talking to me by holding a key", "bool", "override",
         ("voice", "voice control", "hold to talk", "talk to the ai", "voice_enabled", "語音", "語音控制"),
         safety=True, loosens=_bool_on,
         warn="With this on, I may use your ordinary apps when you name them, and small steps such as saving, opening or typing run "
              "without asking. I still ask before I send something to people, delete, share or upload files, book or sign up. "
              "Paying and signing in stay yours."),
    Spec("voice_button", "talk button", "key", "override",
         ("talk button", "talk key", "voice button", "voice_button", "講嘢掣")),
    Spec("use_owner_cursor", "using your cursor", "bool", "override",
         ("use my cursor", "use_owner_cursor", "用我個滑鼠"), safety=True, loosens=_bool_on,
         warn="When an app ignores my clicks in the background, I take your mouse and keyboard for that step without asking. Touch "
              "either one and I stop. Sending to people, deleting and sharing still ask."),
    Spec("voice_replies", "spoken replies", "bool", "override",
         ("spoken replies", "voice replies", "talk back", "voice_replies", "語音回覆")),
    Spec("page_width", "page width", "choice", "override",
         ("page width", "column width", "middle column", "page_width", "版面闊度"), choices=("wide", "normal")),
    Spec("theme", "the look", "theme", "override",
         ("theme", "look", "colour", "color", "background colour", "background color", "dark mode", "外觀", "背景顏色")),
    Spec("water", "moving water", "bool", "override",
         ("water", "moving water", "moving background", "流水背景")),
)
_BY_KEY = {s.key: s for s in SPECS}
_PROACTIVE_FIELD = {
    "proactive_enabled": "enabled",
    "proactive_start": "start_enabled",
    "proactive_gap": "gap_enabled",
    "proactive_missed": "missed_enabled",
    "proactive_updates": "updates_enabled",
    "proactive_clash": "clash_enabled",
    "proactive_event": "event_enabled",
    "proactive_life": "life_enabled",
    "proactive_mail": "mail_enabled",
    "proactive_urgent": "urgent_enabled",
    "win_notify_enabled": "win_notify_enabled",
    "win_notify_show_titles": "win_notify_show_titles",
    "proactive_daily_limit": "daily_limit",
    "proactive_quiet_start": "quiet_start",
    "proactive_quiet_end": "quiet_end",
}
_PROACTIVE_ARG = dict(_PROACTIVE_FIELD)
_STUDY_FIELD = {"study_window_start": "window_start", "study_window_end": "window_end", "study_days": "study_days",
                "study_max_hours": "max_hours_per_day", "study_block_minutes": "block_minutes",
                "study_gap_minutes": "gap_minutes", "study_prefer": "prefer",
                "study_finish_buffer": "finish_buffer_hours", "study_skip_holidays": "skip_public_holidays"}
_STUDY_ARG = {"study_window_start": "window_start", "study_window_end": "window_end", "study_days": "days",
              "study_max_hours": "max_hours_per_day", "study_block_minutes": "block_minutes",
              "study_gap_minutes": "gap_minutes", "study_prefer": "prefer",
              "study_finish_buffer": "finish_buffer_hours", "study_skip_holidays": "skip_public_holidays"}

# Things people call settings that are protections with no switch (fixed reply, nothing changes)
_BUILT_IN = re.compile(
    r"\b(?:outbound\s+guard|quarantine|approval|approvals|approve|allow\s*-?\s*list|allowlist|whitelist|"
    r"t3|tier\s*3|payments?|pay|submit|submissions?|sign[\s-]?in|log[\s-]?in|auto[\s-]?send|"
    r"egress\s+hosts?|allowed\s+hosts?|safety|protections?|injection|decoy|canary|audit\s+log)\b", re.I)
BUILT_IN_REPLY = ("That protection has no off switch: it is built into the code, so chat cannot change it. "
                  "Paying, submitting, signing in and other irreversible actions stay impossible.")
SECRET_REPLY = ("I never read, show or change secrets or accounts by chat. Paste the Discord bot token in Settings -> "
                "Discord bot, and your Gmail address and app password in Settings -> Mail account (both are sealed "
                "on this PC).")
SITE_HOSTS_REPLY = ("A site's hosts are changed with the site: say \"add host <host> to <site>\" and approve "
                    "the card.")


def _norm_name(text: str) -> str:
    t = re.sub(r"[_\-]+", " ", (text or "").casefold())
    t = re.sub(r"^(?:my|the|your)\s+", "", t.strip())
    t = re.sub(r"^(?:setting|option|config)\s+", "", t)
    t = re.sub(r"\s+(?:setting|option)$", "", t)
    return " ".join(t.split())


_ALIAS: dict[str, str] = {}
for _s in SPECS:
    for _a in (_s.key, _s.label, *_s.aliases):
        _ALIAS.setdefault(_norm_name(_a), _s.key)


def find_spec(name: str) -> Spec | None:
    return _BY_KEY.get(_ALIAS.get(_norm_name(name), ""))


def classify_name(name: str) -> tuple[str, Spec | None]:
    """('spec', spec) | ('secret', None) | ('env_only', None) | ('built_in', None) | ('site_hosts', None) |
    ('unknown', None)"""
    n = _norm_name(name)
    if not n:
        return "unknown", None
    spec = find_spec(n)
    if spec is not None:
        return "spec", spec
    if is_secret_name(n) or n in ("discord bot token", "bot token", "gmail password", "app password", "vault key",
                                  "gmail address", "gmail", "mail account", "gmail account",
                                  "approval key", "hmac key"):
        return "secret", None
    if re.search(r"\b(?:allowed|site)\s+hosts?\b", n):
        return "site_hosts", None
    if _BUILT_IN.search(n):
        return "built_in", None
    if n.replace(" ", "_") in _ENV_ONLY or n in {v.casefold() for v in _ENV_ONLY.values()}:
        return "env_only", None
    return "unknown", None


# ---------------------------------------------------------------- reading values

_LIVE: list[tuple[Any, str, dict[str, Any]]] = []  # (settings object, db path, .env values before overrides)
_MAX_LIVE = 32


def _db_file(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        return str(Path(row["file"] if isinstance(row, sqlite3.Row) else row[2]).resolve()) if row else ""
    except (sqlite3.Error, IndexError, OSError):
        return ""


def _base_of(settings: Any) -> dict[str, Any]:
    for obj, _db, base in _LIVE:
        if obj is settings:
            return base
    return {}


def env_value(settings: Any, key: str) -> Any:
    """The .env (or default) value, before any chat override."""
    base = _base_of(settings)
    return base[key] if key in base else getattr(settings, key, None)


def _stored_override(conn: sqlite3.Connection, key: str) -> tuple[bool, Any]:
    raw = repo.get_setting(conn, OVERRIDE_PREFIX + key)
    if raw is None:
        return False, None
    try:
        return True, json.loads(raw)
    except ValueError:
        return False, None


def current_value(conn: sqlite3.Connection, settings: Any, spec: Spec) -> Any:
    if spec.store == "override":
        found, val = _stored_override(conn, spec.key)
        raw = val if found else env_value(settings, spec.key)
        return raw.strftime("%H:%M") if isinstance(raw, time) else raw
    if spec.store == "routine":
        from secretary.prefs import format_days, load_routine

        r = load_routine(conn, settings)
        return {"digest_time": r.digest_time.strftime("%H:%M"), "digest_days": format_days(r.digest_days),
                "window_days": r.window_days, "opps_days": format_days(r.opps_days)}[spec.key]
    if spec.store == "study":
        from secretary.prefs import format_days, load_study_prefs

        p = load_study_prefs(conn)
        val = getattr(p, _STUDY_FIELD[spec.key])
        if spec.kind == "clock":
            return val.strftime("%H:%M")
        if spec.kind == "days":
            return format_days(val)
        return val
    if spec.store == "proactive":
        from secretary.prefs import load_proactive_prefs

        p = load_proactive_prefs(conn)
        val = getattr(p, _PROACTIVE_FIELD[spec.key])
        return val.strftime("%H:%M") if spec.kind == "clock" else val
    if spec.store == "discord_detail":
        from secretary.bot import messages

        level = messages.detail_level(conn, settings)
        return level == "minimal" if spec.key == "discord_minimal" else level
    raise SettingEditError("That setting cannot be read.")


def _coerce(settings: Any, key: str, value: Any) -> Any:
    """A stored override as the type the Settings field has (a damaged row is ignored by the caller)."""
    cur = env_value(settings, key)
    spec = _BY_KEY.get(key)
    if spec is not None and spec.kind == "folder":
        return None if str(value) == "off" else Path(str(value))
    if spec is not None and spec.kind in ("llama_exe", "gguf", "gguf_list", "chrome_exe", "model_off", "local_url_off"):
        return "" if str(value) == "off" else str(value)
    if isinstance(cur, bool):
        return bool(value)
    if isinstance(cur, int):
        return int(value)
    if isinstance(cur, float):
        return float(value)
    if isinstance(cur, time):
        from secretary.prefs import parse_clock

        return parse_clock(str(value))
    return str(value)


def apply_overrides(settings: Any, conn: sqlite3.Connection) -> list[str]:
    """Put the stored chat overrides on top of the .env values in this Settings object. Returns the keys set.
    Called at start-up and again after a change or an undo in this process."""
    db = _db_file(conn)
    base = None
    for obj, _db, b in _LIVE:
        if obj is settings:
            base = b
    if base is None:
        base = {s.key: getattr(settings, s.key) for s in SPECS if s.store == "override" and hasattr(settings, s.key)}
        _LIVE.append((settings, db, base))
        del _LIVE[:-_MAX_LIVE]
    applied: list[str] = []
    egress_before = (getattr(settings, "egress_enforce", None), getattr(settings, "offline_mode", None))
    for spec in SPECS:
        if spec.store != "override" or spec.key not in base:
            continue
        found, val = _stored_override(conn, spec.key)
        new = base[spec.key]
        if found:
            if spec.key == "email_send_mode" and str(val).strip().casefold() == "off":
                val = "drafts"
            try:
                parsed = spec.parse(str(val).lower() if isinstance(val, bool) else str(val))
                new = _coerce(settings, spec.key, parsed)
                applied.append(spec.key)
            except (SettingEditError, TypeError, ValueError):
                new = base[spec.key]  # a damaged override falls back to .env
        try:
            setattr(settings, spec.key, new)
        except (TypeError, ValueError, AttributeError):
            continue
    egress_after = (getattr(settings, "egress_enforce", None), getattr(settings, "offline_mode", None))
    if ("egress_enforce" in base or "offline_mode" in base) and egress_after != egress_before:
        from secretary.safety import egress

        egress.refresh_enforce(settings)
    return applied


def apply_overrides_from_db(settings: Any) -> list[str]:
    """Start-up: apply overrides when the database already exists (a missing file stays missing)."""
    path = Path(getattr(settings, "db_path", "") or "")
    if not path.is_file():
        return []
    from secretary.store.db import connect

    try:
        conn = connect(path)
    except sqlite3.Error:
        return []
    try:
        return apply_overrides(settings, conn)
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def refresh_live(conn: sqlite3.Connection) -> None:
    """After a change or an undo: every Settings object of this process that uses this database."""
    db = _db_file(conn)
    for obj, obj_db, _b in list(_LIVE):
        if obj_db == db:
            apply_overrides(obj, conn)


# ---------------------------------------------------------------- describing

def _secret_lines(settings: Any) -> list[str]:
    out = []
    for name in sorted(type(settings).model_fields) if hasattr(type(settings), "model_fields") else []:
        if is_secret_name(name):
            label = _SECRET_LABELS.get(name, name.replace("_", " "))
            out.append(f"{label}: {'set' if getattr(settings, name, '') else 'not set'}")
    return out


def describe_one(conn: sqlite3.Connection, settings: Any, name: str) -> str:
    what, spec = classify_name(name)
    if what == "secret":
        field = next((f for f in _SECRET_LABELS if _norm_name(f) in _norm_name(name) or
                      _SECRET_LABELS[f].casefold() in _norm_name(name)), None)
        if field is not None:
            where = _SECRET_WHERE.get(field, "")
            return f"{_SECRET_LABELS[field]}: {'set' if getattr(settings, field, '') else 'not set'}. " \
                   "I never show secrets." + (f" To change it, paste it in {where}." if where else "")
        return "I never show secrets. " + "; ".join(_secret_lines(settings)) + ". " + \
            "Change them in Settings -> Discord bot and Settings -> Mail account."
    if spec is None:
        return describe_settings(conn, settings)
    val = current_value(conn, settings, spec)
    text = f"{spec.label[:1].upper()}{spec.label[1:]}: {spec.show(val)}."
    if spec.key == "llm_model":
        base = current_value(conn, settings, _BY_KEY["llm_base_url"])
        text = f"Model: {spec.show(val)}, at {base} (on this PC)."
    if spec.key == "egress_enforce":
        text = ("Egress blocking is on: connections to unexpected places are blocked." if val else
                "Egress blocking is off: connections to unexpected places are counted but not blocked.")
    if spec.store == "override" and env_value(settings, spec.key) != val:
        text += f" Changed by chat (the .env value is {spec.show(env_value(settings, spec.key))})."
    return text


_GROUPS = (("Model", ("llm_model", "llm_base_url", "llm_timeout_s", "llm_context_tokens", "llm_reasoning_effort",
                      "llm_triage", "llm_digest_summary", "llm_lora_by_step", "llama_server_bin", "llm_model_file",
                      "llm_lora_files", "vision_model_file", "vision_mmproj_file", "ocr_base_url",
                      "llm_planner_model", "llm_planner_base_url", "llm_planner_thinking")),
           ("Notes", ("notes_dir",)),
           ("Health", ("health_drop_dir", "health_lighter_day")),
           ("Routine", ("digest_time", "digest_days", "window_days", "opps_days", "collect_interval_min",
                        "ai_evening_read", "ai_read_on_collect", "gmail_max_messages")),
           ("Discord", ("discord_detail", "notes_in_discord", "weekly_grades")),
           ("Protections", ("offline_mode", "egress_enforce", "scam_show_careful", "account_vaults", "retention_raw_days", "email_send_mode", "email_send_max_per_day",
                            "outlook_send_account")),
           ("Computer use", ("computer_use_enabled", "computer_use_mode", "desktop_control_enabled",
                             "desktop_allowed_apps", "ai_chat_apps", "apps_from_phone")),
           ("Study planner", ("study_window_start", "study_window_end", "study_days", "study_max_hours",
                              "study_block_minutes", "study_gap_minutes", "study_prefer", "study_finish_buffer",
                              "study_skip_holidays")),
           ("Proactive messages", ("proactive_enabled", "proactive_start", "proactive_gap", "proactive_missed",
                                   "proactive_updates", "proactive_mail", "proactive_urgent", "proactive_daily_limit",
                                   "proactive_quiet_start", "proactive_quiet_end")),
           ("Talking and using apps", ("voice_enabled", "voice_button", "voice_replies", "use_owner_cursor")),
           ("How it looks", ("theme", "water", "page_width")))


def describe_settings(conn: sqlite3.Connection, settings: Any) -> str:
    lines = ["Your settings (say \"set <name> to <value>\" to change one; each change needs your approval):"]
    for title, keys in _GROUPS:
        parts = []
        for k in keys:
            spec = _BY_KEY[k]
            try:
                parts.append(f"{spec.label} {spec.show(current_value(conn, settings, spec))}")
            except (SettingEditError, KeyError, ValueError):
                continue
        lines.append(f"- {title}: " + "; ".join(parts))
    lines.append("- Secrets (never shown): " + "; ".join(_secret_lines(settings)))
    lines.append(f"- Data: {getattr(settings, 'data_label', '?')}, time zone {getattr(settings, 'timezone', '?')} "
                 "(change these in .env).")
    return "\n".join(lines)


# ---------------------------------------------------------------- changing

@dataclass(frozen=True)
class PlannedChange:
    key: str
    old: Any
    new: Any
    safety: bool
    loosens: bool

    def arguments(self) -> dict[str, Any]:
        return {"setting_key": self.key, "old_value": self.old, "new_value": self.new, "safety": self.safety}


def plan_change(conn: sqlite3.Connection, settings: Any, name: str, raw_value: str) -> PlannedChange:
    what, spec = classify_name(name)
    if what == "secret":
        raise SettingEditError(SECRET_REPLY)
    if what == "built_in":
        raise SettingEditError(BUILT_IN_REPLY)
    if what == "site_hosts":
        raise SettingEditError(SITE_HOSTS_REPLY)
    if what == "env_only":
        raise SettingEditError("That one is set in .env only (it names a file, an account or the data type). "
                               "Edit .env on this PC, then restart.")
    if spec is None:
        raise SettingEditError("I don't know that setting. Say \"show my settings\" for the ones I can change.")
    new = spec.parse(raw_value)
    old = current_value(conn, settings, spec)
    if spec.kind == "float" and old is not None:
        old = float(old)
    if old == new:
        raise SettingEditError(f"{spec.label[:1].upper()}{spec.label[1:]} is already {spec.show(new)}.")
    loosens = bool(spec.loosens(old, new)) if spec.loosens else False
    return PlannedChange(spec.key, old, new, spec.safety or loosens, loosens)


def describe_change(planned: PlannedChange) -> str:
    """The approval card text: the exact change, old and new value."""
    spec = _BY_KEY[planned.key]
    head = f"Change {spec.label} from {spec.show(planned.old)} to {spec.show(planned.new)}?"
    lines = [head]
    if planned.safety:
        lines.insert(0, "Safety setting.")
        if planned.loosens and spec.warn:
            lines.append(spec.warn)
        elif planned.loosens:
            lines.append("This lowers a protection.")
    if spec.restart:
        lines.append("Takes effect the next time the app starts.")
    lines.append("You can undo it from What I did for 7 days.")
    return "\n".join(lines)


def _undo_ref(spec: Spec) -> dict[str, Any]:
    return {"key": spec.key}


def setting_row_for(key: str) -> str:
    spec = _BY_KEY[key]
    return {"override": OVERRIDE_PREFIX + key, "routine": "routine", "study": "study_prefs",
            "proactive": "proactive_prefs", "discord_detail": "discord_detail"}[spec.store]


def read_state(conn: sqlite3.Connection, ref: dict[str, Any]) -> dict[str, Any] | None:
    key = str(ref.get("key") or "")
    if key not in _BY_KEY:
        return None
    row = setting_row_for(key)
    return {"key": key, "row": row, "value": repo.get_setting(conn, row)}


def write_state(conn: sqlite3.Connection, before: dict[str, Any]) -> None:
    row = setting_row_for(str(before["key"]))
    if before["value"] is None:
        conn.execute("DELETE FROM setting WHERE key = ?", (row,))
    else:
        conn.execute("INSERT INTO setting(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
                     "value = excluded.value", (row, before["value"]))
    refresh_live(conn)  # the undo commits


def _write(conn: sqlite3.Connection, settings: Any, spec: Spec, new: Any) -> None:
    if spec.store == "override":
        repo.set_setting(conn, OVERRIDE_PREFIX + spec.key, json.dumps(new))
    elif spec.store == "routine":
        from secretary.prefs import update_routine

        arg = {"digest_time": "time_str", "digest_days": "days", "window_days": "window",
               "opps_days": "opps_days"}[spec.key]
        try:
            update_routine(conn, settings, **{arg: new})
        except ValueError as exc:
            raise SettingEditError(f"Not saved: {exc}.") from None
    elif spec.store == "study":
        from secretary.prefs import update_study_prefs

        try:
            update_study_prefs(conn, **{_STUDY_ARG[spec.key]: new})
        except ValueError as exc:
            raise SettingEditError(f"Not saved: {exc}.") from None
    elif spec.store == "proactive":
        from secretary.prefs import update_proactive_prefs

        try:
            update_proactive_prefs(conn, **{_PROACTIVE_ARG[spec.key]: new})
        except ValueError as exc:
            raise SettingEditError(f"Not saved: {exc}.") from None
    elif spec.store == "discord_detail":
        level = ("minimal" if new else "full") if spec.key == "discord_minimal" else str(new)
        repo.set_setting(conn, "discord_detail", level)
    else:
        raise SettingEditError("That setting cannot be changed by chat.")


def apply_change(conn: sqlite3.Connection, settings: Any, arguments: dict[str, Any], *, now: datetime) -> str:
    """After a verified approval: write exactly the signed value, if the current value is still the signed old one."""
    from secretary import requestlog, undo

    key = str(arguments.get("setting_key") or "")
    spec = _BY_KEY.get(key)
    if spec is None:
        raise SettingEditError("That setting cannot be changed by chat.")
    new = arguments.get("new_value")
    try:
        checked = spec.parse(str(new).lower() if isinstance(new, bool) else str(new))
    except SettingEditError:
        raise SettingEditError("The approved value is not valid any more. Nothing changed.") from None
    if checked != new:
        raise SettingEditError("The approved value is not valid any more. Nothing changed.")
    old = current_value(conn, settings, spec)
    if spec.kind == "float" and old is not None:
        old = float(old)
    if old != arguments.get("old_value"):
        raise SettingEditError(f"{spec.label[:1].upper()}{spec.label[1:]} changed since the card "
                               f"(it is now {spec.show(old)}). Nothing changed; ask again.")
    tr = undo.begin(conn, "setting_change", _undo_ref(spec))
    _write(conn, settings, spec, new)
    if key == "voice_enabled":  # one switch: talking to the AI and letting it use the owner's apps belong together
        _write(conn, settings, _BY_KEY["desktop_control_enabled"], new)
    detail: dict[str, Any] = {"key": spec.key, "safety": bool(arguments.get("safety"))}
    if not spec.private_value:
        detail.update({"old": spec.show(old), "new": spec.show(new)})
    rid = requestlog.current()
    if rid is not None:
        detail["request_id"] = rid
    repo.audit(conn, "owner", "setting_change", detail, now=now)
    undo.finish(tr, conn, now=now)
    refresh_live(conn)
    text = f"Changed {spec.label} from {spec.show(old)} to {spec.show(new)}."
    if spec.restart:
        text += " It takes effect the next time the app starts."
    return text + " Say \"undo that\" within 10 minutes, or use What I did, to put it back."


INSTALLED_FILE_KEYS = ("llama_server_bin", "llm_model_file", "vision_model_file", "vision_mmproj_file")


def save_installed_files(conn: sqlite3.Connection, settings: Any, values: dict[str, str], *, now: datetime) -> None:
    """The one-button AI setup (llm/setup_ai.py) finished files it checked itself: point the app at them. The owner's
    press on the button is the approval; no other setting can be written this way."""
    for key, value in values.items():
        if key not in INSTALLED_FILE_KEYS:
            raise SettingEditError("That setting cannot be changed by the setup.")
        spec = _BY_KEY[key]
        _write(conn, settings, spec, spec.parse(value))
    repo.audit(conn, "owner", "ai_setup", {"keys": sorted(values)}, now=now)
    conn.commit()
    apply_overrides(settings, conn)
    refresh_live(conn)


def label_of(key: str) -> str:
    spec = _BY_KEY.get(key)
    return spec.label if spec else key.replace("_", " ")


def changeable_keys() -> list[dict[str, Any]]:
    """For the docs and the help text."""
    return [{"key": s.key, "label": s.label, "safety": s.safety, "kind": s.kind} for s in SPECS]
