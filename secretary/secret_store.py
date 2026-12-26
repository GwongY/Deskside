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

from secretary.store import vault_lock
from secretary.store.finance_db import _DPAPI_PREFIX, seal, unseal

FILE_NAME = "secrets.json"
NAMES = ("discord_bot_token", "gmail_address", "gmail_app_password")
# A Discord bot token: three dot-separated base64url parts (id, time, signature). Checked so a pasted
# sentence, an id or an application secret is refused before it is stored.
_DISCORD_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{20,}$")
# A Google app password: 16 letters, shown by Google in four groups of four.
_APP_PASSWORD_RE = re.compile(r"^[a-z]{16}$")
_ADDRESS_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")


# What .env (or the environment) gave each field before a saved value replaced it, per database, so Remove goes
# back to that and never re-reads .env from the current folder.
_ENV_VALUES: dict[tuple[str, str], str] = {}


def _key(settings: Any, name: str) -> tuple[str, str]:
    try:
        db = str(Path(settings.db_path).resolve())
    except (OSError, TypeError):
        db = str(settings.db_path)
    return db, name


def _remember_env(settings: Any, name: str) -> None:
    _ENV_VALUES.setdefault(_key(settings, name), str(getattr(settings, name, "") or ""))


class SecretError(ValueError):
    """A fixed, owner-facing sentence. It never holds the value."""


def _path(settings: Any) -> Path:
    return Path(settings.db_path).parent / FILE_NAME


def _seal_for(settings: Any, text: str) -> str:
    return seal(text, data_dir=_path(settings).parent)


def _unseal_for(settings: Any, stored: str) -> str:
    return unseal(stored, data_dir=_path(settings).parent)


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
            raise SecretError("That is not an email address. Type the Gmail address your school mail is forwarded to.")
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
    _remember_env(settings, name)
    data = _read(settings)
    data[name] = {"value": _seal_for(settings, v), "saved": now.isoformat(timespec="seconds")}
    _write(settings, data)
    setattr(settings, name, v)  # the running dashboard uses it at once; the bot reads it when it starts
    return describe(settings, name)


def save_many(settings: Any, values: dict[str, str], *, now: datetime) -> None:
    """Check every value first, then save them together (nothing is saved if one is wrong)."""
    checked = {name: check(name, value) for name, value in values.items()}
    for name in checked:
        _remember_env(settings, name)
    data = _read(settings)
    for name, v in checked.items():
        data[name] = {"value": _seal_for(settings, v), "saved": now.isoformat(timespec="seconds")}
    _write(settings, data)
    for name, v in checked.items():
        setattr(settings, name, v)


def stored_value(settings: Any, name: str) -> str:
    """The saved value, for the code that uses it (never for a page, a log or a reply)."""
    entry = _read(settings).get(name) or {}
    return _unseal_for(settings, str(entry["value"])) if entry.get("value") else ""


def clear(settings: Any, name: str, *, env_value: str | None = None) -> dict[str, Any]:
    if name not in NAMES:
        raise SecretError("That setting can't be cleared here.")
    data = _read(settings)
    data.pop(name, None)
    _write(settings, data)
    if env_value is None:
        env_value = _ENV_VALUES.get(_key(settings, name), "")
    setattr(settings, name, env_value)  # back to what .env gave when the app started, if anything
    return describe(settings, name)


def describe(settings: Any, name: str) -> dict[str, Any]:
    """Set or not, where from and how protected. Never the value or any part of it."""
    entry = _read(settings).get(name) or {}
    if entry.get("value"):
        raw = str(entry["value"])
        prot = ("passphrase" if raw.startswith(vault_lock.VLOCK_PREFIX)
                else "windows" if raw.startswith(_DPAPI_PREFIX) else "file")
        return {"set": True, "source": "app", "protection": prot, "saved": entry.get("saved")}
    if str(getattr(settings, name, "") or "").strip():
        return {"set": True, "source": "env", "protection": "env", "saved": None}  # from .env (Remove keeps it)
    return {"set": False, "source": None, "protection": None, "saved": None}


def apply(settings: Any) -> list[str]:
    """Put saved secrets into the settings at start-up (a saved value wins over .env). Returns the names applied."""
    done = []
    for name, entry in _read(settings).items():
        if name in NAMES and isinstance(entry, dict) and entry.get("value"):
            _remember_env(settings, name)
            try:
                setattr(settings, name, _unseal_for(settings, str(entry["value"])))
                done.append(name)
            except (OSError, ValueError, vault_lock.VaultLockedError):
                pass  # locked or sealed by another Windows account: applied once unlocked
    return done


# ---------------------------------------------------------------- more Gmail accounts (after the first one)

MAX_MORE_ACCOUNTS = 4
_MORE = "gmail_more_accounts"


def _more(settings: Any) -> list[dict[str, str]]:
    entry = _read(settings).get(_MORE) or {}
    try:
        rows = json.loads(_unseal_for(settings, str(entry["value"]))) if entry.get("value") else []
    except (OSError, ValueError, KeyError, vault_lock.VaultLockedError):
        rows = []
    return [r for r in rows if isinstance(r, dict) and r.get("address") and r.get("password")]


def _write_more(settings: Any, rows: list[dict[str, str]], now: datetime) -> None:
    data = _read(settings)
    if rows:
        data[_MORE] = {"value": _seal_for(settings, json.dumps(rows)), "saved": now.isoformat(timespec="seconds")}
    else:
        data.pop(_MORE, None)
    _write(settings, data)


def add_more_account(settings: Any, address: str, password: str, *, now: datetime) -> None:
    """Another Gmail to read besides the first one (for example a second forwarding address)."""
    addr, pw = check("gmail_address", address), check("gmail_app_password", password)
    if not str(getattr(settings, "gmail_address", "") or "").strip():
        raise SecretError("Add your first mail account above first.")
    if addr == str(settings.gmail_address).strip().lower():
        raise SecretError("That Gmail is already your first account.")
    rows = [r for r in _more(settings) if r["address"] != addr]
    if len(rows) >= MAX_MORE_ACCOUNTS:
        raise SecretError(f"You can add up to {MAX_MORE_ACCOUNTS} more accounts. Remove one first.")
    rows.append({"address": addr, "password": pw})
    _write_more(settings, rows, now)


def remove_more_account(settings: Any, address: str, *, now: datetime) -> bool:
    rows = _more(settings)
    keep = [r for r in rows if r["address"] != (address or "").strip().lower()]
    _write_more(settings, keep, now)
    return len(keep) != len(rows)


def mail_accounts(settings: Any) -> list[tuple[str, str]]:
    """Every Gmail to read: the first account, then the others. For the collector only (holds passwords)."""
    out: list[tuple[str, str]] = []
    if getattr(settings, "gmail_configured", False):
        out.append((str(settings.gmail_address).strip(), str(settings.gmail_app_password)))
    if out:
        out += [(r["address"], r["password"]) for r in _more(settings)]
    return out


def more_account_addresses(settings: Any) -> list[str]:
    return [r["address"] for r in _more(settings)]


# ---------------------------------------------------------------- sealed friend keys (secretary/friends/)

_FRIEND_KEYS = "friend_keys"


def _secrets_file(db_path: Path | str) -> Path:
    return Path(db_path).parent / FILE_NAME


def _read_db_secrets(db_path: Path | str) -> dict[str, Any]:
    try:
        data = json.loads(_secrets_file(db_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_db_secrets(db_path: Path | str, data: dict[str, Any]) -> None:
    path = _secrets_file(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def save_friend_keys(
    db_path: Path | str,
    friend_id: int,
    *,
    accepts_key: str,
    sends_key: str,
    now: datetime,
) -> None:
    data_dir = Path(db_path).parent
    data = _read_db_secrets(db_path)
    fkeys = data.get(_FRIEND_KEYS)
    if not isinstance(fkeys, dict):
        fkeys = {}
    fkeys[str(int(friend_id))] = {
        "accepts": seal(accepts_key, data_dir=data_dir),
        "sends": seal(sends_key, data_dir=data_dir),
        "saved": now.isoformat(timespec="seconds"),
    }
    data[_FRIEND_KEYS] = fkeys
    _write_db_secrets(db_path, data)


def load_friend_key(db_path: Path | str, friend_id: int, side: str) -> str | None:
    if side not in ("accepts", "sends"):
        return None
    data = _read_db_secrets(db_path)
    fkeys = data.get(_FRIEND_KEYS)
    if not isinstance(fkeys, dict):
        return None
    entry = fkeys.get(str(int(friend_id)))
    if not isinstance(entry, dict) or not entry.get(side):
        return None
    try:
        return unseal(str(entry[side]), data_dir=Path(db_path).parent)
    except Exception:  # noqa: BLE001 - unreadable sealed key treated as absent
        return None


def delete_friend_keys(db_path: Path | str, friend_id: int) -> None:
    data = _read_db_secrets(db_path)
    fkeys = data.get(_FRIEND_KEYS)
    if not isinstance(fkeys, dict):
        return
    if fkeys.pop(str(int(friend_id)), None) is None:
        return
    if fkeys:
        data[_FRIEND_KEYS] = fkeys
    else:
        data.pop(_FRIEND_KEYS, None)
    _write_db_secrets(db_path, data)


def list_friend_accepts_keys(db_path: Path | str) -> list[tuple[int, str]]:
    data = _read_db_secrets(db_path)
    fkeys = data.get(_FRIEND_KEYS)
    if not isinstance(fkeys, dict):
        return []
    out: list[tuple[int, str]] = []
    data_dir = Path(db_path).parent
    for fid_str, entry in fkeys.items():
        if not fid_str.isdigit() or not isinstance(entry, dict) or not entry.get("accepts"):
            continue
        try:
            out.append((int(fid_str), unseal(str(entry["accepts"]), data_dir=data_dir)))
        except Exception:  # noqa: BLE001
            continue
    return out


# ---------------------------------------------------------------- private calendar links (pipeline/calendar_sync.py)

_CALENDARS = "calendar_links"


def calendar_links(settings: Any) -> dict[int, str]:
    """Calendar id -> its private link. For the calendar reader only: a link works like a password."""
    out: dict[int, str] = {}
    for cid, sealed in (_read(settings).get(_CALENDARS) or {}).items():
        try:
            out[int(cid)] = _unseal_for(settings, str(sealed))
        except (OSError, ValueError, vault_lock.VaultLockedError):
            continue  # locked, or sealed by another Windows account
    return out


def save_calendar_link(settings: Any, calendar_id: int, link: str, *, now: datetime) -> None:
    data = _read(settings)
    data[_CALENDARS] = {**(data.get(_CALENDARS) or {}), str(int(calendar_id)): _seal_for(settings, link)}
    _write(settings, data)


def delete_calendar_link(settings: Any, calendar_id: int) -> None:
    data = _read(settings)
    links = data.get(_CALENDARS) or {}
    if links.pop(str(int(calendar_id)), None) is not None:
        data[_CALENDARS] = links
        _write(settings, data)
