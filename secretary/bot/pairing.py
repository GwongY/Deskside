"""DM pairing: only accounts the owner approved on this PC may talk to the bot (docs/HERMES_IDEAS_SPEC.md, part 3).

How it works:
- A Discord account that is not approved sends the bot a DM. Depending on the mode it gets an 8-character
  pairing code, one short decline, or nothing. It never gets data, and its text never reaches the model.
- The owner approves the code on this PC only: the dashboard (Settings, Who can talk to your bot) or
  `secretary pairing approve CODE`. Nothing in Discord can approve a code, so an account that only has
  Discord access cannot pair itself.
- DISCORD_OWNER_ID in .env keeps working as before; pairing is how an owner who never copied an id gets in.

Settings chosen for a one-owner student bot (not copied from any other project):
- codes: 8 characters from an alphabet without 0, O, 1, I or L, made with `secrets`;
- a code lasts 15 minutes; one code per Discord account per 15 minutes; at most 2 pending codes;
- 3 wrong codes lock approval for 30 minutes;
- only an HMAC-SHA256 of each code is stored, keyed by a per-install key kept outside the pairing folder;
  codes are never logged.

Files (next to the database, so a test database gets its own): `pairing/discord-pending.json`,
`pairing/discord-approved.json`, `pairing/limits.json`, and the key in `.pairing_key`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L
CODE_LENGTH = 8
CODE_TTL = timedelta(minutes=15)
REQUEST_EVERY = timedelta(minutes=15)
MAX_PENDING = 2
MAX_FAILED = 3
LOCKOUT = timedelta(minutes=30)
DECLINE_QUIET = timedelta(hours=24)
PLATFORM = "discord"

Decision = Literal["allow", "pair", "decline", "ignore"]
Mode = Literal["auto", "pair", "decline", "ignore"]

_lock = threading.Lock()


@dataclass(frozen=True)
class Approved:
    user_id: int
    name: str
    approved_at: str
    last_seen: str | None = None


@dataclass(frozen=True)
class Pending:
    request_id: str
    user_id: int
    name: str
    created_at: str
    expires_at: str


def _utc(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s)


def normalize_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


class PairingStore:
    def __init__(self, base_dir: Path | str, platform: str = PLATFORM) -> None:
        self.base = Path(base_dir)
        self.dir = self.base / "pairing"
        self.platform = platform

    @classmethod
    def for_settings(cls, settings) -> "PairingStore":
        return cls(Path(settings.db_path).parent)

    # ---- files ---------------------------------------------------------------------------------
    def _path(self, name: str) -> Path:
        return self.dir / name

    def _read(self, name: str, default):
        try:
            return json.loads(self._path(name).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return default

    def _write(self, name: str, data) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self._path(name)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        _owner_only(tmp)
        os.replace(tmp, path)

    def _key(self) -> bytes:
        path = self.base / ".pairing_key"
        try:
            key = path.read_bytes()
            if len(key) >= 32:
                return key
        except FileNotFoundError:
            pass
        self.base.mkdir(parents=True, exist_ok=True)
        key = secrets.token_bytes(32)
        path.write_bytes(key)
        _owner_only(path)
        return key

    def _digest(self, code: str) -> str:
        return hmac.new(self._key(), normalize_code(code).encode("ascii"), hashlib.sha256).hexdigest()

    @property
    def _pending_name(self) -> str:
        return f"{self.platform}-pending.json"

    @property
    def _approved_name(self) -> str:
        return f"{self.platform}-approved.json"

    # ---- reading -------------------------------------------------------------------------------
    def list_approved(self) -> list[Approved]:
        data = self._read(self._approved_name, {})
        return [Approved(user_id=int(uid), name=str(v.get("name", "")), approved_at=str(v.get("approved_at", "")),
                         last_seen=v.get("last_seen")) for uid, v in sorted(data.items(), key=lambda kv: kv[1].get("approved_at", ""))]

    def is_approved(self, user_id: int) -> bool:
        return str(int(user_id)) in self._read(self._approved_name, {})

    def first_approved_id(self) -> int:
        approved = self.list_approved()
        return approved[0].user_id if approved else 0

    def list_pending(self, *, now: datetime | None = None) -> list[Pending]:
        with _lock:
            pending = self._clean(_utc(now))
        return [Pending(request_id=rid, user_id=int(v["user_id"]), name=v.get("name", ""),
                        created_at=v["created_at"], expires_at=v["expires_at"]) for rid, v in pending.items()]

    def locked_until(self, *, now: datetime | None = None) -> datetime | None:
        limits = self._read("limits.json", {})
        until = limits.get("locked_until")
        if until and _parse(until) > _utc(now):
            return _parse(until)
        return None

    # ---- changing ------------------------------------------------------------------------------
    def _clean(self, now: datetime) -> dict:
        pending = self._read(self._pending_name, {})
        fresh = {k: v for k, v in pending.items() if isinstance(v, dict) and "expires_at" in v
                 and _parse(v["expires_at"]) > now and v.get("hash")}
        if fresh != pending:
            self._write(self._pending_name, fresh)
        return fresh

    def request_code(self, user_id: int, name: str = "", *, now: datetime | None = None) -> str | None:
        """A new code for this account, or None (already approved, asked too recently, too many
        pending, or approval locked). The code itself is returned once and never stored."""
        t = _utc(now)
        with _lock:
            if self.is_approved(user_id) or self.locked_until(now=t):
                return None
            limits = self._read("limits.json", {})
            last = limits.get("requests", {}).get(str(user_id))
            if last and t - _parse(last) < REQUEST_EVERY:
                return None
            pending = self._clean(t)
            pending = {k: v for k, v in pending.items() if int(v["user_id"]) != int(user_id)}
            if len(pending) >= MAX_PENDING:
                return None
            code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
            pending[secrets.token_hex(6)] = {"hash": self._digest(code), "user_id": int(user_id),
                                             "name": name[:64], "created_at": _iso(t),
                                             "expires_at": _iso(t + CODE_TTL)}
            self._write(self._pending_name, pending)
            limits.setdefault("requests", {})[str(user_id)] = _iso(t)
            self._write("limits.json", limits)
            return code

    def approve(self, code: str, *, now: datetime | None = None) -> Approved | None:
        """Approve the account that holds this code. Wrong codes count toward the lockout."""
        t = _utc(now)
        with _lock:
            if self.locked_until(now=t):
                return None
            pending = self._clean(t)
            digest = self._digest(code)
            match = next((rid for rid, v in pending.items() if hmac.compare_digest(v["hash"], digest)), None)
            limits = self._read("limits.json", {})
            if match is None:
                limits["failed"] = int(limits.get("failed", 0)) + 1
                if limits["failed"] >= MAX_FAILED:
                    limits["locked_until"] = _iso(t + LOCKOUT)
                    limits["failed"] = 0
                self._write("limits.json", limits)
                return None
            entry = pending.pop(match)
            self._write(self._pending_name, pending)
            limits["failed"] = 0
            self._write("limits.json", limits)
            approved = self._read(self._approved_name, {})
            approved[str(entry["user_id"])] = {"name": entry.get("name", ""), "approved_at": _iso(t),
                                               "last_seen": None}
            self._write(self._approved_name, approved)
            return Approved(user_id=int(entry["user_id"]), name=entry.get("name", ""), approved_at=_iso(t))

    def revoke(self, user_id: int) -> bool:
        """Remove an account. Any code it still holds is dropped too, so it cannot re-pair from it."""
        with _lock:
            approved = self._read(self._approved_name, {})
            existed = approved.pop(str(int(user_id)), None) is not None
            self._write(self._approved_name, approved)
            pending = self._read(self._pending_name, {})
            pending = {k: v for k, v in pending.items() if int(v.get("user_id", 0)) != int(user_id)}
            self._write(self._pending_name, pending)
            return existed

    def clear_pending(self) -> int:
        with _lock:
            n = len(self._read(self._pending_name, {}))
            self._write(self._pending_name, {})
            return n

    def touch(self, user_id: int, *, now: datetime | None = None) -> None:
        with _lock:
            approved = self._read(self._approved_name, {})
            if str(int(user_id)) in approved:
                approved[str(int(user_id))]["last_seen"] = _iso(_utc(now))
                self._write(self._approved_name, approved)

    # ---- decline mode --------------------------------------------------------------------------
    def should_decline(self, user_id: int, *, now: datetime | None = None) -> bool:
        """True once per DECLINE_QUIET per account: the first message gets one polite line, the rest nothing."""
        t = _utc(now)
        with _lock:
            limits = self._read("limits.json", {})
            last = limits.get("declined", {}).get(str(user_id))
            if last and t - _parse(last) < DECLINE_QUIET:
                return False
            limits.setdefault("declined", {})[str(user_id)] = _iso(t)
            self._write("limits.json", limits)
            return True


def _owner_only(path: Path) -> None:
    """Restrict a file to this user. POSIX: 0600. Windows: files under the user's profile already
    inherit a per-user ACL; os.chmod there only toggles read-only, so it is skipped."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def has_owner(settings, store: PairingStore | None = None) -> bool:
    store = store or PairingStore.for_settings(settings)
    return settings.discord_owner_id != 0 or bool(store.list_approved())


def decide(settings, user_id: int, *, is_dm: bool, store: PairingStore | None = None) -> Decision:
    """What to do with a message from this account. Server messages from strangers are always ignored."""
    store = store or PairingStore.for_settings(settings)
    if (settings.discord_owner_id != 0 and user_id == settings.discord_owner_id) or store.is_approved(user_id):
        return "allow"
    if not is_dm:
        return "ignore"
    mode: Mode = getattr(settings, "discord_unknown_dm", "auto")
    if mode == "auto":
        return "decline" if has_owner(settings, store) else "pair"
    return mode
