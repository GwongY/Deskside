"""Local-first Desktop OAuth (PKCE + loopback callback) for built-in Connectors (MS365, Google Calendar, Notion).

- Stores per-provider client config and DPAPI-sealed tokens in `data/connector_oauth.json`
  via `secretary.store.finance_db.seal` / `unseal`.
- Supports pre-configured app Client IDs via environment variables (`DESKSIDE_GOOGLE_CLIENT_ID`,
  `DESKSIDE_MS365_CLIENT_ID`, `DESKSIDE_NOTION_CLIENT_ID`, etc.) so end users get 1-click pop-up sign-in.
- Never logs or returns secrets/tokens to API callers.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable

from secretary.collectors import gmail_oauth
from secretary.safety import egress
from secretary.store.finance_db import _DPAPI_PREFIX, seal, unseal

FILE_NAME = "connector_oauth.json"


class ConnectorOAuthError(ValueError):
    """Safe owner-facing error without secrets or raw tokens."""


PROVIDERS: dict[str, dict[str, Any]] = {
    "gcal": {
        "name": "Google Calendar",
        "template": "gcal-mcp",
        "connector_name": "Google Calendar (MCP)",
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "userinfo_url": "https://www.googleapis.com/oauth2/v2/userinfo",
        "scope": "https://www.googleapis.com/auth/calendar.readonly openid email",
        "pkce": True,
        "needs_secret": False,
        "env_client_id": "DESKSIDE_GOOGLE_CLIENT_ID",
        "env_client_secret": "DESKSIDE_GOOGLE_CLIENT_SECRET",
        "hosts": ("accounts.google.com", "oauth2.googleapis.com", "www.googleapis.com"),
    },
    "ms365": {
        "name": "Microsoft 365",
        "template": "ms365-mcp",
        "connector_name": "Microsoft 365 (MCP)",
        "auth_url": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "userinfo_url": "https://graph.microsoft.com/v1.0/me",
        "scope": "offline_access User.Read Mail.Read Calendars.Read Files.Read",
        "pkce": True,
        "needs_secret": False,
        "env_client_id": "DESKSIDE_MS365_CLIENT_ID",
        "env_client_secret": "DESKSIDE_MS365_CLIENT_SECRET",
        "hosts": ("login.microsoftonline.com", "graph.microsoft.com"),
    },
    "notion": {
        "name": "Notion",
        "template": "notion-mcp",
        "connector_name": "Notion (MCP)",
        "auth_url": "https://api.notion.com/v1/oauth/authorize",
        "token_url": "https://api.notion.com/v1/oauth/token",
        "userinfo_url": "",
        "scope": "",
        "pkce": False,
        "needs_secret": True,
        "env_client_id": "DESKSIDE_NOTION_CLIENT_ID",
        "env_client_secret": "DESKSIDE_NOTION_CLIENT_SECRET",
        "hosts": ("api.notion.com", "www.notion.so"),
    },
}

TEMPLATE_TO_PROVIDER: dict[str, str] = {
    "gmail-mcp": "gmail",
    "gcal-mcp": "gcal",
    "ms365-mcp": "ms365",
    "notion-mcp": "notion",
}


def _require_provider(provider: str) -> dict[str, Any]:
    key = (provider or "").strip().lower()
    if key not in PROVIDERS:
        raise ConnectorOAuthError(f"Unsupported OAuth provider: {provider}")
    return PROVIDERS[key]


def _path(settings: Any) -> Path:
    return Path(settings.db_path).parent / FILE_NAME


def _read(settings: Any) -> dict[str, Any]:
    try:
        data = json.loads(_path(settings).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(settings: Any, data: dict[str, Any]) -> None:
    p = _path(settings)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)


def _seal(settings: Any, value: str) -> str:
    return seal(value, data_dir=_path(settings).parent) if value else ""


def _unseal(settings: Any, value: str) -> str:
    return unseal(value, data_dir=_path(settings).parent) if value else ""


def _protection(stored: str) -> str:
    if not stored:
        return "none"
    return "windows" if stored.startswith(_DPAPI_PREFIX) else "file"


def _provider_block(data: dict[str, Any], provider: str) -> dict[str, Any]:
    raw = data.get(provider)
    return raw if isinstance(raw, dict) else {}


def _client_creds(settings: Any, provider: str) -> tuple[str, str]:
    """Return (client_id, client_secret) from saved config, gmail_oauth (for gcal), or env."""
    spec = _require_provider(provider)
    data = _read(settings)
    blk = _provider_block(data, provider)
    cid = str(blk.get("client_id") or "").strip()
    csec = _unseal(settings, str(blk.get("client_secret") or "")) if blk.get("client_secret") else ""
    if not cid and provider == "gcal":
        # Reuse Google OAuth client config from Gmail if already saved
        g_st = gmail_oauth.status(settings)
        cid = str(g_st.get("client_id") or "").strip()
        if cid:
            g_data = gmail_oauth._read(settings)
            if g_data.get("client_secret"):
                csec = gmail_oauth._unseal_secret(settings, str(g_data["client_secret"]))
    if not cid:
        cid = gmail_oauth._env_or_dotenv(spec["env_client_id"])
    if not csec:
        csec = gmail_oauth._env_or_dotenv(spec["env_client_secret"])
    return cid, csec


def _accounts(blk: dict[str, Any]) -> list[dict[str, Any]]:
    raw = blk.get("accounts")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        if not (entry.get("refresh_token") or entry.get("access_token")):
            continue
        out.append({
            "address": str(entry.get("address") or "").strip()[:200],
            "refresh_token": str(entry.get("refresh_token") or ""),
            "access_token": str(entry.get("access_token") or ""),
            "expires_at": float(entry.get("expires_at") or 0.0),
            "connected_at": str(entry.get("connected_at") or ""),
            "workspace_name": str(entry.get("workspace_name") or "")[:120],
        })
    return out


def status(settings: Any, provider: str) -> dict[str, Any]:
    if (provider or "").strip().lower() == "gmail":
        st = gmail_oauth.status(settings)
        return {**st, "provider": "gmail", "needs_secret": False}
    spec = _require_provider(provider)
    data = _read(settings)
    blk = _provider_block(data, provider)
    cid, csec = _client_creds(settings, provider)
    accts = _accounts(blk)
    configured = bool(cid and (not spec["needs_secret"] or csec))
    first = accts[0] if accts else {}
    return {
        "provider": provider,
        "connected": bool(accts),
        "address": str(first.get("address") or ""),
        "accounts": [
            {
                "address": a["address"],
                "workspace_name": a.get("workspace_name") or "",
                "connected_at": a["connected_at"],
                "protection": _protection(a.get("refresh_token") or a.get("access_token") or ""),
            }
            for a in accts
        ],
        "client_configured": configured,
        "client_id": cid,
        "needs_secret": bool(spec["needs_secret"]),
        "protection": _protection(str(first.get("refresh_token") or first.get("access_token") or "")),
    }


def all_statuses(settings: Any) -> dict[str, dict[str, Any]]:
    return {
        "gmail": status(settings, "gmail"),
        "gcal": status(settings, "gcal"),
        "ms365": status(settings, "ms365"),
        "notion": status(settings, "notion"),
    }


def save_client_config(settings: Any, provider: str, client_id: str, client_secret: str = "") -> dict[str, Any]:
    if (provider or "").strip().lower() == "gmail":
        return {**gmail_oauth.save_client_config(settings, client_id, client_secret), "provider": "gmail"}
    spec = _require_provider(provider)
    cid = (client_id or "").strip()
    csec = (client_secret or "").strip()
    if not cid or len(cid) > 200 or any(ch.isspace() for ch in cid):
        raise ConnectorOAuthError(f"Give a valid {spec['name']} OAuth Client ID.")
    if spec["needs_secret"] and not csec:
        existing_cid, existing_sec = _client_creds(settings, provider)
        if not existing_sec:
            raise ConnectorOAuthError(f"{spec['name']} OAuth requires a Client Secret.")
        csec = existing_sec
    data = _read(settings)
    blk = _provider_block(data, provider)
    blk["client_id"] = cid
    if csec:
        blk["client_secret"] = _seal(settings, csec)
    elif "client_secret" not in blk:
        blk["client_secret"] = ""
    data[provider] = blk
    _write(settings, data)
    return status(settings, provider)


def disconnect(settings: Any, provider: str, *, address: str = "") -> dict[str, Any]:
    if (provider or "").strip().lower() == "gmail":
        return {**gmail_oauth.disconnect(settings, address=address, keep_client=True), "provider": "gmail"}
    _require_provider(provider)
    data = _read(settings)
    blk = _provider_block(data, provider)
    target = (address or "").strip().casefold()
    if target:
        blk["accounts"] = [a for a in _accounts(blk) if a["address"].casefold() != target]
    else:
        blk["accounts"] = []
    data[provider] = blk
    _write(settings, data)
    return status(settings, provider)


def _http_json(
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    req = urllib.request.Request(url, data=data, headers=headers or {})
    open_fn = opener or urllib.request.urlopen
    with open_fn(req, timeout=20) as resp:
        raw = resp.read()
    parsed = json.loads(raw.decode("utf-8"))
    return parsed if isinstance(parsed, dict) else {}


def _expect_provider_hosts(provider: str) -> None:
    spec = _require_provider(provider)
    for host in spec["hosts"]:
        egress.expect_host(host, minutes=5, category=egress.SCOUT)


def _save_account_tokens(
    settings: Any,
    provider: str,
    *,
    address: str,
    refresh_token: str,
    access_token: str,
    expires_in: int = 3600,
    workspace_name: str = "",
) -> None:
    data = _read(settings)
    blk = _provider_block(data, provider)
    accts = _accounts(blk)
    clean_addr = (address or "").strip()[:200] or f"{provider} account"
    now_iso = datetime.now(timezone.utc).isoformat()
    exp_ts = time.time() + max(60, int(expires_in or 3600)) - 30
    entry = {
        "address": clean_addr,
        "refresh_token": _seal(settings, refresh_token) if refresh_token else "",
        "access_token": _seal(settings, access_token) if access_token else "",
        "expires_at": exp_ts if access_token else 0.0,
        "connected_at": now_iso,
        "workspace_name": workspace_name[:120],
    }
    replaced = False
    for i, a in enumerate(accts):
        if a["address"].casefold() == clean_addr.casefold():
            if not entry["refresh_token"] and a.get("refresh_token"):
                entry["refresh_token"] = a["refresh_token"]
            accts[i] = entry
            replaced = True
            break
    if not replaced:
        accts.append(entry)
    blk["accounts"] = accts
    data[provider] = blk
    _write(settings, data)


def _exchange_code(
    settings: Any,
    provider: str,
    *,
    code: str,
    verifier: str,
    redirect_uri: str,
    opener: Callable[..., Any] | None = None,
) -> tuple[dict[str, Any], str, str]:
    """Exchange OAuth authorization code and return (token_payload, account_label, workspace_name)."""
    spec = _require_provider(provider)
    cid, csec = _client_creds(settings, provider)
    if not cid:
        raise ConnectorOAuthError(f"Save a {spec['name']} OAuth Client ID first.")
    _expect_provider_hosts(provider)

    if provider == "notion":
        basic = base64.b64encode(f"{cid}:{csec}".encode("utf-8")).decode("ascii")
        body = json.dumps({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        }).encode("utf-8")
        tok = _http_json(
            spec["token_url"],
            data=body,
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            opener=opener,
        )
        access = str(tok.get("access_token") or "").strip()
        if not access:
            raise ConnectorOAuthError("Notion did not return an access token.")
        ws = str(tok.get("workspace_name") or "Notion workspace").strip()
        owner_user = ((tok.get("owner") or {}).get("user") or {})
        person_email = ((owner_user.get("person") or {}).get("email") or "")
        label = str(person_email or owner_user.get("name") or ws).strip()
        return tok, label, ws

    form: dict[str, str] = {
        "grant_type": "authorization_code",
        "client_id": cid,
        "code": code,
        "redirect_uri": redirect_uri,
    }
    if spec["pkce"] and verifier:
        form["code_verifier"] = verifier
    if csec:
        form["client_secret"] = csec
    tok = _http_json(
        spec["token_url"],
        data=urllib.parse.urlencode(form).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        opener=opener,
    )
    access = str(tok.get("access_token") or "").strip()
    if not access:
        raise ConnectorOAuthError(f"{spec['name']} did not return an access token.")
    label = ""
    if spec["userinfo_url"]:
        prof = _http_json(
            spec["userinfo_url"],
            headers={"Authorization": f"Bearer {access}"},
            opener=opener,
        )
        label = str(
            prof.get("email")
            or prof.get("mail")
            or prof.get("userPrincipalName")
            or prof.get("displayName")
            or ""
        ).strip()
    return tok, label or f"{spec['name']} account", ""


def start_oauth_flow(
    settings: Any,
    provider: str,
    *,
    open_browser: bool = True,
    timeout_s: float = 180.0,
    on_connected: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """Start a local loopback OAuth flow for gcal, ms365, or notion."""
    if (provider or "").strip().lower() == "gmail":
        return gmail_oauth.start_oauth_flow(settings, open_browser=open_browser, timeout_s=timeout_s)
    spec = _require_provider(provider)
    cid, csec = _client_creds(settings, provider)
    if not cid or (spec["needs_secret"] and not csec):
        raise ConnectorOAuthError(f"{spec['name']} OAuth Client ID is not configured yet.")

    _expect_provider_hosts(provider)
    verifier, challenge = gmail_oauth.make_pkce()
    state = secrets.token_urlsafe(24)
    # Notion requires an exact registered redirect_uri (no dynamic port matching)
    # and rejects bare IP addresses, so use localhost for Notion while binding to 127.0.0.1.
    port_pref = 8789 if provider == "notion" else 0
    try:
        server = HTTPServer(("127.0.0.1", port_pref), BaseHTTPRequestHandler)
    except OSError:
        server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = server.server_address[1]
    cb_host = "localhost" if provider == "notion" else "127.0.0.1"
    redirect_uri = f"http://{cb_host}:{port}/callback"
    done = threading.Event()

    class _CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            got_state = (qs.get("state") or [""])[0]
            code = (qs.get("code") or [""])[0]
            err = (qs.get("error") or [""])[0]
            if err or not code or not secrets.compare_digest(got_state, state):
                self.send_response(400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Sign-in was not completed. You can close this tab and try again in Deskside.")
                done.set()
                return
            try:
                tok, label, ws = _exchange_code(
                    settings,
                    provider,
                    code=code,
                    verifier=verifier,
                    redirect_uri=redirect_uri,
                )
                _save_account_tokens(
                    settings,
                    provider,
                    address=label,
                    refresh_token=str(tok.get("refresh_token") or "").strip(),
                    access_token=str(tok.get("access_token") or "").strip(),
                    expires_in=int(tok.get("expires_in") or 3600),
                    workspace_name=ws,
                )
                if on_connected is not None:
                    on_connected(provider, label)
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Connected! You can close this tab and return to Deskside.")
            except Exception:  # noqa: BLE001
                self.send_response(500)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Could not finish sign-in. You can close this tab and retry in Deskside.")
            finally:
                done.set()

    server.RequestHandlerClass = _CallbackHandler

    def _serve() -> None:
        server.timeout = 1.0
        deadline = threading.Event()
        timer = threading.Timer(timeout_s, deadline.set)
        timer.daemon = True
        timer.start()
        try:
            while not done.is_set() and not deadline.is_set():
                server.handle_request()
        finally:
            timer.cancel()
            try:
                server.server_close()
            except OSError:
                pass

    threading.Thread(target=_serve, daemon=True, name=f"{provider}-oauth-cb").start()

    params: dict[str, str] = {
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "state": state,
    }
    if provider == "notion":
        params["owner"] = "user"
    else:
        params["scope"] = spec["scope"]
        params["code_challenge"] = challenge
        params["code_challenge_method"] = "S256"
        if provider == "gcal":
            params["access_type"] = "offline"
            params["prompt"] = "consent"
        elif provider == "ms365":
            params["prompt"] = "select_account"

    auth_url = f"{spec['auth_url']}?{urllib.parse.urlencode(params)}"
    if open_browser:
        webbrowser.open(auth_url)
    return {"ok": True, "provider": provider, "auth_url": auth_url, "redirect_uri": redirect_uri}


def get_access_token(
    settings: Any,
    provider: str,
    *,
    address: str = "",
    opener: Callable[..., Any] | None = None,
) -> tuple[str, str]:
    """Return (access_token, account_address) for a connected provider, refreshing if expired."""
    spec = _require_provider(provider)
    data = _read(settings)
    blk = _provider_block(data, provider)
    accts = _accounts(blk)
    if not accts:
        raise ConnectorOAuthError(f"{spec['name']} is not connected.")
    chosen = accts[0]
    if address:
        for a in accts:
            if a["address"].casefold() == address.strip().casefold():
                chosen = a
                break
    access = _unseal(settings, chosen.get("access_token") or "")
    if access and (provider == "notion" or float(chosen.get("expires_at") or 0.0) > time.time()):
        return access, chosen["address"]

    rt = _unseal(settings, chosen.get("refresh_token") or "")
    if not rt:
        if access:
            return access, chosen["address"]
        raise ConnectorOAuthError(f"{spec['name']} session expired. Please reconnect.")

    cid, csec = _client_creds(settings, provider)
    if not cid:
        raise ConnectorOAuthError(f"{spec['name']} OAuth Client ID is missing.")
    _expect_provider_hosts(provider)
    form: dict[str, str] = {
        "grant_type": "refresh_token",
        "client_id": cid,
        "refresh_token": rt,
    }
    if csec:
        form["client_secret"] = csec
    if spec["scope"]:
        form["scope"] = spec["scope"]
    tok = _http_json(
        spec["token_url"],
        data=urllib.parse.urlencode(form).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        opener=opener,
    )
    new_access = str(tok.get("access_token") or "").strip()
    if not new_access:
        raise ConnectorOAuthError(f"Could not refresh {spec['name']} access token.")
    _save_account_tokens(
        settings,
        provider,
        address=chosen["address"],
        refresh_token=str(tok.get("refresh_token") or "").strip() or rt,
        access_token=new_access,
        expires_in=int(tok.get("expires_in") or 3600),
        workspace_name=str(chosen.get("workspace_name") or ""),
    )
    return new_access, chosen["address"]
