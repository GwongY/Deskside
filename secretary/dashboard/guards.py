"""Who may talk to the dashboard: this PC only, and nothing private while the vault is locked."""
from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any

from secretary.safety.cross_site import ORIGIN_RE as _ORIGIN_RE, TAURI_ORIGIN_HOSTS as _TAURI_ORIGIN_HOSTS
from secretary.store import vault_lock

LOCAL_BIND_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# Sentinels used only by Starlette's TestClient (never a real socket peer / browser Host).
_TEST_PEERS = frozenset({"testclient"})
_TEST_HOSTS = frozenset({"testserver"})
# Tauri v2 (WebView2) pages send Origin http(s)://tauri.localhost; the peer socket is still loopback
# and Host is still 127.0.0.1, so only the Origin check needs to know this name.


def assert_loopback_bind(host: str) -> None:
    h = (host or "").strip().lower()
    if h in LOCAL_BIND_HOSTS:
        return
    try:
        if ipaddress.ip_address(h).is_loopback:
            return
    except ValueError:
        pass
    raise ValueError(f"Dashboard must bind strictly to loopback (127.0.0.1), refused '{host}'")


def _is_loopback_name(host: str, extra: frozenset[str] = frozenset()) -> bool:
    h = (host or "").strip().strip("[]").lower()
    if h in LOCAL_BIND_HOSTS or h in extra:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _host_from_header(value: str) -> str:
    v = value.strip()
    if v.startswith("["):
        return v[1:].split("]", 1)[0]
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def scope_is_loopback(scope: dict[str, Any]) -> bool:
    """True only if peer address, Host header and (if present) Origin header are all loopback."""
    client = scope.get("client")
    if not client or not _is_loopback_name(client[0], _TEST_PEERS):
        return False
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
    if not _is_loopback_name(_host_from_header(headers.get("host", "")), _TEST_HOSTS):
        return False
    origin = headers.get("origin")
    if origin is not None:
        m = _ORIGIN_RE.match(origin.strip())  # scheme://host[:port]; "null" and anything odd is refused
        if not m or not _is_loopback_name(m.group(1) or m.group(2) or "", _TAURI_ORIGIN_HOSTS):
            return False
    return True


class LoopbackGuard:
    """Pure-ASGI guard so HTTP and WebSocket scopes are covered by the same check."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket") and not scope_is_loopback(scope):
            if scope["type"] == "http":
                body = b'{"detail":"loopback only"}'
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
            else:
                await send({"type": "websocket.close", "code": 1008})
            return
        await self.app(scope, receive, send)


class VaultLockGuard:
    """ASGI gate: full-app lock returns 423 on all data/chat/WS routes; split-lock ('vault') only gates Vault endpoints."""

    _OPEN_PATHS = frozenset({"/", "/health", "/api/vault/lock", "/api/vault/unlock"})
    _VAULT_LOCKED_PREFIXES = ("/api/finance", "/api/personal-details", "/api/forms", "/api/secrets", "/api/health")

    def __init__(self, app: Any, data_dir: Path) -> None:
        self.app = app
        self.data_dir = data_dir

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            path = str(scope.get("path") or "")
            open_route = path in self._OPEN_PATHS or path.startswith("/fonts/")
            if vault_lock.is_locked(self.data_dir):
                lock_mode = vault_lock.lock_scope(self.data_dir)
                blocked = (
                    not open_route
                    if lock_mode == "full"
                    else (scope["type"] == "http" and path.startswith(self._VAULT_LOCKED_PREFIXES))
                )
                if blocked:
                    if scope["type"] == "http":
                        body = b'{"detail":"Vault is locked. Enter your PIN to unlock.","locked":true}'
                        await send({"type": "http.response.start", "status": 423,
                                    "headers": [(b"content-type", b"application/json"),
                                                (b"content-length", str(len(body)).encode())]})
                        await send({"type": "http.response.body", "body": body})
                    else:
                        await send({"type": "websocket.close", "code": 4423})
                    return
            elif vault_lock.is_passphrase_mode(self.data_dir) and path.startswith("/api/"):
                vault_lock.touch(self.data_dir)
        await self.app(scope, receive, send)
