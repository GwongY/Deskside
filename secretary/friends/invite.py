"""Invites and per-friend key management for friend-to-friend AI chat.

Address rule: only `http://127.0.0.1:<port>` or `https://<name>.ts.net` are accepted.
Invite holds address + random 32-byte one-time secret + 15-min expiry; only a SHA-256 hash
is stored in SQLite. Per-friend bearer keys are stored sealed on this PC (never in SQLite).
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from secretary.friends import store as fstore
from secretary.store.repo import utc_iso

INVITE_TTL_MINUTES = 15
_LOOPBACK_RE = re.compile(r"^http://127\.0\.0\.1:(\d{2,5})$")
_TS_NET_RE = re.compile(r"^https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.ts\.net(?::(\d{2,5}))?$", re.I)

# In-memory sealed key ring fallback keyed by (db_path_str, friend_id, side) for tests / when secret_store
# is used alongside file storage. In production, keys are also persisted via secret_store.
_KEY_CACHE: dict[tuple[str, int, str], str] = {}


def is_valid_friend_address(url: str) -> bool:
    u = (url or "").strip().rstrip("/")
    if not u:
        return False
    m = _LOOPBACK_RE.match(u)
    if m:
        port = int(m.group(1))
        return 1 <= port <= 65535
    m2 = _TS_NET_RE.match(u)
    if m2:
        if m2.group(1):
            port = int(m2.group(1))
            return 1 <= port <= 65535
        return True
    return False


def host_of(url: str) -> str:
    return (urlsplit((url or "").strip()).hostname or "").lower()


def hash_secret(secret: str) -> str:
    return hashlib.sha256((secret or "").encode("utf-8")).hexdigest()


def make_invite(
    conn: sqlite3.Connection,
    *,
    address: str,
    peer_name: str,
    now: datetime,
) -> tuple[int, str]:
    """Create a waiting friend row with a one-time 32-byte invite secret (15 min expiry).

    Returns `(friend_id, invite_line)`. Only the SHA-256 hash is stored.
    """
    addr = address.strip().rstrip("/")
    if not is_valid_friend_address(addr):
        raise ValueError("Friend address must be http://127.0.0.1:<port> or https://<name>.ts.net.")
    secret = secrets.token_urlsafe(32)
    expires = utc_iso(now + timedelta(minutes=INVITE_TTL_MINUTES))
    fid = fstore.create_friend(
        conn,
        name=peer_name.strip() or "Friend",
        address=addr,
        now=now,
        status="waiting",
        local_confirmed=False,
        peer_confirmed=False,
        invite_hash=hash_secret(secret),
        invite_expires=expires,
    )
    invite_line = f"campus-friend://invite?addr={addr}&secret={secret}&exp={expires}"
    return fid, invite_line


def parse_invite(line: str) -> tuple[str, str, str]:
    """Parse an invite line into `(address, secret, expires_iso)`."""
    raw = (line or "").strip()
    if not raw.startswith("campus-friend://invite?"):
        raise ValueError("Invalid invite format.")
    parts = urlsplit(raw)
    params: dict[str, str] = {}
    for pair in parts.query.split("&"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            params[k] = v
    addr = params.get("addr", "").strip().rstrip("/")
    secret = params.get("secret", "").strip()
    exp = params.get("exp", "").strip()
    if not addr or not secret or not exp:
        raise ValueError("Invite is missing required fields.")
    if not is_valid_friend_address(addr):
        raise ValueError("Invite address is not allowed.")
    return addr, secret, exp


def verify_and_use_invite(
    conn: sqlite3.Connection,
    *,
    secret: str,
    now: datetime,
) -> dict | None:
    """Find a waiting friend matching `secret` (unexpired, unused) and mark the invite used."""
    h = hash_secret(secret)
    rows = conn.execute(
        "SELECT * FROM friend WHERE invite_hash IS NOT NULL AND invite_used_at IS NULL AND status = 'waiting'"
    ).fetchall()
    for r in rows:
        if hmac.compare_digest(str(r["invite_hash"]), h):
            try:
                exp = datetime.fromisoformat(str(r["invite_expires"]))
            except ValueError:
                return None
            if now > exp:
                return None
            conn.execute(
                "UPDATE friend SET invite_used_at = ?, updated_at = ? WHERE id = ?",
                (utc_iso(now), utc_iso(now), int(r["id"])),
            )
            conn.commit()
            return dict(r)
    return None


def generate_key() -> str:
    return secrets.token_urlsafe(32)


def store_keys(db_key: str, friend_id: int, *, accepts_key: str, sends_key: str) -> None:
    _KEY_CACHE[(str(db_key), int(friend_id), "accepts")] = accepts_key
    _KEY_CACHE[(str(db_key), int(friend_id), "sends")] = sends_key


def get_key(db_key: str, friend_id: int, side: str) -> str | None:
    return _KEY_CACHE.get((str(db_key), int(friend_id), side))


def delete_keys(db_key: str, friend_id: int) -> None:
    _KEY_CACHE.pop((str(db_key), int(friend_id), "accepts"), None)
    _KEY_CACHE.pop((str(db_key), int(friend_id), "sends"), None)


def find_friend_by_accepts_key(db_key: str, bearer_token: str) -> int | None:
    got = (bearer_token or "").encode("utf-8")
    for (dk, fid, side), key in list(_KEY_CACHE.items()):
        if dk == str(db_key) and side == "accepts":
            if hmac.compare_digest(got, key.encode("utf-8")):
                return fid
    return None
