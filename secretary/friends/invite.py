"""Invites and per-friend key management for friend-to-friend AI chat.

Address rule: only `http://127.0.0.1:<port>` or `https://<name>.ts.net` are accepted.
Invite holds address + random 32-byte one-time secret + 15-min expiry; only a SHA-256 hash
is stored in SQLite. Per-friend bearer keys are stored sealed on this PC via `secret_store`
(never in SQLite, never logged, never exported).
Reuses `bot.pairing.MAX_FAILED` (3) and `bot.pairing.LOCKOUT` (30 min) for invite attempts.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

from secretary import secret_store
from secretary.bot.pairing import LOCKOUT, MAX_FAILED
from secretary.friends import store as fstore
from secretary.store.repo import utc_iso

INVITE_TTL_MINUTES = 15
_LOCK_SETTING = "friends_invite_limits"
_LOOPBACK_RE = re.compile(r"^http://127\.0\.0\.1:(\d{2,5})$")
_TS_NET_RE = re.compile(
    r"^https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.ts\.net(?::(\d{2,5}))?$",
    re.I,
)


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
        raise ValueError("This friend address is not allowed. It should end in .ts.net.")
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
        raise ValueError("That is not an invite line. Ask your friend to copy it again.")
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
        raise ValueError("That invite is not complete. Ask your friend to copy it again.")
    if not is_valid_friend_address(addr):
        raise ValueError("Invite address is not allowed.")
    return addr, secret, exp


def works_only_here(address: str) -> bool:
    """A 127.0.0.1 address: nobody on another computer can reach it."""
    return bool(_LOOPBACK_RE.match((address or "").strip().rstrip("/")))


def accept_invite(
    conn: sqlite3.Connection, *, db_key: str, line: str, my_address: str, my_name: str, name: str, now: datetime,
    post: Any | None = None,
) -> int:
    """The owner pasted a friend's invite and pressed Connect: that is his own confirmation.

    The friend's app checks the one-time secret and hands back the two keys. The friend then confirms too, and only
    after that the connection is active on both sides. Raises ValueError with words for the owner.
    """
    addr, secret, exp = parse_invite(line)
    try:
        if now > datetime.fromisoformat(exp.replace("Z", "+00:00")):
            raise ValueError("This invite has run out. Ask your friend for a new one.")
    except TypeError:
        raise ValueError("That invite is not complete. Ask your friend to copy it again.") from None
    mine = my_address.strip().rstrip("/")
    if addr == mine:
        raise ValueError("This is your own invite. Send it to your friend, who pastes it in their app.")
    if not works_only_here(addr) and works_only_here(mine):
        raise ValueError("Your friend is on another computer, and your app has no address they can reach yet. "
                         "Turn on Tailscale first.")
    from secretary.safety import egress

    egress.expect_host(host_of(addr), minutes=2, category=egress.FRIEND)
    try:
        r = (post or httpx.post)(f"{addr}/invite/accept", json={"secret": secret, "address": mine, "name": my_name},
                                 timeout=10.0, follow_redirects=False)
    except httpx.HTTPError:
        raise ValueError("Your friend's app did not answer. It has to be open while you connect.") from None
    if r.status_code != 200:
        raise ValueError("Your friend's app did not take this invite. It may be used or too old. Ask for a new one.")
    try:
        data = r.json()
        accepts, sends = data["accepts_key"], data["sends_key"]
        if not (isinstance(accepts, str) and isinstance(sends, str) and len(accepts) >= 32 and len(sends) >= 32):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError("Your friend's app gave an answer I do not understand. Nothing was connected.") from None
    peer = " ".join(str(data.get("name") or "").split())[:80]
    fid = fstore.create_friend(conn, name=name.strip()[:80] or peer or "Friend", address=addr, now=now,
                               status="waiting", local_confirmed=True)
    store_keys(db_key, fid, accepts_key=accepts, sends_key=sends, now=now)
    return fid


def _load_limits(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (_LOCK_SETTING,)).fetchone()
    if row is None:
        return {"failed": 0, "locked_until": None}
    try:
        data = json.loads(row["value"])
        if isinstance(data, dict):
            return {"failed": int(data.get("failed", 0)), "locked_until": data.get("locked_until")}
    except (ValueError, TypeError):
        pass
    return {"failed": 0, "locked_until": None}


def _save_limits(conn: sqlite3.Connection, limits: dict) -> None:
    conn.execute(
        "INSERT INTO setting(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_LOCK_SETTING, json.dumps(limits)),
    )
    conn.commit()


def is_invite_locked(conn: sqlite3.Connection, *, now: datetime) -> bool:
    limits = _load_limits(conn)
    until_str = limits.get("locked_until")
    if not until_str:
        return False
    try:
        until = datetime.fromisoformat(str(until_str))
    except ValueError:
        return False
    return now < until


def verify_and_use_invite(
    conn: sqlite3.Connection,
    *,
    secret: str,
    now: datetime,
) -> dict | None:
    """Find a waiting friend matching `secret` (unexpired, unused) and mark the invite used.

    After `bot.pairing.MAX_FAILED` wrong attempts, locks invite acceptance for `bot.pairing.LOCKOUT`.
    """
    if is_invite_locked(conn, now=now):
        return None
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
                break
            conn.execute(
                "UPDATE friend SET invite_used_at = ?, updated_at = ? WHERE id = ?",
                (utc_iso(now), utc_iso(now), int(r["id"])),
            )
            _save_limits(conn, {"failed": 0, "locked_until": None})
            return dict(r)
    # Record failed attempt and lock if MAX_FAILED reached
    limits = _load_limits(conn)
    failed = int(limits.get("failed", 0)) + 1
    locked_until = utc_iso(now + LOCKOUT) if failed >= MAX_FAILED else None
    _save_limits(conn, {"failed": 0 if locked_until else failed, "locked_until": locked_until})
    return None


def generate_key() -> str:
    return secrets.token_urlsafe(32)


def store_keys(
    db_key: str,
    friend_id: int,
    *,
    accepts_key: str,
    sends_key: str,
    now: datetime | None = None,
) -> None:
    secret_store.save_friend_keys(
        db_key,
        friend_id,
        accepts_key=accepts_key,
        sends_key=sends_key,
        now=now or datetime.now(timezone.utc),
    )


def get_key(db_key: str, friend_id: int, side: str) -> str | None:
    return secret_store.load_friend_key(db_key, friend_id, side)


def delete_keys(db_key: str, friend_id: int) -> None:
    secret_store.delete_friend_keys(db_key, friend_id)


def find_friend_by_accepts_key(db_key: str, bearer_token: str) -> int | None:
    got = (bearer_token or "").encode("utf-8")
    for fid, key in secret_store.list_friend_accepts_keys(db_key):
        if hmac.compare_digest(got, key.encode("utf-8")):
            return fid
    return None
