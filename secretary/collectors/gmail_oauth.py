"""Local-first Desktop Google OAuth (PKCE + loopback callback) for read-only Gmail access.

- Strictly read-only scope: `https://www.googleapis.com/auth/gmail.readonly`.
- Stores client config and refresh token in `data/gmail_oauth.json`, sealing secrets with Windows DPAPI
  via `secretary.store.finance_db.seal` / `unseal` (same protection as `secret_store.py`).
- Never logs or returns secrets/tokens to API callers.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable

from secretary.collectors import gmail
from secretary.collectors.base import FetchedPage
from secretary.store.finance_db import _DPAPI_PREFIX, seal, unseal

FILE_NAME = "gmail_oauth.json"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"


class GmailOAuthError(ValueError):
    """Safe owner-facing error without secrets or raw tokens."""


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


def _seal_secret(settings: Any, value: str) -> str:
    return seal(value, data_dir=_path(settings).parent) if value else ""


def _unseal_secret(settings: Any, value: str) -> str:
    return unseal(value, data_dir=_path(settings).parent) if value else ""


def _protection(stored: str) -> str:
    if not stored:
        return "none"
    return "windows" if stored.startswith(_DPAPI_PREFIX) else "file"


def make_pkce() -> tuple[str, str]:
    """Return RFC 7636 PKCE (code_verifier, S256 code_challenge)."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _env_or_dotenv(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    try:
        from pathlib import Path as _P

        env_file = _P(".env")
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if s.startswith(key + "="):
                    return s.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _effective_client(settings: Any, data: dict[str, Any]) -> tuple[str, str]:
    cid = str(data.get("client_id") or "").strip() or _env_or_dotenv("DESKSIDE_GOOGLE_CLIENT_ID")
    if data.get("client_secret"):
        csec = _unseal_secret(settings, str(data["client_secret"]))
    else:
        csec = _env_or_dotenv("DESKSIDE_GOOGLE_CLIENT_SECRET")
    return cid, csec


def has_client_config(settings: Any) -> bool:
    data = _read(settings)
    cid, _ = _effective_client(settings, data)
    return bool(cid)


def _accounts(data: dict[str, Any]) -> list[dict[str, str]]:
    """Return normalized accounts list, migrating legacy single-account fields transparently."""
    raw = data.get("accounts")
    out: list[dict[str, str]] = []
    if isinstance(raw, list):
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            rt = str(entry.get("refresh_token") or "")
            if rt:
                out.append({
                    "address": str(entry.get("address") or "").strip()[:200],
                    "refresh_token": rt,
                    "connected_at": str(entry.get("connected_at") or ""),
                })
    legacy_rt = str(data.get("refresh_token") or "")
    if legacy_rt:
        legacy_addr = str(data.get("address") or "").strip()[:200]
        if not any(a["address"].casefold() == legacy_addr.casefold() and a["refresh_token"] == legacy_rt for a in out):
            out.append({
                "address": legacy_addr,
                "refresh_token": legacy_rt,
                "connected_at": str(data.get("connected_at") or ""),
            })
    return out


def is_connected(settings: Any) -> bool:
    data = _read(settings)
    cid, _ = _effective_client(settings, data)
    return bool(cid and _accounts(data))


def status(settings: Any) -> dict[str, Any]:
    data = _read(settings)
    cid, _ = _effective_client(settings, data)
    accts = _accounts(data) if cid else []
    first = accts[0] if accts else {}
    return {
        "connected": bool(cid and accts),
        "address": str(first.get("address") or ""),
        "accounts": [
            {
                "address": a["address"],
                "connected_at": a["connected_at"],
                "protection": _protection(a["refresh_token"]),
            }
            for a in accts
        ],
        "client_configured": bool(cid),
        "client_id": cid,
        "protection": _protection(str(first.get("refresh_token") or "")),
        "connected_at": str(first.get("connected_at") or ""),
    }


def save_client_config(settings: Any, client_id: str, client_secret: str = "") -> dict[str, Any]:
    cid = (client_id or "").strip()
    if not cid or len(cid) > 200 or any(ch.isspace() for ch in cid):
        raise GmailOAuthError("Give a valid Google OAuth Client ID.")
    if not cid.endswith(".apps.googleusercontent.com") and len(cid) < 12:
        raise GmailOAuthError("Client ID should end with .apps.googleusercontent.com.")
    data = _read(settings)
    data["client_id"] = cid
    if (client_secret or "").strip():
        data["client_secret"] = _seal_secret(settings, client_secret.strip())
    elif "client_secret" not in data:
        data["client_secret"] = ""
    _write(settings, data)
    return status(settings)


def disconnect(settings: Any, *, address: str = "", keep_client: bool = True) -> dict[str, Any]:
    data = _read(settings)
    target = (address or "").strip().casefold()
    if target:
        kept = [a for a in _accounts(data) if a["address"].casefold() != target]
        data["accounts"] = kept
        data.pop("refresh_token", None)
        data.pop("address", None)
        data.pop("connected_at", None)
        _write(settings, data)
        return status(settings)
    if keep_client and data.get("client_id"):
        data["accounts"] = []
        data["refresh_token"] = ""
        data["address"] = ""
        data["connected_at"] = ""
        _write(settings, data)
    else:
        try:
            _path(settings).unlink()
        except OSError:
            pass
    return status(settings)


def _http_request(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None,
                  opener: Callable[..., Any] | None = None) -> dict[str, Any]:
    req = urllib.request.Request(url, data=data, headers=headers or {})
    open_fn = opener or urllib.request.urlopen
    with open_fn(req, timeout=20) as resp:
        raw = resp.read()
    parsed = json.loads(raw.decode("utf-8"))
    return parsed if isinstance(parsed, dict) else {}


def _exchange_code(
    settings: Any,
    *,
    code: str,
    verifier: str,
    redirect_uri: str,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    data = _read(settings)
    cid, csec = _effective_client(settings, data)
    if not cid:
        raise GmailOAuthError("Save a Google OAuth Client ID first.")
    form: dict[str, str] = {
        "grant_type": "authorization_code",
        "client_id": cid,
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
    }
    if csec:
        form["client_secret"] = csec
    body = urllib.parse.urlencode(form).encode("utf-8")
    return _http_request(
        TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        opener=opener,
    )


def _save_tokens(settings: Any, refresh_token: str, address: str) -> None:
    data = _read(settings)
    clean_addr = (address or "").strip()[:200]
    now_iso = datetime.now(timezone.utc).isoformat()
    sealed_rt = _seal_secret(settings, refresh_token)
    accts = _accounts(data)
    updated = False
    for a in accts:
        if clean_addr and a["address"].casefold() == clean_addr.casefold():
            a["refresh_token"] = sealed_rt
            a["address"] = clean_addr
            a["connected_at"] = now_iso
            updated = True
            break
    if not updated:
        accts.append({"address": clean_addr, "refresh_token": sealed_rt, "connected_at": now_iso})
    data["accounts"] = accts
    data.pop("refresh_token", None)
    data.pop("address", None)
    data.pop("connected_at", None)
    _write(settings, data)


def start_oauth_flow(settings: Any, *, open_browser: bool = True, timeout_s: float = 180.0) -> dict[str, Any]:
    """Start a local loopback PKCE OAuth flow for `gmail.readonly`."""
    data = _read(settings)
    cid, _ = _effective_client(settings, data)
    if not cid:
        raise GmailOAuthError("Save a Google OAuth Client ID first.")

    verifier, challenge = make_pkce()
    state = secrets.token_urlsafe(24)
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"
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
                msg = b"Sign-in was not completed. You can close this tab and try again in Deskside."
                self.send_response(400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(msg)
                done.set()
                return
            try:
                tok = _exchange_code(settings, code=code, verifier=verifier, redirect_uri=redirect_uri)
                rt = str(tok.get("refresh_token") or "").strip()
                access = str(tok.get("access_token") or "").strip()
                if not rt or not access:
                    raise GmailOAuthError("Google did not return a refresh token.")
                prof = _http_request(
                    f"{GMAIL_API}/profile",
                    headers={"Authorization": f"Bearer {access}"},
                )
                addr = str(prof.get("emailAddress") or "")
                _save_tokens(settings, rt, addr)
                ok_msg = b"Connected! You can close this tab and return to Deskside."
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(ok_msg)
            except Exception:  # noqa: BLE001 - never echo tokens/details in callback page
                self.send_response(500)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Could not finish sign-in. You can close this tab and retry in Deskside.")
            finally:
                done.set()

    server.RequestHandlerClass = _CallbackHandler
    server.timeout = 1.0

    def _wait() -> None:
        deadline = datetime.now(timezone.utc).timestamp() + timeout_s
        try:
            while not done.is_set() and datetime.now(timezone.utc).timestamp() < deadline:
                server.handle_request()
        finally:
            server.server_close()

    threading.Thread(target=_wait, daemon=True, name="gmail-oauth-callback").start()

    params = {
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    auth_url = f"{AUTH_URL}?{urllib.parse.urlencode(params)}"
    if open_browser:
        try:
            webbrowser.open(auth_url)
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "auth_url": auth_url, "redirect_uri": redirect_uri}


def refresh_access_token(
    settings: Any,
    *,
    refresh_token_sealed: str = "",
    opener: Callable[..., Any] | None = None,
) -> str:
    data = _read(settings)
    cid, csec = _effective_client(settings, data)
    rt_sealed = refresh_token_sealed or (str(_accounts(data)[0]["refresh_token"]) if _accounts(data) else "")
    if not cid or not rt_sealed:
        raise GmailOAuthError("Gmail OAuth is not connected.")
    form: dict[str, str] = {
        "grant_type": "refresh_token",
        "client_id": cid,
        "refresh_token": _unseal_secret(settings, rt_sealed),
    }
    if csec:
        form["client_secret"] = csec
    body = urllib.parse.urlencode(form).encode("utf-8")
    tok = _http_request(
        TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        opener=opener,
    )
    access = str(tok.get("access_token") or "").strip()
    if not access:
        raise GmailOAuthError("Could not refresh Google access token.")
    return access


def collect_gmail_oauth_messages(
    settings: Any,
    *,
    query: str,
    max_results: int,
    now: datetime,
    finance_sink: Callable[[FetchedPage], None] | None = None,
    opener: Callable[..., Any] | None = None,
) -> list[FetchedPage]:
    """Read messages across all connected Google OAuth accounts (`gmail.readonly`)."""
    data = _read(settings)
    accts = _accounts(data)
    if not accts:
        raise GmailOAuthError("Gmail OAuth is not connected.")
    pages: list[FetchedPage] = []
    for idx, acct in enumerate(accts):
        access = refresh_access_token(settings, refresh_token_sealed=acct["refresh_token"], opener=opener)
        headers = {"Authorization": f"Bearer {access}"}
        qs = urllib.parse.urlencode({"q": query or "", "maxResults": max(1, min(int(max_results), 50))})
        listing = _http_request(f"{GMAIL_API}/messages?{qs}", headers=headers, opener=opener)
        messages = listing.get("messages") or []
        for entry in messages:
            msg_id = str((entry or {}).get("id") or "").strip()
            if not msg_id:
                continue
            detail = _http_request(
                f"{GMAIL_API}/messages/{urllib.parse.quote(msg_id)}?format=raw",
                headers=headers,
                opener=opener,
            )
            raw_b64 = str(detail.get("raw") or "")
            if not raw_b64:
                continue
            pad = "=" * (-len(raw_b64) % 4)
            raw_bytes = base64.urlsafe_b64decode((raw_b64 + pad).encode("ascii"))
            prefix = f"oauth-{idx}-" if idx else "oauth-"
            page = gmail.parse_email_bytes(raw_bytes, uid=f"{prefix}{msg_id}", now=now)
            sender = page.source_name.split(":", 1)[-1] if ":" in page.source_name else page.source_name
            if gmail.is_finance_email(sender, page.title):
                if finance_sink is not None:
                    finance_sink(page)
                continue
            pages.append(page)
    return pages
