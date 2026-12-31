"""Network ledger: every socket this process opens, counted and classified (docs/PRIVACY_PROOF_SPEC.md A1).

Python audit hooks fire for every socket whichever library opened it (httpx, aiohttp/discord.py, imaplib,
websockets). Two events matter:

- `socket.getaddrinfo`: the host NAME is known.
- `socket.connect`: a connection is actually attempted.

Rules this module keeps:
- Nothing is installed on import. `install()` is called from the CLI entry points that do real work, so
  tests are unaffected unless a test installs it on purpose. Audit hooks cannot be removed, so the hook's
  behaviour is controlled by module state and `reset_for_tests()` switches it off again.
- The hook is tiny. It never touches SQLite, `logging` or a socket (that would re-enter it). It only
  appends to an in-memory counter guarded by a lock. The one thing it may raise is `PermissionError`, in
  enforce mode, on a connect to an unexpected destination (the connect never leaves this PC).
- No text from mail, pages or files ever reaches this module: only host names, ports and counts.
"""
from __future__ import annotations

import atexit
import ipaddress
import socket
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

LOOPBACK = "loopback"
DISCORD = "discord"
GMAIL_IMAP = "gmail_imap"
SCOUT = "scout"
AI_DOWNLOAD = "ai_download"
APP_UPDATE = "app_update"
FRIEND = "friend"
MUSE_WAKE = "muse_wake"  # one fixed email to the address the owner approved (friends/ai_room_muse_wake.py)
CALENDAR = "calendar"  # the owner's own calendar link, read only (pipeline/calendar_sync.py)
UNEXPECTED = "unexpected"
CATEGORIES = (LOOPBACK, DISCORD, GMAIL_IMAP, SCOUT, AI_DOWNLOAD, APP_UPDATE, FRIEND, MUSE_WAKE, CALENDAR, UNEXPECTED)

PROCESSES = ("collect", "bot", "dashboard", "eval", "privacy-report")
RETENTION_DAYS = 90
FLUSH_EVERY_S = 300
_MAX_IP_NAMES = 1024

_DISCORD_EXACT = {"discord.com", "discord.gg", "discordapp.com", "gateway.discord.gg", "cdn.discordapp.com"}
_DISCORD_SUFFIX = (".discord.com", ".discord.gg", ".discordapp.com", ".discordapp.net", ".discord.media")


@dataclass
class _State:
    active: bool = False  # install() was called: record (and maybe enforce)
    enforce: bool = False
    discord_ok: bool = False
    gmail_ok: bool = False
    offline: bool = False  # OFFLINE_MODE: every non-loopback destination is unexpected and blocked
    process: str = "app"
    db_path: Path | None = None
    hook_added: bool = False
    getaddrinfo_wrapped: bool = False
    atexit_added: bool = False
    last_flush: float = 0.0
    original_getaddrinfo: Any = None
    expected: dict[str, float] = field(default_factory=dict)  # host or ip -> time.monotonic() expiry
    expected_as: dict[str, str] = field(default_factory=dict)  # host or ip -> its category


_STATE = _State()
_LOCK = threading.Lock()
_COUNTS: dict[tuple[str, str, str, str, int, int], int] = {}  # (hour, process, category, host, port, blocked)
_IP_NAMES: "OrderedDict[str, str]" = OrderedDict()
_TLS = threading.local()


# ---------------------------------------------------------------------------------------------------
# classification
# ---------------------------------------------------------------------------------------------------

def is_loopback_host(host: str) -> bool:
    h = (host or "").strip().strip("[]").lower().rstrip(".")
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(h.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _is_discord_host(host: str) -> bool:
    h = host.lower().rstrip(".")
    return h in _DISCORD_EXACT or h.endswith(_DISCORD_SUFFIX)


def _expected_now(host: str) -> bool:
    exp = _STATE.expected.get(host.lower())
    return exp is not None and exp >= time.monotonic()


def _gmail_ready(settings: Any) -> bool:
    if getattr(settings, "gmail_configured", False):
        return True
    try:
        from secretary.collectors import gmail_oauth

        return bool(gmail_oauth.is_connected(settings) or gmail_oauth.has_client_config(settings))
    except Exception:  # noqa: BLE001
        return False


def classify(host: str, port: int | None = None) -> str:
    """The category of one destination under the current configuration."""
    h = (host or "").strip().strip("[]").lower().rstrip(".")
    if is_loopback_host(h):
        return LOOPBACK
    if _STATE.offline:
        return UNEXPECTED
    if _is_discord_host(h):
        return DISCORD if _STATE.discord_ok else UNEXPECTED
    if h in ("imap.gmail.com", "oauth2.googleapis.com", "gmail.googleapis.com"):
        return GMAIL_IMAP if _STATE.gmail_ok else UNEXPECTED
    if _expected_now(h):
        return _STATE.expected_as.get(h, SCOUT)
    return UNEXPECTED


def expect_host(host: str, *, minutes: float = 2, ips: tuple[str, ...] = (), category: str = SCOUT) -> None:
    """The owner approved a fetch of this host (a signed approval, or their press on "Set up the AI"): connections
    to it count as `category` for the next few minutes. `ips` are the addresses the fetch is pinned to."""
    until = time.monotonic() + minutes * 60
    with _LOCK:
        for name in (host, *ips):
            if name:
                key = str(name).lower().strip("[]")
                _STATE.expected[key], _STATE.expected_as[key] = until, category
        if len(_STATE.expected) > 64:  # drop the expired ones
            now = time.monotonic()
            for k in [k for k, v in _STATE.expected.items() if v < now]:
                _STATE.expected.pop(k, None)
                _STATE.expected_as.pop(k, None)


# ---------------------------------------------------------------------------------------------------
# offline scope (the self-test): deny every non-loopback destination for THIS thread only
# ---------------------------------------------------------------------------------------------------

@dataclass
class ScopeLedger:
    attempts: int = 0  # non-loopback connection attempts (DNS or connect)
    blocked: int = 0
    loopback: int = 0
    hosts: list[str] = field(default_factory=list)

    def snapshot(self) -> tuple[int, int, int]:
        return (self.attempts, self.blocked, self.loopback)


def _scopes() -> list[ScopeLedger]:
    s = getattr(_TLS, "scopes", None)
    if s is None:
        s = _TLS.scopes = []
    return s


class offline_scope:  # noqa: N801 - used as a context manager, like a function
    """`with egress.offline_scope() as ledger:` blocks every non-loopback connect and DNS lookup made by
    this thread inside the block, and counts what was attempted. Works without `install()`."""

    def __enter__(self) -> ScopeLedger:
        _ensure_hook()
        self.ledger = ScopeLedger()
        _scopes().append(self.ledger)
        return self.ledger

    def __exit__(self, *exc: object) -> None:
        scopes = _scopes()
        if self.ledger in scopes:
            scopes.remove(self.ledger)


# ---------------------------------------------------------------------------------------------------
# the hook
# ---------------------------------------------------------------------------------------------------

def _hour_bucket() -> str:
    return time.strftime("%Y-%m-%dT%H", time.gmtime())


def _record(category: str, host: str, port: int, blocked: bool) -> None:
    key = (_hour_bucket(), _STATE.process, category, host[:253], int(port or 0), 1 if blocked else 0)
    with _LOCK:
        _COUNTS[key] = _COUNTS.get(key, 0) + 1


def _remember_ip(ip: str, host: str) -> None:
    with _LOCK:
        _IP_NAMES[ip] = host
        _IP_NAMES.move_to_end(ip)
        while len(_IP_NAMES) > _MAX_IP_NAMES:
            _IP_NAMES.popitem(last=False)


def _name_for(ip: str, port: int) -> str:
    """The host name behind an address: a result we saw, else this thread's last lookup on that port."""
    known = _IP_NAMES.get(ip)
    if known:
        return known
    last = getattr(_TLS, "last", None)
    if last and last[1] == port and last[0]:
        return last[0]
    return ip


def _on_getaddrinfo(args: tuple) -> None:
    host = args[0]
    port = args[1] if len(args) > 1 else 0
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode("ascii", "replace")
    if not isinstance(host, str) or not host:
        return
    try:
        port_i = int(port) if port not in (None, "") else 0
    except (TypeError, ValueError):
        port_i = 0
    _TLS.last = (host.lower(), port_i)
    loop = is_loopback_host(host)
    for ledger in _scopes():
        if loop:
            ledger.loopback += 1
        else:
            ledger.attempts += 1
            ledger.blocked += 1
            ledger.hosts.append(host[:80])
    if _scopes() and not loop:  # the self-test's own ledger counts it; the real ledger does not
        raise PermissionError(f"egress blocked: {host}")
    if _STATE.active:
        _record(classify(host, port_i), host, port_i, False)  # DNS is recorded, never blocked in normal mode


def _on_connect(args: tuple) -> None:
    address = args[1] if len(args) > 1 else None
    if not isinstance(address, tuple) or len(address) < 2:
        return  # AF_UNIX and friends: not a network destination
    ip = str(address[0])
    try:
        port = int(address[1])
    except (TypeError, ValueError):
        return
    host = _name_for(ip, port).lower()
    category = classify(host, port)
    if category == UNEXPECTED and not is_loopback_host(ip) and _expected_now(ip):
        category = _STATE.expected_as.get(ip.lower(), SCOUT)
    loop = category == LOOPBACK or is_loopback_host(ip)
    scoped = _scopes()
    for ledger in scoped:
        if loop:
            ledger.loopback += 1
        else:
            ledger.attempts += 1
            ledger.blocked += 1
            ledger.hosts.append(host[:80])
    if scoped and not loop:
        raise PermissionError(f"egress blocked: {host}")
    if not _STATE.active:
        return
    if host != ip and not loop:
        _remember_ip(ip, host)
    block = (_STATE.enforce or _STATE.offline) and category == UNEXPECTED
    _record(category, host, port, block)
    if block:
        raise PermissionError(f"egress blocked: {host}")


def _audit_hook(event: str, args: tuple) -> None:
    if event != "socket.connect" and event != "socket.getaddrinfo":
        return
    if not _STATE.active and not getattr(_TLS, "scopes", None):
        return
    try:
        if event == "socket.getaddrinfo":
            _on_getaddrinfo(args)
        else:
            _on_connect(args)
    except PermissionError:
        raise
    except Exception:  # noqa: BLE001 - the ledger must never break a connection that is allowed
        return


def _ensure_hook() -> None:
    if not _STATE.hook_added:
        sys.addaudithook(_audit_hook)
        _STATE.hook_added = True
    if not _STATE.getaddrinfo_wrapped:
        original = socket.getaddrinfo

        def getaddrinfo(host, port, *a, **kw):  # records name -> address so a later connect has a host name
            results = original(host, port, *a, **kw)
            try:
                if isinstance(host, str) and host and not is_loopback_host(host):
                    for r in results:
                        _remember_ip(str(r[4][0]), host.lower())
            except Exception:  # noqa: BLE001
                pass
            return results

        _STATE.original_getaddrinfo = original
        socket.getaddrinfo = getaddrinfo  # type: ignore[assignment]
        _STATE.getaddrinfo_wrapped = True


def refresh_enforce(settings: Any) -> None:
    """A changed EGRESS_ENFORCE or OFFLINE_MODE (owner's approved chat change, or its undo) takes effect in this
    process."""
    if _STATE.active:
        _STATE.enforce = bool(getattr(settings, "egress_enforce", True))
        _STATE.offline = bool(getattr(settings, "offline_mode", False))


def refresh_accounts(settings: Any) -> None:
    """A Discord token or Gmail account saved or removed in Settings: this process may now reach Discord or
    Gmail's IMAP/OAuth servers (or no longer). Nothing else changes."""
    if _STATE.active:
        _STATE.discord_ok = bool(getattr(settings, "discord_bot_token", ""))
        _STATE.gmail_ok = _gmail_ready(settings)


def is_offline() -> bool:
    """True while this process runs with OFFLINE_MODE on (only loopback connections are allowed)."""
    return _STATE.active and _STATE.offline


def install(settings: Any, *, process: str, db_path: Path | str | None = None) -> None:
    """Start recording this process's connections. Idempotent; safe to call again to refresh settings."""
    _ensure_hook()
    _STATE.enforce = bool(getattr(settings, "egress_enforce", True))
    _STATE.offline = bool(getattr(settings, "offline_mode", False))
    _STATE.discord_ok = bool(getattr(settings, "discord_bot_token", ""))
    _STATE.gmail_ok = _gmail_ready(settings)
    _STATE.process = process
    _STATE.db_path = Path(db_path) if db_path is not None else getattr(settings, "db_path", None)
    _STATE.active = True
    _STATE.last_flush = time.monotonic()
    if not _STATE.atexit_added:
        atexit.register(_flush_at_exit)
        _STATE.atexit_added = True


def is_installed() -> bool:
    return _STATE.active


# ---------------------------------------------------------------------------------------------------
# flush
# ---------------------------------------------------------------------------------------------------

def pending_count() -> int:
    with _LOCK:
        return sum(_COUNTS.values())


def flush(conn: Any, now: datetime | None = None) -> int:
    """Write the in-memory counts into `egress_event` and empty the buffer. Returns the attempts written."""
    with _LOCK:
        if not _COUNTS:
            return 0
        batch = dict(_COUNTS)
        _COUNTS.clear()
    try:
        for (hour, process, category, host, port, blocked), n in batch.items():
            conn.execute(
                "INSERT INTO egress_event(hour, process, category, host, port, attempts, blocked) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(hour, process, category, host, port, blocked) "
                "DO UPDATE SET attempts = attempts + excluded.attempts",
                (hour, process, category, host, port, n, blocked))
        conn.commit()
    except Exception:  # noqa: BLE001 - put the counts back so a later flush can try again
        with _LOCK:
            for k, n in batch.items():
                _COUNTS[k] = _COUNTS.get(k, 0) + n
        raise
    _STATE.last_flush = time.monotonic()
    return sum(batch.values())


def flush_if_due(db_path: Path | str | None = None, *, every_s: float = FLUSH_EVERY_S) -> int:
    """Flush on its own connection when the last flush was `every_s` ago (the bot / dashboard timers)."""
    if not _STATE.active or time.monotonic() - _STATE.last_flush < every_s:
        return 0
    return flush_to_path(db_path)


def flush_to_path(db_path: Path | str | None = None) -> int:
    path = Path(db_path) if db_path is not None else _STATE.db_path
    if path is None or not pending_count():
        _STATE.last_flush = time.monotonic()
        return 0
    from secretary.store.db import connect  # late: keeps this module import-light

    conn = connect(path)
    try:
        n = flush(conn)
        prune(conn, datetime.now(timezone.utc))
        return n
    finally:
        conn.close()


def _flush_at_exit() -> None:
    try:
        if _STATE.active:
            flush_to_path()
    except Exception:  # noqa: BLE001 - best effort at exit
        pass


def prune(conn: Any, now: datetime, *, days: int = RETENTION_DAYS) -> int:
    cutoff = (now.astimezone(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H")
    cur = conn.execute("DELETE FROM egress_event WHERE hour < ?", (cutoff,))
    conn.commit()
    return int(cur.rowcount)


def reset_for_tests() -> None:
    """Switch the ledger off and forget everything. The audit hook stays registered but is inert."""
    with _LOCK:
        _COUNTS.clear()
        _IP_NAMES.clear()
        _STATE.expected.clear()
        _STATE.expected_as.clear()
    _STATE.active = False
    _STATE.enforce = False
    _STATE.discord_ok = False
    _STATE.gmail_ok = False
    _STATE.process = "app"
    _STATE.db_path = None
    if getattr(_TLS, "scopes", None):
        _TLS.scopes = []
    _TLS.last = None
    if _STATE.getaddrinfo_wrapped and _STATE.original_getaddrinfo is not None:
        socket.getaddrinfo = _STATE.original_getaddrinfo  # type: ignore[assignment]
        _STATE.getaddrinfo_wrapped = False


def iter_hosts(conn: Any, *, since_hour: str) -> Iterator[Any]:
    yield from conn.execute(
        "SELECT hour, process, category, host, port, attempts, blocked FROM egress_event WHERE hour >= ? "
        "ORDER BY hour", (since_hour,))
