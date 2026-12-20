"""Secrets the owner pastes into the dashboard (the Discord bot token, the Gmail address and app password), so
first-run setup needs no .env.

Each value is sealed with Windows DPAPI (the same protection as the finance vault's evidence: only this Windows
account on this PC can read it) in data/secrets.json. Elsewhere it is stored as written, in a file only the owner
can read, and the page says so. A saved value wins over the one in .env. Nothing here ever returns, logs or prints
a value: callers get "set" or "not set", where it came from and how it is protected.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from secretary.store.finance_db import _DPAPI_PREFIX, seal, unseal

FILE_NAME = "secrets.json"
NAMES = ("discord_bot_token", "gmail_address", "gmail_app_password")
# A Discord bot token: three dot-separated base64url parts (id, time, signature). Checked so a pasted
# sentence, an id or an application secret is refused before it is stored.
_DISCORD_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{20,}$")
# A Google app password: 16 letters, shown by Google in four groups of four.
_APP_PASSWORD_RE = re.compile(r"^[a-z]{16}$")
_ADDRESS_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")


class SecretError(ValueError):
    """A fixed, owner-facing sentence. It never holds the value."""


def _path(settings: Any) -> Path:
    return Path(settings.db_path).parent / FILE_NAME


def _read(settings: Any) -> dict[str, dict[str, str]]:
    try:
        data = json.loads(_path(settings).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(settings: Any, data: dict[str, dict[str, str]]) -> None:
    path = _path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)  # owner only, where the file system has modes
    except OSError:
        pass
    os.replace(tmp, path)


def check(name: str, value: str) -> str:
    if name not in NAMES:
        raise SecretError("That setting can't be saved here.")
    v = (value or "").strip()
    if name == "gmail_address":
        if not _ADDRESS_RE.match(v):
            raise SecretError("That is not an email address. Type the Gmail address your PolyU mail is forwarded to.")
        return v.lower()
    if name == "gmail_app_password":
        v = "".join(v.split()).lower()
        if not _APP_PASSWORD_RE.match(v):
            raise SecretError("That does not look like a Google app password (16 letters). Your normal Google "
                              "password does not work here: make an app password in your Google Account, under "
                              "Security, 2-Step Verification, App passwords.")
        return v
    if v.lower().startswith("bot "):
        v = v[4:].strip()
    if not _DISCORD_TOKEN_RE.match(v):
        raise SecretError("That does not look like a Discord bot token. In the Discord Developer Portal open your "
                          "app, then Bot, press Reset Token and copy the long value with two dots in it.")
    return v


def save(settings: Any, name: str, value: str, *, now: datetime) -> dict[str, Any]:
    v = check(name, value)
    data = _read(settings)
    data[name] = {"value": seal(v), "saved": now.isoformat(timespec="seconds")}
    _write(settings, data)
    setattr(settings, name, v)  # the running dashboard uses it at once; the bot reads it when it starts
    return describe(settings, name)


def save_many(settings: Any, values: dict[str, str], *, now: datetime) -> None:
    """Check every value first, then save them together (nothing is saved if one is wrong)."""
    checked = {name: check(name, value) for name, value in values.items()}
    data = _read(settings)
    for name, v in checked.items():
        data[name] = {"value": seal(v), "saved": now.isoformat(timespec="seconds")}
    _write(settings, data)
    for name, v in checked.items():
        setattr(settings, name, v)


def stored_value(settings: Any, name: str) -> str:
    """The saved value, for the code that uses it (never for a page, a log or a reply)."""
    entry = _read(settings).get(name) or {}
    return unseal(str(entry["value"])) if entry.get("value") else ""


def clear(settings: Any, name: str, *, env_value: str = "") -> dict[str, Any]:
    if name not in NAMES:
        raise SecretError("That setting can't be cleared here.")
    data = _read(settings)
    data.pop(name, None)
    _write(settings, data)
    setattr(settings, name, env_value)  # back to what .env says, if anything
    return describe(settings, name)


def describe(settings: Any, name: str) -> dict[str, Any]:
    """Set or not, where from and how protected. Never the value or any part of it."""
    entry = _read(settings).get(name) or {}
    if entry.get("value"):
        return {"set": True, "source": "app",
                "protection": "windows" if str(entry["value"]).startswith(_DPAPI_PREFIX) else "file",
                "saved": entry.get("saved")}
    if str(getattr(settings, name, "") or "").strip():
        return {"set": True, "source": "env", "protection": "env", "saved": None}
    return {"set": False, "source": None, "protection": None, "saved": None}


def apply(settings: Any) -> list[str]:
    """Put saved secrets into the settings at start-up (a saved value wins over .env). Returns the names applied."""
    done = []
    for name, entry in _read(settings).items():
        if name in NAMES and isinstance(entry, dict) and entry.get("value"):
            try:
                setattr(settings, name, unseal(str(entry["value"])))
                done.append(name)
            except (OSError, ValueError):
                pass  # sealed by another Windows account: the page shows it as not usable
    return done
