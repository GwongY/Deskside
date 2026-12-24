"""Localhost-only (127.0.0.1) FastAPI workspace: student chat (AG-UI), actions, AXON telemetry.

Hard rules: binds to loopback only; every HTTP/WebSocket request is rejected unless both the peer
address and the Host/Origin headers are loopback; the page loads nothing from the network.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import logging
import re
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from secretary.bot import commands, messages
from secretary.bot.messages import reason_text
from secretary.chat.agui_stream import create_agui_router
from secretary.chat.service import UnifiedChatService
from secretary.collectors import sites as site_profiles
from secretary.collectors.notes_cortex import passage_view, sync_notes
from secretary.compliance import build_compliance_report
from secretary.config import Settings
from secretary.dashboard import events as ev
from secretary.dashboard.data import NODE_DEFS, Collector
from secretary.dashboard.finance_adapter import get_finance_panel
from secretary.dashboard.home import build_home
from secretary.dashboard.setup_status import FIRST_START_KEY, first_start, setup_status
from secretary.dashboard.test_attack import quarantine_count, run_test_attack
from secretary import (explain, lessons, mydata, privacy_report, recipe_admin, requestlog, settings_edit, site_admin,
                       timeline, undo)
from secretary.llm.client import server_status
from secretary.pipeline import deadlines, form_fill, mail_warn, model_input, study_flow, uncertainty
from secretary.pipeline.collect import MUTE_AFTER
from secretary.prefs import describe_study_prefs, update_study_prefs
from secretary.safety import egress, outbound_preview, personal_detail
from secretary.safety.cross_site import (ORIGIN_RE as _ORIGIN_RE, TAURI_ORIGIN_HOSTS as _TAURI_ORIGIN_HOSTS,  # noqa: F401
                                         make_guards, own_origin)
from secretary.collectors.portal import teach as recipe_teach
from secretary.collectors.portal.links import danger_words_from
from secretary.safety.approval_token import ApprovalBroker, ApprovalError, AutomationBiasGuardError
from secretary.safety.untrusted import detect_injection, should_auto_quarantine, strip_hidden_content
from secretary.store import repo, vault_lock
from secretary.store.db import connect

LOCAL_BIND_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# Sentinels used only by Starlette's TestClient (never a real socket peer / browser Host).
_TEST_PEERS = frozenset({"testclient"})
_TEST_HOSTS = frozenset({"testserver"})
# Tauri v2 (WebView2) pages send Origin http(s)://tauri.localhost; the peer socket is still loopback
# and Host is still 127.0.0.1, so only the Origin check needs to know this name.
STATIC_DIR = Path(__file__).parent / "static"
FONT_PATH = STATIC_DIR / "fonts" / "NotoSansHK.woff2"
TELEMETRY_INTERVAL_S = 2.0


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
    _VAULT_LOCKED_PREFIXES = ("/api/finance", "/api/personal-details", "/api/forms", "/api/secrets")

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


class PassphraseSetupPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    passphrase: str = Field(..., repr=False, min_length=1, max_length=512)
    auto_lock_minutes: int = Field(default=vault_lock.DEFAULT_AUTO_LOCK_MINUTES, ge=0, le=1440)
    scope: Literal["vault", "full"] = "vault"


class PassphraseUnlockPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    passphrase: str = Field(..., repr=False, min_length=1, max_length=512)


class PassphraseChangePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    old_passphrase: str = Field(..., repr=False, min_length=1, max_length=512)
    new_passphrase: str = Field(..., repr=False, min_length=1, max_length=512)
    auto_lock_minutes: int | None = Field(default=None, ge=0, le=1440)


class RestageEmailPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token_id: str = Field(..., min_length=1, max_length=120)
    to: list[str] | str
    cc: list[str] | str = Field(default_factory=list)
    subject: str = Field(..., max_length=200)
    body: str = Field(..., max_length=5000)


class SnoozePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hours: int = Field(default=24, ge=1, le=336)


class ResolveConflictPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keep_item_id: int = Field(ge=1)


class EffortPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hours: float | None = Field(default=None, ge=0.5, le=60)  # None = back to the keyword estimate


class StudyPrefsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_start: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    window_end: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    days: str | None = Field(default=None, max_length=40)
    max_hours_per_day: float | None = Field(default=None, ge=0.5, le=12)
    block_minutes: int | None = Field(default=None, ge=30, le=180)
    gap_minutes: int | None = Field(default=None, ge=0, le=60)
    prefer: str | None = Field(default=None, max_length=12)
    finish_buffer_hours: float | None = Field(default=None, ge=0, le=72)
    skip_public_holidays: bool | None = None


class FixDatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date_str: str = Field(..., max_length=10)
    time_str: str = Field(default="", max_length=5)


class ExportPayload(BaseModel):
    """Body of the My data export and its preview. `password` is used once to lock the file and is never stored,
    logged or audited."""

    model_config = ConfigDict(extra="forbid")
    confirm: bool = False
    categories: list[str] | None = None
    encrypt: bool = False  # the page turns it on by default; the API keeps the old plain file unless asked
    password: str | None = Field(default=None, repr=False, max_length=512)


class SecretPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str | None = Field(default=None, max_length=300)
    clear: bool = False
    confirm: bool = False


class MailAccountPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str | None = Field(default=None, max_length=260)
    app_password: str | None = Field(default=None, max_length=100)
    confirm: bool = False
    remove: bool = False


class AiSetupPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    what: Literal["main", "vision", "speed"] = "main"


class ModelStartPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    experts: bool = False


class OpenSitePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)


class ConfirmPayload(BaseModel):
    """Body of every My data export / delete: JSON, with an explicit confirm."""

    model_config = ConfigDict(extra="forbid")
    confirm: bool = False


class DiscordDetailPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["full", "minimal"]


class MyDataDeletePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["item", "source", "contact", "personal_detail", "notes_index"]
    key: str = Field(default="all", max_length=200)
    confirm: bool = False  # False: only say what would go (the counts for the confirm dialog)


class WipePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_text: str = Field(default="", max_length=40)


class SiteAddPayload(BaseModel):
    """A site the student adds (docs/PORTAL_READER_SPEC.md section 3): local config, tier T1."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=60)
    start_url: str = Field(default="", max_length=500)
    kind: Literal["", "canvas", "moodle", "blackboard", "brightspace", "generic", "outlook"] = ""
    preset: str = Field(default="", max_length=40)
    allowed_hosts: list[str] = Field(default_factory=list, max_length=10)


class SiteEditPayload(BaseModel):
    """The dashboard's site edit form. Host changes that widen what the reader opens need a T2 card."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=60)
    start_url: str | None = Field(default=None, max_length=500)
    kind: Literal["canvas", "moodle", "blackboard", "brightspace", "generic", "outlook"] | None = None
    allowed_hosts: list[str] | None = Field(default=None, max_length=10)
    signin_hosts: list[str] | None = Field(default=None, max_length=10)
    page_budget: int | None = Field(default=None, ge=1, le=500)
    time_limit_s: int | None = Field(default=None, ge=5, le=1800)
    enabled: bool | None = None


class SiteEnabledPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class PairingApprovePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=20)


class PairingRevokePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int


class RepairPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["approve", "reject"]


class TeachPayload(BaseModel):
    """Teach mode on the dashboard (docs/PORTAL_READER_SPEC.md section 6)."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "cancel", "done"]
    keep: list[int] = Field(default_factory=list, max_length=20)


class ItemTextPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=repo.ITEM_TEXT_MAX)
    course: str | None = Field(default=None, max_length=repo.ITEM_TEXT_MAX)


def _one_line(text: str | None) -> str | None:
    """Owner-typed text for a title or course: trimmed, one line, no control characters; None if not given."""
    if text is None:
        return None
    t = " ".join(text.split())
    if re.search(r"[\x00-\x1f\x7f]", t):
        raise ValueError("control characters")
    return t


class SandboxInjectPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(default="simulated_email", max_length=64)
    payload_text: str = Field(..., min_length=1, max_length=12000)


def _fallback_html() -> str:
    return ("<!doctype html><meta charset=utf-8><title>Local Owner Diagnostics</title>"
            "<p>Local Owner Diagnostics: static/index.html is missing.</p>")


_REAL_DEFAULT_PATHS = (Path("data/secretary.db"), Path("data/finance.db"))


def _assert_safe_public_sandbox(db_path: Path, settings: Settings, llm: Any) -> None:
    """Fail closed before serving without LoopbackGuard (hosted judge sandbox only)."""
    if settings.data_label != "simulated":
        raise RuntimeError("Refusing public sandbox: data_label must be 'simulated'.")
    if settings.gmail_configured or settings.discord_bot_token.strip() or settings.gmail_app_password.strip():
        raise RuntimeError("Refusing public sandbox: real Gmail/Discord credentials detected.")
    if settings.email_send_mode == "send" or settings.outlook_send_account.strip():
        raise RuntimeError("Refusing public sandbox: email sending must not be 'send' and outlook_send_account must be empty.")
    if llm is not None:
        raise RuntimeError("Refusing public sandbox: a public server must not proxy the owner's local model.")
    real = {p.resolve() for p in _REAL_DEFAULT_PATHS}
    if db_path.resolve() in real or Path(settings.finance_db_path).resolve() in real:
        raise RuntimeError("Refusing public sandbox: cannot mount data/secretary.db or data/finance.db.")


# Google's own page where an app password is made; the Mail account guide links to it (opened in a normal browser tab).
GMAIL_APP_PASSWORD_URL = "https://myaccount.google.com/apppasswords"


def create_dashboard_app(
    db_path: Path | str,
    *,
    settings: Settings | None = None,
    bus: ev.EventBus | None = None,
    doctor_fn: Any = None,
    gpu_fn: Any = None,
    dev_repo: Path | str | None = None,
    telemetry_interval: float = TELEMETRY_INTERVAL_S,
    llm: Any = None,
    sandbox_public: bool = False,
    now_fn: Any = None,
    mail_client: Any = None,
) -> FastAPI:
    """`sandbox_public=True` is only for the hosted judge sandbox (sandbox/hosted.py): it drops the
    loopback guard, so it refuses to start unless the data is simulated and no secrets are loaded.
    `now_fn` (tests) replaces the clock used by /api/home and the test attack."""
    base = settings or Settings()
    settings = base.model_copy(update={"db_path": Path(db_path)})
    data_dir = Path(db_path).parent
    boot_state = {"unlocked_init_done": False}

    def _on_unlocked() -> None:
        if sandbox_public:
            return
        if vault_lock.is_locked(data_dir):
            return
        from secretary import secret_store

        secret_store.apply(settings)
        if boot_state["unlocked_init_done"]:
            return
        settings_edit.apply_overrides_from_db(settings)  # chat-made setting changes (secretary/settings_edit.py)
        from secretary.safety import outbound as _outbound

        _outbound.ensure_planted(db_path)
        mail_warn.refresh_assessments(db_path, now=datetime.now(settings.tz))
        if settings.notes_dir is not None:
            try:
                sync_notes(settings)
            except Exception:  # noqa: BLE001
                pass
        boot_state["unlocked_init_done"] = True

    if sandbox_public:
        settings_edit.apply_overrides_from_db(settings)
        _assert_safe_public_sandbox(Path(db_path), settings, llm)
    elif not vault_lock.is_campus_locked(data_dir):
        settings_edit.apply_overrides_from_db(settings)  # chat-made setting changes (secretary/settings_edit.py)
        from secretary import secret_store

        secret_store.apply(settings)  # the bot token pasted in Settings -> Discord bot (sealed on this PC)
    bus = bus or ev.default_bus
    bus.enable()  # the graph hook publishes only while a dashboard is alive in this process
    collector = Collector(settings, bus, doctor_fn=doctor_fn, gpu_fn=gpu_fn, dev_repo=dev_repo)
    approval_broker = ApprovalBroker(policy_version=settings.policy_version)
    chat_service = UnifiedChatService(db_path=db_path, settings=settings, llm=llm,
                                      allow_network=not sandbox_public, mail_client=mail_client)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):  # noqa: ANN202
        # Index the notes folder (read-only) in a worker thread so a big folder never blocks the event loop.
        task = None
        if not sandbox_public and not vault_lock.is_campus_locked(data_dir):
            if settings.notes_dir is not None:
                task = asyncio.create_task(asyncio.to_thread(sync_notes, settings))
            # the hidden privacy decoys exist from the first start, not only after a collect
            from secretary.safety import outbound as _outbound

            await asyncio.to_thread(_outbound.ensure_planted, db_path)
            await asyncio.to_thread(mail_warn.refresh_assessments, db_path, now=datetime.now(settings.tz))
            boot_state["unlocked_init_done"] = True

        if not sandbox_public:
            def _resume() -> None:  # the model server the owner started here comes back after a restart
                try:
                    from secretary.llm import server as model_server

                    model_server.resume_after_restart(settings)
                    from secretary.bot import process as bot_process

                    bot_process.resume_after_restart(settings)  # the bot the owner started here, unless stopped
                except Exception:  # noqa: BLE001 - never stops the dashboard from starting
                    pass

            asyncio.create_task(asyncio.to_thread(_resume))

        async def ledger_flush_loop() -> None:  # network ledger: write the counts every 5 minutes
            while True:
                await asyncio.sleep(60)
                if vault_lock.is_campus_locked(data_dir):
                    continue
                try:
                    await asyncio.to_thread(egress.flush_if_due, db_path)
                except Exception:  # noqa: BLE001 - a ledger problem must not stop the dashboard
                    pass

        async def ai_idle_loop() -> None:
            """Unload an AI this app loaded once nobody uses it (the bot does the same while it runs)."""
            from secretary.llm import on_demand

            while True:
                await asyncio.sleep(60)
                try:
                    if not collect_state["running"]:
                        await asyncio.to_thread(on_demand.tick, settings)
                except Exception:  # noqa: BLE001 - never stops the dashboard
                    pass

        async def idle_lock_loop() -> None:
            """Check passphrase idle auto-lock every 30 seconds."""
            while True:
                await asyncio.sleep(30)
                try:
                    vault_lock.check_idle_lock(data_dir)
                except Exception:  # noqa: BLE001
                    pass

        async def watch_loop() -> None:
            """Watches run here only while the Discord bot is off (the bot runs them and sends the message)."""
            from secretary import watch as watch_mod
            from secretary.bot import process as bot_process

            def work() -> None:
                if vault_lock.is_campus_locked(data_dir) or bot_process.status(settings)["running"]:
                    return
                conn = connect(db_path)
                try:
                    if not repo.is_paused(conn):
                        watch_mod.run_due(conn, chat_service.watch_read, now=_now())
                finally:
                    conn.close()

            while True:
                await asyncio.sleep(300)
                try:
                    await asyncio.to_thread(work)
                except Exception:  # noqa: BLE001 - a watch problem must not stop the dashboard
                    pass

        flusher = None if sandbox_public or not egress.is_installed() else asyncio.create_task(ledger_flush_loop())
        watcher = None if sandbox_public else asyncio.create_task(watch_loop())
        idler = None if sandbox_public else asyncio.create_task(ai_idle_loop())
        locker = None if sandbox_public else asyncio.create_task(idle_lock_loop())
        try:
            yield
        finally:
            if task is not None and not task.done():
                task.cancel()
            if flusher is not None:
                flusher.cancel()
            if watcher is not None:
                watcher.cancel()
            if idler is not None:
                idler.cancel()
            if locker is not None:
                locker.cancel()

    app = FastAPI(title="Campus Secretary Local Workspace", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    if not sandbox_public:
        app.add_middleware(VaultLockGuard, data_dir=data_dir)
        app.add_middleware(LoopbackGuard)
    app.state.bus = bus
    app.state.collector = collector
    app.state.approval_broker = approval_broker
    app.state.chat_service = chat_service

    # One set of cross-site guards for every mutating route (docs/HARDENING_BATCH2_SPEC.md D1). A web page open
    # in the same browser can reach 127.0.0.1, so each POST/PUT/PATCH/DELETE needs the header and own Origin.
    _guards = make_guards(allow_tauri=not sandbox_public)
    guard_mutation = _guards["mutation"]
    guard_action = _guards["action"]
    guard_upload = _guards["upload"]
    guard_file = _guards["file"]

    def _wake_ai() -> None:
        """A chat message loads the AI again if it was unloaded while idle (this answer uses keywords)."""
        if not sandbox_public:
            from secretary.llm import on_demand

            on_demand.wake_for_chat(settings)

    # Natural-language chat (AG-UI stream) + signed T2 approvals
    app.include_router(dependencies=[Depends(guard_mutation), Depends(_wake_ai)], router=create_agui_router(
        parse_intent=chat_service.parse_intent,
        execute_safe_intent=chat_service.execute_safe_intent,
        execute_approved_t2=chat_service.execute_approved_t2,
        approval_broker=approval_broker,
        resolve_t2_target=chat_service.resolve_t2_target,
        describe_t2_target=chat_service.describe_t2_target,
        bind_t2_arguments=chat_service.bind_t2_arguments,
        prepare_send_email=chat_service.prepare_send_email,
        preview_t2=chat_service.preview_t2,
        clarify_t2_target=chat_service.clarify_t2_target,
        should_use_agent_loop=chat_service.should_use_agent_loop,
        run_agent_loop=chat_service.run_agent_loop_for_chat,
    ))

    @app.post("/api/agent-loop/stop", dependencies=[Depends(guard_action)])
    def api_agent_loop_stop(body: dict[str, Any]) -> dict[str, Any]:
        run_id = str((body or {}).get("run_id") or "").strip()
        if not run_id:
            return {"ok": False, "stopped": False}
        stopped = chat_service.cancel_run(run_id)
        return {"ok": True, "stopped": stopped}

    @app.post("/api/agent-loop/pause", dependencies=[Depends(guard_action)])
    def api_agent_loop_pause(body: dict[str, Any]) -> dict[str, Any]:
        run_id = str((body or {}).get("run_id") or "").strip()
        if not run_id:
            return {"ok": False, "paused": False}
        paused = chat_service.pause_run(run_id)
        return {"ok": True, "paused": paused}

    @app.post("/api/agent-loop/resume", dependencies=[Depends(guard_action)])
    def api_agent_loop_resume(body: dict[str, Any]) -> dict[str, Any]:
        run_id = str((body or {}).get("run_id") or "").strip()
        if not run_id:
            return {"ok": False, "resumed": False}
        resumed = chat_service.resume_run(run_id)
        return {"ok": True, "resumed": resumed}

    # ---------------- pages & health ----------------
    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "bind": "public-sandbox" if sandbox_public else "127.0.0.1",
                "data_label": settings.data_label}

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        page = STATIC_DIR / "index.html"
        return page.read_text(encoding="utf-8") if page.is_file() else _fallback_html()

    def _now() -> datetime:
        return now_fn() if now_fn is not None else datetime.now(settings.tz)

    @app.get("/fonts/NotoSansHK.woff2")
    def font_noto_sans_hk() -> FileResponse:
        if not FONT_PATH.is_file():
            raise HTTPException(status_code=404, detail="font not installed")
        return FileResponse(FONT_PATH, media_type="font/woff2",
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})

    # ---------------- passphrase vault lock (RAM-only key) ----------------
    @app.get("/api/vault/lock")
    def api_vault_lock_status() -> dict[str, Any]:
        st = vault_lock.status(data_dir, db_path=Path(db_path), finance_db_path=Path(settings.finance_db_path))
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return st

    @app.post("/api/vault/lock/setup", dependencies=[Depends(guard_mutation)])
    async def api_vault_lock_setup(body: PassphraseSetupPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            st = await asyncio.to_thread(
                vault_lock.enable_passphrase,
                data_dir,
                body.passphrase,
                db_path=Path(db_path),
                finance_db_path=Path(settings.finance_db_path),
                auto_lock_minutes=body.auto_lock_minutes,
                scope=body.scope,
            )
        except vault_lock.VaultLockError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return {"ok": True, **st}

    @app.post("/api/vault/unlock", dependencies=[Depends(guard_mutation)])
    async def api_vault_unlock(body: PassphraseUnlockPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            st = await asyncio.to_thread(
                vault_lock.unlock,
                data_dir,
                body.passphrase,
                db_path=Path(db_path),
                finance_db_path=Path(settings.finance_db_path),
            )
        except vault_lock.VaultLockError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from None
        await asyncio.to_thread(_on_unlocked)
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return {"ok": True, **st}

    @app.post("/api/vault/lock", dependencies=[Depends(guard_action)])
    def api_vault_lock_now() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        if not vault_lock.is_passphrase_mode(data_dir):
            raise HTTPException(status_code=400, detail="Passphrase lock is not enabled.")
        vault_lock.lock(data_dir)
        st = vault_lock.status(data_dir, db_path=Path(db_path), finance_db_path=Path(settings.finance_db_path))
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return {"ok": True, **st}

    @app.post("/api/vault/lock/change", dependencies=[Depends(guard_mutation)])
    async def api_vault_lock_change(body: PassphraseChangePayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            st = await asyncio.to_thread(
                vault_lock.change_passphrase,
                data_dir,
                body.old_passphrase,
                body.new_passphrase,
                db_path=Path(db_path),
                finance_db_path=Path(settings.finance_db_path),
                auto_lock_minutes=body.auto_lock_minutes,
                scope=body.scope,
            )
        except vault_lock.VaultLockError as exc:
            raise HTTPException(status_code=403 if "Incorrect" in str(exc) else 400, detail=str(exc)) from None
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return {"ok": True, **st}

    @app.post("/api/vault/lock/disable", dependencies=[Depends(guard_mutation)])
    async def api_vault_lock_disable(body: PassphraseUnlockPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            st = await asyncio.to_thread(
                vault_lock.disable_passphrase,
                data_dir,
                body.passphrase,
                db_path=Path(db_path),
                finance_db_path=Path(settings.finance_db_path),
            )
        except vault_lock.VaultLockError as exc:
            raise HTTPException(status_code=403 if "Incorrect" in str(exc) else 400, detail=str(exc)) from None
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return {"ok": True, **st}

    # ---------------- editable email approval card restaging ----------------
    @app.post("/api/approvals/restage-email", dependencies=[Depends(guard_mutation)])
    async def api_approvals_restage_email(body: RestageEmailPayload) -> dict[str, Any]:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Email sending is off in the public sandbox.")

        def _split_addrs(val: list[str] | str) -> list[str]:
            if isinstance(val, list):
                return [s.strip() for s in val if s and s.strip()]
            return [s.strip() for s in re.split(r"[,;\s]+", val or "") if s.strip()]

        try:
            card = await asyncio.to_thread(
                chat_service.restage_email_approval,
                approval_broker,
                token_id=body.token_id,
                to=_split_addrs(body.to),
                cc=_split_addrs(body.cc),
                subject=body.subject,
                body=body.body,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, "card": card}

    # ---------------- home screen ----------------
    @app.get("/api/home")
    def api_home() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            return build_home(conn, settings, now=_now(), quarantine_count=quarantine_count(conn))
        finally:
            conn.close()

    @app.get("/api/setup-status")
    def api_setup_status() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            return setup_status(settings, conn, sandbox_public=sandbox_public)
        finally:
            conn.close()

    @app.get("/api/skipped")
    def api_skipped() -> dict[str, Any]:
        """Skipped mail for the 'why was this skipped?' review (short previews, local only)."""
        conn = connect(db_path)
        try:
            items = repo.skipped_for_review(conn, limit=50)
            for it in items:
                it["reason_text"] = reason_text(it["filtered_reason"])
            return {"items": items, "counts": repo.triage_label_counts(conn)}
        finally:
            conn.close()

    @app.post("/api/skipped/{raw_item_id}/{verdict}", dependencies=[Depends(guard_action)])
    def api_skipped_label(raw_item_id: int, verdict: str) -> dict[str, Any]:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Labels are off in the public sandbox.")
        if verdict not in ("correct", "wrong"):
            raise HTTPException(status_code=400, detail="verdict must be correct or wrong")
        conn = connect(db_path)
        try:
            try:
                repo.label_skip(conn, raw_item_id, f"{verdict}_skip", now=_now())
            except ValueError as exc:
                missing = conn.execute("SELECT 1 FROM raw_item WHERE id = ?", (raw_item_id,)).fetchone() is None
                raise HTTPException(status_code=404 if missing else 409, detail=str(exc)) from exc
            return {"ok": True, "counts": repo.triage_label_counts(conn),
                    "message": ("Marked as a good skip." if verdict == "correct"
                                else "Marked as wrongly skipped; it will be read on the next collect.")}
        finally:
            conn.close()

    @app.get("/api/opportunities")
    def api_opportunities() -> dict[str, Any]:
        """Open opportunity cards, read-only (same fields as the chat's opportunities card)."""
        conn = connect(db_path)
        try:
            opps = [o for o in repo.list_opportunities(conn) if o.status not in ("dropped", "result")]
            return {"opportunities": [
                {"id": o.id, "name": o.name, "organiser": o.organiser,
                 "deadline": o.deadline.isoformat() if o.deadline else None,
                 "fit_score": o.fit_score, "status": o.status, "official_url": o.official_url}
                for o in opps[:30]
            ]}
        finally:
            conn.close()

    @app.get("/api/prepare")
    def api_prepare(item_id: int | None = None, opp_id: int | None = None) -> dict[str, Any]:
        """'Prepare this': every next step for one deadline or opportunity, ready to approve
        (docs/LOYAL_UPGRADES_SPEC.md B3). Read-only: each step's approval goes through its own card."""
        from secretary.pipeline import prepare

        if (item_id is None) == (opp_id is None):
            raise HTTPException(status_code=400, detail="Give item_id or opp_id.")
        conn = connect(db_path)
        try:
            bundle = prepare.prepare(conn, settings, now=_now(), item_id=item_id, opp_id=opp_id)
        finally:
            conn.close()
        if bundle is None:
            raise HTTPException(status_code=404, detail="Not found.")
        return bundle

    # ---------------- student workspace & compliance ----------------
    @app.get("/api/compliance")
    def api_compliance() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            return build_compliance_report(conn, settings)
        finally:
            conn.close()

    @app.post("/api/student/items/{item_id}/done", dependencies=[Depends(guard_action)])
    def api_item_done(item_id: int) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "done", now=_now())
            msg = commands.cmd_done(conn, item_id, now=datetime.now(settings.tz))
            return {"ok": msg.startswith("Marked"), "message": msg}
        finally:
            conn.close()

    @app.get("/api/items/{item_id}/provenance")
    def api_item_provenance(item_id: int) -> dict[str, Any]:
        """Where this item's date came from, and any other source that disagrees (SQLite only, no model).
        Quotes, subjects and sender names are untrusted: the page shows them with textContent."""
        conn = connect(db_path)
        try:
            prov = repo.item_provenance(conn, item_id)
            if prov is None:
                raise HTTPException(status_code=404, detail=f"No item #{item_id}.")
            conflicts = [c.as_dict() for c in deadlines.find_conflicts(conn, item_id, tz=settings.tz)]
            return {"provenance": prov, "conflicts": conflicts,
                    "uncertainty": uncertainty.assess(conn, item_id, tz=settings.tz).as_dict()}
        finally:
            conn.close()

    @app.get("/api/explain")
    def api_explain(item_id: int | None = Query(None, ge=1), raw_item_id: int | None = Query(None, ge=1),
                    aspect: str | None = Query(None, max_length=20),
                    lang: str = Query("en", pattern="^(en|zh-HK)$")) -> dict[str, Any]:
        """Why the agent decided what it did about one item or one skipped mail: fixed sentences from stored facts
        (no model, nothing written). Read-only, so no guard_mutation. Titles and quotes in the answer are
        untrusted: the page shows them with textContent."""
        if (item_id is None) == (raw_item_id is None):
            raise HTTPException(status_code=400, detail="Give item_id or raw_item_id.")
        if aspect is not None and aspect not in explain.ASPECTS:
            raise HTTPException(status_code=400, detail="Unknown aspect.")
        conn = connect(db_path)
        try:
            if raw_item_id is not None:
                e = explain.explain_skipped(conn, raw_item_id)
            else:
                e = explain.explain_item(conn, int(item_id or 0), now=_now(), tz=settings.tz, aspect=aspect)
            if e.target_kind == "not_found":
                raise HTTPException(status_code=404, detail=explain.not_found_text(lang))
            return e.as_dict(lang)
        finally:
            conn.close()

    @app.get("/api/items/{item_id}/model-input")
    def api_item_model_input(item_id: int) -> dict[str, Any]:
        """What the local model was sent for this item's message, rebuilt with the agent's own prompt code
        (docs/PRIVACY_PROOF_SPEC.md B4). The text is the owner's own mail: the page shows it with textContent."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            try:
                return model_input.build(conn, settings, item_id, now=_now())
            except model_input.NotAvailable:
                raise HTTPException(status_code=404, detail=f"No item #{item_id}.") from None
        finally:
            conn.close()

    @app.post("/api/student/items/{item_id}/resolve-conflict", dependencies=[Depends(guard_mutation)])
    def api_item_resolve_conflict(item_id: int, body: ResolveConflictPayload) -> dict[str, Any]:
        """Owner picks one of the disagreeing dates (T1). The other item becomes done, never deleted."""
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "resolve_conflict", now=_now())
            msg = commands.cmd_resolve_conflict(conn, item_id, body.keep_item_id,
                                                now=datetime.now(settings.tz), tz=settings.tz)
            return {"ok": msg.startswith("Kept"), "message": msg}
        finally:
            conn.close()

    @app.post("/api/student/items/{item_id}/snooze", dependencies=[Depends(guard_mutation)])
    def api_item_snooze(item_id: int, body: SnoozePayload) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "snooze", now=_now())
            msg = commands.cmd_snooze(conn, item_id, now=datetime.now(settings.tz), tz=settings.tz, hours=body.hours)
            return {"ok": not msg.startswith("No "), "message": msg}
        finally:
            conn.close()

    # ---------------- study plan (docs/STUDY_PLAN_SPEC.md) ----------------
    @app.get("/api/study-plan")
    def api_study_plan() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            return study_flow.dashboard_state(conn, settings, now=_now())
        finally:
            conn.close()

    @app.get("/api/study-plan/{plan_id}")
    def api_study_plan_view(plan_id: int) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            return study_flow.plan_view(conn, settings, plan_id)
        except study_flow.StudyPlanError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/study-plan/blocks/{block_id}/{status}", dependencies=[Depends(guard_action)])
    def api_study_block(block_id: int, status: str) -> dict[str, Any]:
        if status not in ("done", "skipped"):
            raise HTTPException(status_code=400, detail="status must be done or skipped")
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "study_block", now=_now())
            tr = undo.begin(conn, "study_block_status", {"block_id": block_id})
            ok = repo.set_study_block_status(conn, block_id, status, now=_now())
            if ok:
                undo.finish(tr, conn, now=_now())
            return {"ok": ok, "message": (f"Block #{block_id} {status}." if ok
                                          else f"Block #{block_id} is not open.")}
        finally:
            conn.close()

    @app.post("/api/student/items/{item_id}/effort", dependencies=[Depends(guard_mutation)])
    def api_item_effort(item_id: int, body: EffortPayload) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "effort", now=_now())
            tr = undo.begin(conn, "effort", {"item_id": item_id})
            ok = repo.set_item_effort(conn, item_id, body.hours)
            if ok:
                repo.audit(conn, "owner", "effort", {"item_id": item_id}, now=_now())
                undo.finish(tr, conn, now=_now())
                repo.mark_study_plan_stale(conn, now=_now(), item_id=item_id)
            return {"ok": ok, "message": "Saved." if ok else f"No active item #{item_id}."}
        finally:
            conn.close()

    @app.post("/api/study-prefs", dependencies=[Depends(guard_mutation)])
    def api_study_prefs(body: StudyPrefsPayload) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            try:
                prefs = update_study_prefs(conn, **body.model_dump())
            except ValueError as exc:
                return {"ok": False, "message": f"Not changed: {exc}."}
            repo.mark_study_plan_stale(conn, now=_now())
            return {"ok": True, "message": describe_study_prefs(prefs)}
        finally:
            conn.close()

    @app.post("/api/timetable", dependencies=[Depends(guard_file)])
    async def api_timetable(request: Request) -> dict[str, Any]:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Uploads are off in the public sandbox.")
        data = await request.body()
        if len(data) > repo.TIMETABLE_MAX_BYTES:
            raise HTTPException(status_code=413, detail="The file is larger than 512 KB.")
        conn = connect(db_path)
        try:
            try:
                msg = study_flow.save_timetable_upload(conn, settings, data, now=_now())
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Not saved: {exc}.") from exc
            return {"ok": True, "message": msg}
        finally:
            conn.close()

    # ---------------- fill a PDF form (docs/FORM_FILL_SPEC.md) ----------------
    @app.post("/api/forms", dependencies=[Depends(guard_file)])
    async def api_forms(request: Request) -> dict[str, Any]:
        """A blank PDF form (raw application/pdf body, name in X-Filename). Returns a T2 approval card
        in the same shape as the chat's cards, or an explanation when nothing can be filled.
        The card holds labels and masked values only."""
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Forms are off in the public sandbox.")
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > form_fill.MAX_PDF_BYTES:
            raise HTTPException(status_code=413, detail="That PDF is larger than 10 MB.")
        data = await request.body()
        if len(data) > form_fill.MAX_PDF_BYTES:
            raise HTTPException(status_code=413, detail="That PDF is larger than 10 MB.")
        filename = form_fill.decode_header_name(request.headers.get("x-filename", ""))
        try:
            return await asyncio.to_thread(chat_service.stage_form_upload, data, filename, approval_broker)
        except ValueError as exc:  # a fixed, owner-facing reason
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---------------- sensitive personal details (docs/FORM_FILL_SPEC.md section 3) ----------------
    def _no_details_in_sandbox() -> None:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Personal details are off in the public sandbox.")

    def _detail_key(key: str) -> str:
        if key not in personal_detail.KEYS:
            raise HTTPException(status_code=404, detail="Unknown detail.")
        return key

    @app.get("/api/personal-details")
    def api_personal_details() -> dict[str, Any]:
        _no_details_in_sandbox()
        return {"details": chat_service.personal_details_view()}  # masked values only

    @app.put("/api/personal-details/{key}", dependencies=[Depends(guard_mutation)])
    async def api_personal_detail_put(key: str, request: Request) -> dict[str, Any]:
        _no_details_in_sandbox()
        _detail_key(key)
        raw = await request.body()
        if len(raw) > 2000:
            raise HTTPException(status_code=413, detail="That value is too long.")
        try:  # parsed by hand: a framework validation error would echo the value back
            value = json.loads(raw.decode("utf-8")).get("value")
        except (ValueError, AttributeError):
            value = None
        if not isinstance(value, str):
            raise HTTPException(status_code=400, detail="Send {\"value\": \"...\"}.")
        try:
            masked = await asyncio.to_thread(chat_service.set_personal_detail_value, key, value)
        except personal_detail.PersonalDetailError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "key": key, "masked": masked}

    @app.delete("/api/personal-details/{key}", dependencies=[Depends(guard_action)])
    async def api_personal_detail_delete(key: str) -> dict[str, Any]:
        _no_details_in_sandbox()
        _detail_key(key)
        gone = await asyncio.to_thread(chat_service.delete_personal_detail_value, key)
        return {"ok": True, "key": key, "deleted": gone}

    # ---------------- My data and What I did (docs/TRUST_UPGRADES_SPEC.md U2) ----------------
    def _no_my_data_in_sandbox() -> None:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="My data is off in the public sandbox.")

    @app.get("/api/my-data")
    def api_my_data() -> dict[str, Any]:
        """What is stored about you: counts per source, lists you can correct. Names only, no paths,
        personal details masked."""
        _no_my_data_in_sandbox()
        vault = chat_service.open_vault()
        conn = connect(db_path)
        try:
            return mydata.inventory(conn, settings, vault)
        finally:
            conn.close()
            if vault is not None:
                vault.close()

    # ---------------- Privacy report and Discord detail (docs/PRIVACY_PROOF_SPEC.md A3, A4) ----------------
    def _no_privacy_in_sandbox() -> None:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="The privacy report is off in the public sandbox.")

    @app.get("/api/privacy-report")
    def api_privacy_report(days: int = Query(7, ge=1, le=90)) -> dict[str, Any]:
        """The privacy report without the self-test (that is a POST: it takes a while and runs code)."""
        _no_privacy_in_sandbox()
        conn = connect(db_path)
        try:
            egress.flush(conn, _now())  # this process's own counts first
            return privacy_report.build_privacy_report(conn, settings, now=_now(), run_selftest=False, days=days)
        finally:
            conn.close()

    @app.get("/api/promo-senders")
    def api_promo_senders() -> dict[str, Any]:
        """Promo and newsletter senders of the last 30 days, for the cleanup card (docs/LOYAL_UPGRADES_SPEC.md B1)."""
        from secretary import promo_cleanup

        conn = connect(db_path)
        try:
            return {"senders": [p.as_dict() for p in promo_cleanup.list_promo_senders(conn, now=_now())]}
        finally:
            conn.close()

    @app.post("/api/promo-senders", dependencies=[Depends(guard_mutation)])
    def api_promo_sender_action(body: dict[str, Any]) -> dict[str, Any]:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Changes are off in the public sandbox.")
        from secretary import promo_cleanup

        sender, action = str(body.get("sender") or ""), str(body.get("action") or "")
        if action not in ("keep", "unsubscribe", "clear") or not sender:
            raise HTTPException(status_code=400, detail="sender and action (keep, unsubscribe or clear) are needed")
        conn = connect(db_path)
        try:
            return promo_cleanup.apply(conn, sender, action, now=_now())
        finally:
            conn.close()

    @app.get("/api/remembered")
    def api_remembered() -> dict[str, Any]:
        """What I remember about you, and what the model is told about you (docs/LOYAL_UPGRADES_SPEC.md B2)."""
        _no_my_data_in_sandbox()
        from secretary import memory_view

        vault = chat_service.open_vault()
        conn = connect(db_path)
        try:
            return memory_view.sections(conn, settings, vault)
        finally:
            conn.close()
            if vault is not None:
                vault.close()

    @app.post("/api/remembered/forget", dependencies=[Depends(guard_mutation)])
    def api_memory_forget(body: dict[str, Any]) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary import memory_view
        from secretary.pipeline.collect import requeue_after_prefs_change

        kind, key = str(body.get("kind") or ""), str(body.get("key") or "")
        if kind not in memory_view.FORGET_KINDS or not key:
            raise HTTPException(status_code=400, detail="kind and key are needed")
        conn = connect(db_path)
        try:
            result = memory_view.forget(conn, kind, key, now=_now())
            if result["ok"] and kind != "profile":
                requeue_after_prefs_change(conn, now=_now(), use_model=settings.llm_triage)
            return result
        finally:
            conn.close()

    @app.post("/api/remembered/interest", dependencies=[Depends(guard_mutation)])
    def api_memory_interest(body: dict[str, Any]) -> dict[str, Any]:
        """Keep or skip mail about a topic: the same change (audit, undo, re-check) as chat and /interests."""
        _no_my_data_in_sandbox()
        from secretary import prefs

        choice, terms = body.get("choice"), prefs._clean_terms(str(body.get("term") or ""))
        if choice not in ("keep", "skip") or not terms:
            raise HTTPException(status_code=400,
                                detail=f"Type a topic of up to {prefs.MAX_TERM_LEN} letters, then choose Keep or Skip.")
        conn = connect(db_path)
        try:
            commands.cmd_interests(conn, now=_now(), use_model=settings.llm_triage, **{choice: ", ".join(terms)})
            cur = prefs.load_interests(conn)
        finally:
            conn.close()
        if not set(terms) <= set(cur.keep if choice == "keep" else cur.skip):
            return {"ok": False, "message": f"That list is full ({prefs.MAX_TERMS} topics). Forget one first."}
        verb = "keep" if choice == "keep" else "skip"
        return {"ok": True, "message": f"Saved: I will {verb} mail about {', '.join(terms)}. "
                                       "You can undo this from the timeline."}

    @app.get("/api/accounts")
    def api_accounts() -> dict[str, Any]:
        """Account vaults (docs/LOYAL_UPGRADES_SPEC.md B4): label, size, encryption, key and last move. No path."""
        _no_my_data_in_sandbox()
        from secretary.store import account_vault

        conn = connect(db_path)
        try:
            return {"enabled": bool(settings.account_vaults), "encryption": account_vault.encrypted(),
                    "accounts": account_vault.list_accounts(conn, mail_address=settings.gmail_address)}
        finally:
            conn.close()

    @app.post("/api/accounts/forget", dependencies=[Depends(guard_mutation)])
    def api_accounts_forget(body: dict[str, Any]) -> dict[str, Any]:
        """Forget one account: without confirm it only counts; with confirm it deletes its rows, vault and key."""
        _no_my_data_in_sandbox()
        from secretary.store import account_vault

        account = str(body.get("account") or "")
        conn = connect(db_path)
        try:
            r = account_vault.forget_account(conn, account, now=_now(), mail_address=settings.gmail_address,
                                             confirm=body.get("confirm") is True)
        finally:
            conn.close()
        if not r["ok"]:
            raise HTTPException(status_code=404, detail=r["message"])
        return r

    # ---------------- buttons for steps that were command-only (test plan, PR #16) ----------------
    def _without_bot(fn):  # noqa: ANN001
        """Run a whole-database change only while the Discord bot (which runs collect) is closed: holding its
        lock proves it is not writing now. The dashboard itself is this process."""
        from secretary.store.instance_lock import DatabaseInUse, acquire_db_lock

        try:
            lock = acquire_db_lock(db_path, role="bot")
        except DatabaseInUse:
            raise HTTPException(status_code=409, detail="Close the Discord bot first: it may be collecting mail "
                                                        "right now. Then press the button again.") from None
        try:
            return fn()
        finally:
            lock.release()

    @app.get("/api/accounts/move-preview")
    def api_accounts_move_preview() -> dict[str, Any]:
        """Dry run of moving stored message text into the account vaults: counts only, nothing changes."""
        _no_my_data_in_sandbox()
        from secretary.store import account_vault

        conn = connect(db_path)
        try:
            res = account_vault.move_processed(conn, now=_now(), mail_address=settings.gmail_address, dry_run=True)
        finally:
            conn.close()
        return {"total": res.total, "per_account": res.per_account, "enabled": bool(settings.account_vaults),
                "encryption": account_vault.encrypted()}

    @app.post("/api/accounts/move", dependencies=[Depends(guard_mutation)])
    def api_accounts_move(body: ConfirmPayload) -> dict[str, Any]:
        """Move stored message text into the account vaults, after a backup of the main database."""
        _no_my_data_in_sandbox()
        if body.confirm is not True:
            raise HTTPException(status_code=400, detail="Confirm the move first.")
        from secretary.store import account_vault

        if not account_vault.encrypted():
            raise HTTPException(status_code=409, detail="Encryption is not installed on this PC, so nothing was "
                                                        "moved. Install the vault extra first.")

        def go() -> dict[str, Any]:
            conn = connect(db_path)
            try:
                res = account_vault.move_processed(conn, now=_now(), mail_address=settings.gmail_address,
                                                   backup=True)
            finally:
                conn.close()
            msg = f"Moved {res.total} message{'s' if res.total != 1 else ''} into account vaults."
            if res.backup:
                msg += f" A backup of the main database was saved first (data/backup/{res.backup})."
            if not settings.account_vaults:
                msg += " Turn account vaults on so new mail moves after each collect."
            return {"ok": True, "total": res.total, "per_account": res.per_account, "backup": res.backup,
                    "message": msg}

        return _without_bot(go)

    @app.post("/api/accounts/rollback", dependencies=[Depends(guard_mutation)])
    def api_accounts_rollback(body: ConfirmPayload) -> dict[str, Any]:
        """Put every message text back into the main database. Vault files are deleted only if all came back."""
        _no_my_data_in_sandbox()
        if body.confirm is not True:
            raise HTTPException(status_code=400, detail="Confirm first.")
        from secretary.store import account_vault

        def go() -> dict[str, Any]:
            conn = connect(db_path)
            try:
                r = account_vault.rollback(conn, now=_now())
            finally:
                conn.close()
            msg = (f"Put back {r['restored']} message{'s' if r['restored'] != 1 else ''}; "
                   f"deleted {r['deleted_vaults']} vault file{'s' if r['deleted_vaults'] != 1 else ''}.")
            if r["missing"]:
                msg += f" {r['missing']} could not be found, so the vault files were kept."
            elif settings.account_vaults:
                msg += " Turn account vaults off, or new mail moves again after the next collect."
            return {"ok": not r["missing"], **r, "message": msg}

        return _without_bot(go)

    @app.get("/api/experts")
    def api_experts() -> dict[str, Any]:
        """The campus experts (LoRA) routing in use: which step goes to which adapter, or off."""
        val = str(getattr(settings, "llm_lora_by_step", "") or "").strip()
        return {"value": val if val and val.lower() not in ("off", "none") else "off"}

    _SHOWN_SETTINGS = ("email_send_mode", "email_send_max_per_day", "outlook_send_account", "notes_dir",
                       "llama_server_bin", "llm_model_file", "llm_lora_files", "llm_lora_by_step", "llm_model",
                       "vision_model_file", "vision_mmproj_file", "chrome_path", "whisper_model_dir", "polyu_sso_auto")

    @app.get("/api/setting-values")
    def api_setting_values() -> dict[str, Any]:
        """The current value of the settings the Settings page offers buttons for (changed only by an Ask card)."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            out = {}
            for key in _SHOWN_SETTINGS:
                spec = settings_edit._BY_KEY.get(key)
                if spec is None:
                    continue
                val = settings_edit.current_value(conn, settings, spec)
                shown = spec.show(None if val in ("off", None) and spec.kind in ("folder", "llama_exe", "gguf",
                                                                                "gguf_list") else val)
                out[key] = {"label": spec.label, "value": shown,
                            "raw": "" if val is None else str(val), "restart": spec.restart}
            return {"settings": out}
        finally:
            conn.close()

    # ---- the local model server (Settings -> Model): status, Start (base or with experts), Stop ----
    def _llm_seen(st: dict[str, Any]) -> dict[str, Any]:
        llm_obj = getattr(chat_service, "llm", None)
        if st.get("up") and hasattr(llm_obj, "mark_online"):
            llm_obj.mark_online()  # a server that is back answers the next chat at once
        return st

    @app.get("/api/model-server")
    def api_model_server() -> dict[str, Any]:
        from secretary.llm import server as model_server

        st = _llm_seen(model_server.status(settings))
        st["on_demand"] = False
        if sandbox_public:
            st.update(can_start_base=False, can_start_experts=False, log=None)
            return st
        from secretary.llm import on_demand

        if on_demand.available(settings):
            st.update(on_demand=True, can_start_base=True, idle_minutes=settings.ai_idle_minutes)
            if not st["started_here"] and on_demand.running_here(settings):
                st["started_here"] = True
                if not st["up"]:
                    st.update(loading=True, message="The model server is starting and loading the model. This can "
                                                    "take a minute.")
        return st

    @app.post("/api/model-server/start", dependencies=[Depends(guard_mutation)])
    async def api_model_server_start(body: ModelStartPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.llm import server as model_server

        from secretary.llm import on_demand

        on_demand.set_owner_off(settings, False)
        if on_demand.available(settings) and not model_server.missing(settings, experts=body.experts):
            # noted like a load by the desktop shortcut or a background read, so it unloads when idle
            if await asyncio.to_thread(on_demand.start, settings, experts=body.experts):
                return {"ok": True, "message": "Turning on. This can take a minute."}
            raise HTTPException(status_code=409, detail="The AI could not be started. Restart the PC and try again.")
        code, msg = await asyncio.to_thread(model_server.start, settings, experts=body.experts)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    from secretary.llm import setup_ai

    ai_setup = setup_ai.AiSetup(settings, save=setup_ai.save_paths(db_path, settings))
    app.state.ai_setup = ai_setup

    @app.get("/api/ai-setup")
    def api_ai_setup(what: Literal["main", "vision", "speed"] = "main") -> dict[str, Any]:
        """What the one-button AI setup would download, or how far it is. No file paths."""
        _no_my_data_in_sandbox()
        st = ai_setup.status(what)
        up = False
        if not st.get("installed"):
            url = settings.llm_base_url if what == "main" else settings.vision_base_url
            try:
                up = bool(server_status(url, timeout_s=0.4).get("up"))
            except Exception:  # noqa: BLE001 - treat probe errors as offline
                up = False
        st["server_up"] = up
        return st

    @app.post("/api/ai-setup/start", dependencies=[Depends(guard_mutation)])
    def api_ai_setup_start(body: AiSetupPayload) -> dict[str, Any]:
        """The owner pressed the button: download the pinned files, check them, save the settings, start the AI."""
        _no_my_data_in_sandbox()
        try:
            ai_setup.start(body.what)
        except setup_ai.SetupError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return {"ok": True, **ai_setup.status(body.what)}

    @app.post("/api/ai-setup/pause", dependencies=[Depends(guard_mutation)])
    def api_ai_setup_pause() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        ai_setup.pause()
        return {"ok": True, "message": "Paused. What is downloaded is kept."}

    @app.get("/api/first-start")
    def api_first_start() -> dict[str, Any]:
        if sandbox_public:
            return {"show": False, "connected": True}
        conn = connect(db_path)
        try:
            return first_start(settings, conn)
        finally:
            conn.close()

    @app.post("/api/first-start/done", dependencies=[Depends(guard_mutation)])
    def api_first_start_done() -> dict[str, Any]:
        """The guide was closed or finished: it does not open by itself again."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            repo.set_setting(conn, FIRST_START_KEY, "1")
            conn.commit()
        finally:
            conn.close()
        return {"ok": True}

    @app.get("/api/discord-bot")
    def api_discord_bot() -> dict[str, Any]:
        from secretary.bot import process as bot_process

        from secretary import secret_store

        st = bot_process.status(settings)
        st["token"] = secret_store.describe(settings, "discord_bot_token")
        st["autostart"] = None if sandbox_public else bot_process.autostart_on()
        if sandbox_public:
            st.update(can_start=False, log=None)
        return st

    def _mail_account() -> dict[str, Any]:
        from secretary import secret_store

        pw = secret_store.describe(settings, "gmail_app_password")
        return {"address": settings.gmail_address.strip(), "configured": bool(settings.gmail_configured),
                "password": pw, "saved_here": secret_store.describe(settings, "gmail_address")["source"] == "app",
                "more": secret_store.more_account_addresses(settings),
                "max_more": secret_store.MAX_MORE_ACCOUNTS, "guide_url": GMAIL_APP_PASSWORD_URL}

    @app.get("/api/mail-account")
    def api_mail_account() -> dict[str, Any]:
        """The Gmail that PolyU Outlook forwards to: its address and whether an app password is saved (never the
        password or any part of it)."""
        if sandbox_public:
            return {"address": "", "configured": False, "password": {"set": False}, "saved_here": False,
                    "guide_url": GMAIL_APP_PASSWORD_URL}
        return _mail_account()

    @app.post("/api/mail-account/test", dependencies=[Depends(guard_mutation)])
    async def api_mail_account_test(body: MailAccountPayload) -> dict[str, Any]:
        """Sign in to Gmail read-only with what is typed (or what is saved), open All Mail, sign out."""
        _no_my_data_in_sandbox()
        from secretary import secret_store
        from secretary.collectors import gmail
        from secretary.safety import egress

        try:
            address = secret_store.check("gmail_address", body.address) if (body.address or "").strip() \
                else settings.gmail_address.strip()
            password = secret_store.check("gmail_app_password", body.app_password) \
                if (body.app_password or "").strip() else settings.gmail_app_password
        except secret_store.SecretError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if not address or not password:
            raise HTTPException(status_code=400, detail="Type the Gmail address and the app password first.")
        trial = settings.model_copy(update={"gmail_address": address, "gmail_app_password": password})
        egress.refresh_accounts(trial)  # this one sign-in to Gmail is expected
        try:
            ok, msg = await asyncio.to_thread(gmail.test_login, address, password)
        finally:
            egress.refresh_accounts(settings)
        return {"ok": ok, "message": msg}

    @app.post("/api/mail-account/more", dependencies=[Depends(guard_mutation)])
    async def api_mail_account_more(body: MailAccountPayload) -> dict[str, Any]:
        """Add (or remove) another Gmail to read. Confirmed on the page first; sealed like the first one."""
        _no_my_data_in_sandbox()
        from secretary import secret_store

        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm the change first.")
        try:
            if body.remove:
                gone = secret_store.remove_more_account(settings, body.address or "", now=_now())
                msg = "Removed that mail account." if gone else "That mail account was not in the list."
            else:
                secret_store.add_more_account(settings, body.address or "", body.app_password or "", now=_now())
                msg = "Added. The next collect reads this Gmail too."
        except secret_store.SecretError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        conn = connect(db_path)
        try:
            repo.audit(conn, "owner", "secret_changed", {"name": "more_mail_account", "cleared": bool(body.remove)},
                       now=_now())
        finally:
            conn.close()
        return {"ok": True, "message": msg, **_mail_account()}

    @app.post("/api/mail-account", dependencies=[Depends(guard_mutation)])
    async def api_mail_account_save(body: MailAccountPayload) -> dict[str, Any]:
        """Save (or remove) the Gmail account pasted in Settings. Confirmed on the page first; sealed with Windows;
        the app password is never sent back, logged or audited."""
        _no_my_data_in_sandbox()
        from secretary import secret_store
        from secretary.safety import egress

        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm the change first.")
        try:
            if body.remove:
                secret_store.clear(settings, "gmail_app_password")
                secret_store.clear(settings, "gmail_address")
                msg = "Removed the saved mail account. Mail is not collected until you add one again."
                if settings.gmail_configured:
                    msg = "Removed the saved mail account. The one in .env is used now."
            else:
                values = {"gmail_address": body.address or ""}
                if (body.app_password or "").strip() or not settings.gmail_app_password:
                    values["gmail_app_password"] = body.app_password or ""
                secret_store.save_many(settings, values, now=_now())
                sealed = secret_store.describe(settings, "gmail_app_password")["protection"] == "windows"
                msg = ("Saved. The app password is sealed with Windows so only your account on this PC can read it."
                       if sealed else "Saved in a file only your account can read (Windows sealing is not available "
                       "here).") + " The next collect reads your mail."
        except secret_store.SecretError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        egress.refresh_accounts(settings)
        conn = connect(db_path)
        try:
            repo.audit(conn, "owner", "secret_changed", {"name": "mail_account", "cleared": bool(body.remove)},
                       now=_now())
        finally:
            conn.close()
        return {"ok": True, "message": msg, **_mail_account()}

    @app.post("/api/discord-bot/token", dependencies=[Depends(guard_mutation)])
    async def api_discord_bot_token(body: SecretPayload) -> dict[str, Any]:
        """Save or clear the bot token pasted in Settings. The page asks the owner to confirm first; the value is
        never sent back, logged or written to the audit, only "set" and where it is kept."""
        _no_my_data_in_sandbox()
        from secretary import secret_store
        from secretary.bot import process as bot_process

        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm the change first.")
        try:
            if body.clear:
                info = secret_store.clear(settings, "discord_bot_token")
                msg = "Removed the saved bot token." + (" The token in .env is used now." if info["set"] else "")
            else:
                info = secret_store.save(settings, "discord_bot_token", body.value or "", now=_now())
                msg = ("Saved. It is sealed with Windows so only your account on this PC can read it."
                       if info["protection"] == "windows" else
                       "Saved in a file only your account can read (Windows sealing is not available here).")
        except secret_store.SecretError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        conn = connect(db_path)
        try:
            repo.audit(conn, "owner", "secret_changed", {"name": "discord_bot_token", "cleared": bool(body.clear)},
                       now=_now())
        finally:
            conn.close()
        from secretary.safety import egress

        egress.refresh_accounts(settings)
        if bot_process.status(settings)["running"]:
            msg += " Stop and start the bot to use it."
        return {"ok": True, "message": msg, "token": info}

    @app.post("/api/background", dependencies=[Depends(guard_mutation)])
    async def api_background(body: dict[str, Any]) -> dict[str, Any]:
        """The background switch: on = start now and at every Windows sign-in; off = stop now and stay off."""
        _no_my_data_in_sandbox()
        from secretary.bot import process as bot_process

        on = body.get("on")
        if not isinstance(on, bool):
            raise HTTPException(status_code=400, detail="Send on: true or false.")
        if on and (need := bot_process.missing(settings)):
            raise HTTPException(status_code=409, detail="Add " + ", ".join(need) + " first.")
        code, msg = await asyncio.to_thread(bot_process.set_autostart, on)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        running = (await asyncio.to_thread(bot_process.status, settings))["running"]
        if on and not running:
            _code, more = await asyncio.to_thread(bot_process.start, settings)
            msg += " " + more
        elif not on and running:
            _code, more = await asyncio.to_thread(bot_process.stop, settings)
            msg += " " + more
        return {"ok": True, "on": on, "message": msg}

    @app.post("/api/discord-bot/start", dependencies=[Depends(guard_mutation)])
    async def api_discord_bot_start() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.bot import process as bot_process

        code, msg = await asyncio.to_thread(bot_process.start, settings)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.post("/api/discord-bot/stop", dependencies=[Depends(guard_mutation)])
    async def api_discord_bot_stop() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.bot import process as bot_process

        code, msg = await asyncio.to_thread(bot_process.stop, settings)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.post("/api/model-server/restart", dependencies=[Depends(guard_mutation)])
    async def api_model_server_restart() -> dict[str, Any]:
        """Restart after a crash: stop what is left of the server started here, start it again the same way."""
        _no_my_data_in_sandbox()
        from secretary.llm import server as model_server

        code, msg = await asyncio.to_thread(model_server.restart, settings)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        llm_obj = getattr(chat_service, "llm", None)
        if hasattr(llm_obj, "mark_online"):
            llm_obj.mark_online()
        return {"ok": True, "message": msg}

    @app.post("/api/model-server/stop", dependencies=[Depends(guard_mutation)])
    async def api_model_server_stop() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.llm import server as model_server

        from secretary.llm import on_demand

        on_demand.set_owner_off(settings, True)
        if await asyncio.to_thread(on_demand.stop, settings):
            return {"ok": True, "message": "Turned off. Chat will not load it again until you turn it on."}
        code, msg = await asyncio.to_thread(model_server.stop, settings)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    # ---- the sign-in card in Ask: bring the sign-in page up in Agent Chrome (the owner signs in by hand) ----
    @app.post("/api/signin/{sid}/open", dependencies=[Depends(guard_mutation)])
    async def api_signin_open(sid: str) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        if not re.fullmatch(r"[0-9a-f]{12}", sid or ""):
            raise HTTPException(status_code=404, detail="No such sign-in card.")
        res = await asyncio.to_thread(chat_service.open_signin, sid)
        if not res.get("ok"):
            raise HTTPException(status_code=409, detail=str(res.get("message") or "Not done."))
        return res

    # ---- the screen-reading helper (vision model) the browser agent asks when page text is not enough ----
    @app.get("/api/vision-server")
    def api_vision_server() -> dict[str, Any]:
        from secretary.llm import server as model_server

        st = model_server.vision_status(settings)
        if sandbox_public:
            st.update(can_start=False)
        return st

    @app.post("/api/vision-server/start", dependencies=[Depends(guard_mutation)])
    async def api_vision_server_start() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.llm import server as model_server

        code, msg = await asyncio.to_thread(model_server.start_vision, settings)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.post("/api/vision-server/stop", dependencies=[Depends(guard_mutation)])
    async def api_vision_server_stop() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.llm import server as model_server

        code, msg = await asyncio.to_thread(model_server.stop_vision, settings)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    # ---- the Agent Chrome (Settings -> Agent Chrome): status, Start, Close and restart, sign-in per site ----
    def _tcp_up(host: str, port: int) -> bool:
        import socket

        try:
            with socket.create_connection((host, port), timeout=1.0):
                return True
        except OSError:
            return False

    @app.get("/api/agent-chrome")
    async def api_agent_chrome() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary import chrome_launcher
        from secretary.collectors import cdp

        st = await asyncio.to_thread(chrome_launcher.status, settings, tcp_probe=_tcp_up)
        conn = connect(db_path)
        try:
            sites = repo.list_sites(conn)
        finally:
            conn.close()
        tabs: list[dict[str, str]] = []
        if st["running"]:
            hosts = [h for x in sites if x.enabled for h in (*x.allowed_hosts, *x.signin_hosts)]
            try:  # each matching tab's page is read (never clicked) to tell a sign-in page from a signed-in one
                tabs = await asyncio.to_thread(cdp.tabs_with_pages, settings.chrome_cdp_url, hosts)
            except Exception:  # noqa: BLE001 - fall back to addresses and titles only
                try:
                    tabs = cdp.open_tabs(settings.chrome_cdp_url)
                except cdp.CDPConnectionError:
                    tabs = []
        st["tabs"] = len(tabs)
        st["sites"] = cdp.site_signin_states(sites, tabs)
        return st

    @app.post("/api/agent-chrome/start", dependencies=[Depends(guard_mutation)])
    async def api_agent_chrome_start() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary import chrome_launcher

        code, msg = await asyncio.to_thread(chrome_launcher.launch, settings, tcp_probe=_tcp_up)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.post("/api/agent-chrome/restart", dependencies=[Depends(guard_mutation)])
    async def api_agent_chrome_restart(body: ConfirmPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        if body.confirm is not True:
            raise HTTPException(status_code=400, detail="Confirm first: this closes every Agent Chrome window.")
        from secretary import chrome_launcher

        code, msg = await asyncio.to_thread(chrome_launcher.restart, settings, tcp_probe=_tcp_up)
        if code:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.post("/api/agent-chrome/open-site", dependencies=[Depends(guard_mutation)])
    async def api_agent_chrome_open_site(body: OpenSitePayload) -> dict[str, Any]:
        """Open one of your sites' start page in Agent Chrome so you can sign in there yourself."""
        _no_my_data_in_sandbox()
        from secretary.collectors import cdp

        conn = connect(db_path)
        try:
            site = next((x for x in repo.list_sites(conn) if x.name == body.name and x.enabled), None)
        finally:
            conn.close()
        if site is None:
            raise HTTPException(status_code=404, detail="No such site.")
        try:
            await asyncio.to_thread(cdp.open_new_tab, settings.chrome_cdp_url, site.start_url)
        except cdp.CDPConnectionError:
            raise HTTPException(status_code=409, detail="Agent Chrome is not open. Press Start first.") from None
        return {"ok": True, "message": f"Opened {site.name} in Agent Chrome. Sign in there yourself; "
                                       "I never type passwords."}

    @app.get("/api/portal-pages")
    def api_portal_pages() -> dict[str, Any]:
        """Test copies of portal pages saved on this PC (data/portal_pages, git-ignored) and their checks."""
        _no_my_data_in_sandbox()
        from secretary.collectors.portal import fixtures

        pages = []
        for d in fixtures.saved_pages():
            try:
                rep = fixtures.check_capture(d)
            except Exception as exc:  # noqa: BLE001 - a damaged folder is listed, not fatal
                pages.append({"name": d.name, "problems": [f"could not read it ({type(exc).__name__})"]})
                continue
            pages.append({"name": rep["name"], "url": rep["url"], "controls": len(rep["controls"]),
                          "reads": sorted(rep["extracted"]), "problems": rep["problems"]})
        return {"pages": pages}

    @app.post("/api/portal-pages/capture", dependencies=[Depends(guard_mutation)])
    async def api_portal_pages_capture(body: dict[str, Any]) -> dict[str, Any]:
        """Save a redacted copy of the Agent Chrome tab that is on one of your sites. Read only."""
        _no_my_data_in_sandbox()
        from secretary.collectors.portal import fixtures

        try:
            out = await asyncio.to_thread(
                fixtures.capture_open_tab, settings, name=str(body.get("name") or ""),
                redact=str(body.get("redact") or ""), scramble_numbers=body.get("scramble") is True)
        except fixtures.CaptureError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        rep = out["report"]
        return {"ok": True, "name": out["name"], "url": out["meta"]["url"], "redactions": out["meta"]["redactions"],
                "controls": len(rep["controls"]), "reads": sorted(rep["extracted"]), "problems": rep["problems"],
                "message": f"Saved {out['meta']['url']} as {out['name']}."}

    @app.delete("/api/portal-pages/{name}", dependencies=[Depends(guard_action)])
    def api_portal_pages_delete(name: str) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary.collectors.portal import fixtures

        try:
            gone = fixtures.delete_capture(name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if not gone:
            raise HTTPException(status_code=404, detail="No saved page with that name.")
        return {"ok": True}

    collect_state: dict[str, Any] = {"running": False, "message": "", "finished": None}

    def _collect_message(stats: dict[str, Any]) -> str:
        parts = [f"Read {int(stats.get('pages', 0))} messages and pages ({int(stats.get('new', 0))} new); "
                 f"found {int(stats.get('items', 0))} deadlines and events."]
        if stats.get("needs_login"):
            names = stats.get("site_names") or {}
            parts.append("Sign in needed: " + ", ".join(str(names.get(x, x)) for x in stats["needs_login"])[:200] +
                         " (Settings -> Agent Chrome).")
        if stats.get("chrome_closed"):
            parts.append("Agent Chrome was closed, so your sites were skipped (Settings -> Agent Chrome).")
        if int(stats.get("waiting", 0)):
            parts.append(f"{int(stats['waiting'])} waiting: they are read the next time the AI is on.")
        if int(stats.get("errors", 0)):
            parts.append(f"{int(stats['errors'])} could not be read.")
        return " ".join(parts)

    @app.post("/api/collect", dependencies=[Depends(guard_mutation)])
    async def api_collect() -> dict[str, Any]:
        """Collect now: read new mail (read-only) and your sites, the same run the bot does on its timer."""
        _no_my_data_in_sandbox()
        if collect_state["running"]:
            return {"ok": True, "running": True, "message": "Already collecting. This page updates when it is done."}
        model = llm
        if model is None:
            from secretary.llm.factory import make_llm

            model = make_llm(settings)
        collect_state.update(running=True, message="Collecting…")

        def work() -> None:
            from secretary.llm import on_demand
            from secretary.pipeline.collect import collect_all, read_waiting

            try:
                down = on_demand.available(settings) and not server_status(settings.llm_base_url).get("up")
                stats = collect_all(settings, model, now=_now(), live=True, **({"defer_ai": True} if down else {})) or {}
                if down and stats.get("waiting"):
                    collect_state["message"] = (f"{int(stats['waiting'])} waiting to be read. Loading the AI first, "
                                                "which can take about 4 minutes…")
                    if on_demand.wake_for_chat(settings) and on_demand.wait_ready(settings):
                        if hasattr(model, "mark_online"):
                            model.mark_online()
                        read = read_waiting(settings, model, now=_now()) or {}
                        stats.update({k: v for k, v in read.items() if k not in ("pages", "new")}, waiting=0)
                collect_state["message"] = _collect_message(stats)
            except Exception as exc:  # noqa: BLE001 - type only: a message may hold private text
                collect_state["message"] = f"Collect stopped ({type(exc).__name__}). Check Settings -> Model and Mail account."
            finally:
                collect_state.update(running=False, finished=_now().isoformat(timespec="seconds"))

        asyncio.get_running_loop().run_in_executor(None, work)
        return {"ok": True, "running": True, "message": "Collecting new mail and your sites. This can take a minute."}

    @app.get("/api/collect")
    def api_collect_status() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        return {"running": bool(collect_state["running"]), "message": str(collect_state["message"]),
                "finished": collect_state["finished"]}

    transcribe_state: dict[str, Any] = {"running": False, "message": ""}

    @app.post("/api/transcribe", dependencies=[Depends(guard_mutation)])
    async def api_transcribe(body: dict[str, Any]) -> dict[str, Any]:
        """Transcribe new lecture recordings in the notes folder, on this PC (it can take minutes)."""
        _no_my_data_in_sandbox()
        from secretary import transcribe

        if transcribe_state["running"]:
            return {"ok": True, "running": True, "message": "Already transcribing. Check back in a few minutes."}
        lang = str(body.get("language") or "").strip().lower() or None
        if lang is not None and lang not in ("yue", "zh", "en", "ja"):
            raise HTTPException(status_code=400, detail="Language is yue, zh, en, ja or empty (detect).")
        transcribe_state.update(running=True, message="Transcribing…")

        def work() -> None:
            try:
                code, msg = transcribe.run_for_settings(settings, language=lang, force=body.get("force") is True)
                transcribe_state["message"] = msg
            except Exception as exc:  # noqa: BLE001 - a broken file must not leave it "running" for ever
                transcribe_state["message"] = f"Transcribing stopped ({type(exc).__name__})."
            finally:
                transcribe_state["running"] = False

        asyncio.get_running_loop().run_in_executor(None, work)
        return {"ok": True, "running": True, "message": "Transcribing started. This can take a few minutes."}

    @app.get("/api/transcribe")
    def api_transcribe_status() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        return {"running": bool(transcribe_state["running"]), "message": str(transcribe_state["message"])}

    @app.get("/api/it-sheet")
    def api_it_sheet() -> HTMLResponse:
        """The security page for university IT, as a plain printable page (docs/LOYAL_UPGRADES_SPEC.md A2)."""
        _no_privacy_in_sandbox()
        from secretary import it_sheet

        conn = connect(db_path)
        try:
            return HTMLResponse(it_sheet.render_html(it_sheet.build_it_sheet(conn, settings, now=_now())))
        finally:
            conn.close()

    @app.post("/api/privacy-report/selftest", dependencies=[Depends(guard_mutation)])
    def api_privacy_selftest(body: ConfirmPayload) -> dict[str, Any]:
        """Run the offline self-test on a TEMPORARY copy of simulated data (never your real database)."""
        _no_privacy_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first: the self-test runs on simulated data.")
        return privacy_report.run_selftest(settings, now=_now())

    @app.get("/api/discord-detail")
    def api_discord_detail() -> dict[str, Any]:
        _no_privacy_in_sandbox()
        conn = connect(db_path)
        try:
            return {"level": messages.detail_level(conn, settings), "configured": bool(settings.discord_bot_token)}
        finally:
            conn.close()

    @app.post("/api/discord-detail", dependencies=[Depends(guard_mutation)])
    def api_discord_detail_set(body: DiscordDetailPayload) -> dict[str, Any]:
        _no_privacy_in_sandbox()
        conn = connect(db_path)
        try:
            text = commands.cmd_discord_detail(conn, body.level, now=_now())
            return {"ok": True, "level": body.level, "message": text}
        finally:
            conn.close()

    def _export_inputs(body: "ExportPayload") -> tuple[list[str], str | None]:
        try:
            chosen = mydata.resolve_categories(body.categories)
            return chosen, (mydata.check_password(body.password) if body.encrypt else None)
        except mydata.ExportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/my-data/export/preview", dependencies=[Depends(guard_mutation)])
    def api_my_data_export_preview(body: ExportPayload) -> dict[str, Any]:
        """What the file would hold (counts per table, whether personal details are in it) before it is made.
        Makes no file; the password is not needed here."""
        _no_my_data_in_sandbox()
        try:
            chosen = mydata.resolve_categories(body.categories)
        except mydata.ExportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        vault = chat_service.open_vault()
        conn = connect(db_path)
        try:
            data = mydata.build_export(conn, settings, vault, now=_now(), categories=chosen)
            manifest = mydata.export_manifest(data)
            manifest["vault_closed"] = "finance_vault" in chosen and vault is None
            return manifest
        finally:
            conn.close()
            if vault is not None:
                vault.close()
    # ---------------- Discord pairing (secretary/bot/pairing.py) ----------------
    def _pairing_store():
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Pairing is off in the public sandbox.")
        from secretary.bot.pairing import PairingStore
        return PairingStore(Path(db_path).parent)

    @app.get("/api/pairing")
    def api_pairing() -> dict[str, Any]:
        """Who can talk to the bot: the .env owner, approved accounts and codes waiting (never the codes)."""
        store = _pairing_store()
        locked = store.locked_until()
        return {"env_owner": bool(settings.discord_owner_id),
                "approved": [{"user_id": str(a.user_id), "name": a.name, "approved_at": a.approved_at,
                              "last_seen": a.last_seen} for a in store.list_approved()],
                "pending": [{"user_id": str(x.user_id), "name": x.name, "created_at": x.created_at,
                             "expires_at": x.expires_at} for x in store.list_pending()],
                "locked_until": locked.isoformat(timespec="minutes") if locked else None}

    @app.post("/api/pairing/approve", dependencies=[Depends(guard_mutation)])
    def api_pairing_approve(body: PairingApprovePayload) -> dict[str, Any]:
        """Approve a Discord account by the code the bot sent it. Only this PC can approve."""
        store = _pairing_store()
        got = store.approve(body.code)
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "pairing_approve", now=_now())
            repo.audit(conn, "owner", "pairing_approve" if got else "pairing_approve_failed",
                       {"user_id": str(got.user_id)} if got else {}, now=_now())
        finally:
            conn.close()
        if got is None:
            return {"ok": False, "message": "That code is wrong, expired, or approval is locked for a while after "
                                            "too many wrong codes. Nothing changed."}
        return {"ok": True, "message": f"Approved {got.name or 'that account'}. It can now use the bot."}

    @app.post("/api/pairing/revoke", dependencies=[Depends(guard_mutation)])
    def api_pairing_revoke(body: PairingRevokePayload) -> dict[str, Any]:
        store = _pairing_store()
        removed = store.revoke(body.user_id)
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "pairing_revoke", now=_now())
            repo.audit(conn, "owner", "pairing_revoke", {"user_id": str(body.user_id)}, now=_now())
        finally:
            conn.close()
        return {"ok": True, "removed": removed,
                "message": "Removed. That account can no longer use the bot." if removed else "That account was not approved."}

    # ---------------- Sites (docs/PORTAL_READER_SPEC.md section 3) ----------------
    def _no_sites_in_sandbox() -> None:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Sites are off in the public sandbox.")

    @app.get("/api/sites")
    def api_sites() -> dict[str, Any]:
        """The sites the reader opens, with last run and status, plus presets (suggestions only)."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            repo.ensure_default_sites(conn, now=_now())
            return {"sites": [s.as_dict() for s in repo.list_sites(conn)], "presets": site_profiles.presets(),
                    "kinds": list(site_profiles.KINDS)}
        finally:
            conn.close()

    @app.post("/api/sites", dependencies=[Depends(guard_mutation)])
    def api_site_add(body: SiteAddPayload) -> dict[str, Any]:
        """Add a site. Local config (T1): no approval card. Nothing is opened until the next collect, and
        the reader only ever reads (no sign-in, no typing, no submitting)."""
        _no_sites_in_sandbox()
        name, url, kind = body.name, body.start_url, body.kind or None
        hosts, signin = list(body.allowed_hosts or []), []
        if body.preset:
            p = site_profiles.preset(body.preset)
            if p is None:
                raise HTTPException(status_code=400, detail="Unknown preset.")
            url, kind, name = url or p["start_url"], kind or p["kind"], name or p["label"]
            hosts += list(p.get("allowed_hosts") or ())
            signin = list(p.get("signin_hosts") or ())
        conn = connect(db_path)
        try:
            repo.ensure_default_sites(conn, now=_now())
            try:
                site = site_profiles.new_site(name=name, start_url=url, kind=kind, allowed_hosts=hosts,
                                              signin_hosts=signin)
                site_id = repo.add_site(conn, site, now=_now())
            except site_profiles.SiteError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            requestlog.log(conn, "dashboard", "", "site_add", now=_now())
            repo.audit(conn, "owner", "site_add", {"site_id": site_id, "kind": site.kind, "host": site.host}, now=_now())
            undo_id = undo.record_site_add(conn, site_id, now=_now())
            return {"ok": True, "site": repo.get_site(conn, site_id).as_dict(), "undo_id": undo_id,
                    "message": f"Added. {site.name} is read on the next collect. You can undo this in What I did."}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}/enabled", dependencies=[Depends(guard_mutation)])
    def api_site_enabled(site_id: int, body: SiteEnabledPayload) -> dict[str, Any]:
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            site = repo.get_site(conn, site_id)
            if site is None:
                raise HTTPException(status_code=404, detail=f"No site #{site_id}.")
            changed = repo.set_site_enabled(conn, site_id, body.enabled)
            if changed:
                requestlog.log(conn, "dashboard", "", "site_enabled", now=_now())
                repo.audit(conn, "owner", "site_enabled", {"site_id": site_id, "enabled": body.enabled}, now=_now())
            word = "on" if body.enabled else "off"
            return {"ok": True, "changed": changed, "site": repo.get_site(conn, site_id).as_dict(),
                    "message": f"{site.name} is {word}." if changed else f"{site.name} was already {word}."}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}", dependencies=[Depends(guard_mutation)])
    async def api_site_edit(site_id: int, body: SiteEditPayload) -> dict[str, Any]:
        """Edit form for one site. No new host: applied now (undoable). A new host (allowed or sign-in): the
        same signed T2 card as chat, confirmed through /api/approvals/confirm; nothing changes before that."""
        _no_sites_in_sandbox()
        changes = body.model_dump(exclude_none=True)
        conn = connect(db_path)
        try:
            site = repo.get_site(conn, site_id)
            if site is None:
                raise HTTPException(status_code=404, detail=f"No site #{site_id}.")
            try:
                plan = site_admin.plan_edit(conn, site, changes)
            except site_profiles.SiteError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if not plan.changed:
                return {"ok": True, "changed": False, "site": site.as_dict(), "message": "Nothing to change."}
            if not plan.new_hosts:
                requestlog.log(conn, "dashboard", "", "site_edit", now=_now())
                out = site_admin.apply_edit(conn, plan.arguments(), now=_now(), via="dashboard")
                return {**out, "changed": out.get("ok", False), "site": repo.get_site(conn, site_id).as_dict()}
            diff = site_admin.describe_edit(plan)
        finally:
            conn.close()
        proposal = approval_broker.propose(action_type="edit_site", target=f"site:{site_id}",
                                           arguments=plan.arguments(), diff_summary=diff)
        preview = await chat_service.preview_t2(proposal.action_type, proposal.target, proposal.arguments)
        return {"ok": True, "changed": False, "message": "New hosts need your approval.",
                "approval": {"tier": "T2", "preview": preview, "token_id": proposal.token_id,
                             "signature": proposal.signature, "action_type": proposal.action_type,
                             "target": proposal.target, "arguments": proposal.arguments,
                             "diff_summary": proposal.diff_summary, "expires_at": proposal.expires_at,
                             "require_diff_ack": proposal.require_diff_ack}}

    # ---------------- Teach mode: recipes (docs/PORTAL_READER_SPEC.md section 6) ----------------
    def _site_or_404(conn: Any, site_id: int) -> Any:
        site = repo.get_site(conn, site_id)
        if site is None:
            raise HTTPException(status_code=404, detail=f"No site #{site_id}.")
        return site

    def _teach_key() -> str:
        return str(chat_service.db_path)  # the same key chat uses, so either can finish a recording

    @app.get("/api/sites/{site_id}/recipe")
    def api_site_recipe(site_id: int) -> dict[str, Any]:
        """The taught steps, as stored and checked (read only). Never anything typed: recipes hold none."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            site = _site_or_404(conn, site_id)
            steps: list[dict[str, Any]] = []
            valid = True
            if site.recipe:
                try:
                    parsed = recipe_teach.parse_recipe(site.recipe, allowed_hosts=site.allowed_hosts)
                    steps = list(parsed["steps"]) if parsed else []
                except recipe_teach.RecipeError:
                    valid = False
            staged = recipe_admin.pending_repair(conn, site)
            repair = None
            if staged is not None:
                repair = {"lines": recipe_admin.describe_repair(site, staged), "created_at": staged.get("created_at"),
                          "steps": recipe_admin.step_lines(staged["recipe"].get("steps") or [])}
            versions = [{"saved_at": h.get("saved_at"), "reason": h.get("reason"),
                         "steps": len((h.get("recipe") or {}).get("steps") or [])}
                        for h in recipe_admin.history(conn, site_id)]
            return {"site_id": site_id, "has_recipe": bool(site.recipe), "valid": valid, "steps": steps,
                    "lines": recipe_admin.step_lines(steps), "message": recipe_admin.describe_recipe(site),
                    "teaching": recipe_teach.teaching(_teach_key(), site_id) is not None,
                    "repair": repair, "history": versions}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}/teach", dependencies=[Depends(guard_mutation)])
    async def api_site_teach(site_id: int, body: TeachPayload) -> dict[str, Any]:
        """Start or cancel recording the owner's own clicks, or finish and save them. Saving with no new host is
        applied now (T1, local config); a step that adds a host gets the same signed T2 card as adding hosts to
        a site, and nothing is stored before it is confirmed."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            site = _site_or_404(conn, site_id)
            if body.action == "start":
                try:
                    text = recipe_admin.teach_start(conn, site, db_key=_teach_key(), cdp_url=settings.chrome_cdp_url,
                                                    now=_now())
                except site_profiles.SiteError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                requestlog.log(conn, "dashboard", "", "teach_start", now=_now())
                started = recipe_teach.teaching(_teach_key(), site_id) is not None
                return {"ok": started, "teaching": started, "message": text}
            if body.action == "cancel":
                text = recipe_admin.teach_cancel(conn, site, db_key=_teach_key(), now=_now())
                return {"ok": True, "teaching": False, "message": text}
            try:
                plan = recipe_admin.plan_save(conn, site, db_key=_teach_key(), keep=body.keep, now=_now(),
                                              extra_danger=danger_words_from(settings.portal_danger_words))
            except site_profiles.SiteError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            diff = recipe_admin.describe_save(site, plan)
            if not plan.new_hosts:
                requestlog.log(conn, "dashboard", "", "recipe_save", now=_now())
                out = recipe_admin.apply_save(conn, plan.arguments(), now=_now(), via="dashboard")
                if out.get("ok"):
                    recipe_teach.drop_finished(_teach_key(), site_id)
                return {**out, "saved": out.get("ok", False), "summary": diff, "refused": plan.refused,
                        "site": repo.get_site(conn, site_id).as_dict()}
        finally:
            conn.close()
        proposal = approval_broker.propose(action_type="save_recipe", target=plan.target,
                                           arguments=plan.arguments(), diff_summary=diff)
        preview = await chat_service.preview_t2(proposal.action_type, proposal.target, proposal.arguments)
        return {"ok": True, "saved": False, "summary": diff, "refused": plan.refused,
                "message": "These steps open new hosts: they need your approval.",
                "approval": {"tier": "T2", "preview": preview, "token_id": proposal.token_id,
                             "signature": proposal.signature, "action_type": proposal.action_type,
                             "target": proposal.target, "arguments": proposal.arguments,
                             "diff_summary": proposal.diff_summary, "expires_at": proposal.expires_at,
                             "require_diff_ack": proposal.require_diff_ack}}

    @app.post("/api/sites/{site_id}/recipe/repair", dependencies=[Depends(guard_mutation)])
    def api_site_recipe_repair(site_id: int, body: RepairPayload) -> dict[str, Any]:
        """Approve or reject a staged repair of the taught steps (found by code after the site moved a link).
        It never adds a host; until the owner approves, the old steps stay stored."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            _site_or_404(conn, site_id)
            requestlog.log(conn, "dashboard", "", f"recipe_repair_{body.action}", now=_now())
            fn = recipe_admin.apply_repair if body.action == "approve" else recipe_admin.reject_repair
            out = fn(conn, site_id, now=_now(), via="dashboard")
            return {**out, "site": repo.get_site(conn, site_id).as_dict()}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}/recipe/rollback", dependencies=[Depends(guard_mutation)])
    def api_site_recipe_rollback(site_id: int) -> dict[str, Any]:
        """Put back the version of the taught steps saved before the last change."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            _site_or_404(conn, site_id)
            requestlog.log(conn, "dashboard", "", "recipe_rollback", now=_now())
            out = recipe_admin.rollback(conn, site_id, now=_now(), via="dashboard")
            return {**out, "site": repo.get_site(conn, site_id).as_dict()}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}/recipe/delete", dependencies=[Depends(guard_mutation)])
    def api_site_recipe_delete(site_id: int) -> dict[str, Any]:
        """Delete the taught steps (the dashboard asks the owner to confirm first). The site and its hosts stay."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            site = _site_or_404(conn, site_id)
            requestlog.log(conn, "dashboard", "", "recipe_delete", now=_now())
            out = recipe_admin.apply_delete(conn, recipe_admin.delete_arguments(site), now=_now(), via="dashboard")
            return {**out, "site": repo.get_site(conn, site_id).as_dict()}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}/recipe/replay", dependencies=[Depends(guard_mutation)])
    def api_site_recipe_replay(site_id: int) -> dict[str, Any]:
        """Replay the taught steps now in the agent Chrome, read only, within the site's budget. Stores nothing."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            site = _site_or_404(conn, site_id)
            requestlog.log(conn, "dashboard", "", "recipe_replay", now=_now())
            return recipe_admin.replay(conn, site, cdp_url=settings.chrome_cdp_url, now=_now(),
                                       extra_danger=danger_words_from(settings.portal_danger_words))
        finally:
            conn.close()

    @app.get("/api/grades")
    def api_grades() -> dict[str, Any]:
        """Grades the Canvas reader stored (read-only). Text from the site: the UI shows it as text only."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            names = {s.id: s.name for s in repo.list_sites(conn)}
            rows = [{"site": names.get(r["site_id"], f"site #{r['site_id']}"), "course": r["course_name"],
                     "title": r["title"], "score": r["score"], "points_possible": r["points_possible"],
                     "grade": r["grade"], "graded_at": r["graded_at"], "is_total": not r["assignment_id"],
                     "fetched_at": r["fetched_at"]} for r in repo.list_grades(conn)]
            return {"grades": rows}
        finally:
            conn.close()

    @app.post("/api/my-data/export", dependencies=[Depends(guard_mutation)])
    def api_my_data_export(body: ExportPayload) -> Response:
        """One file with what you chose from both databases. The file holds your personal details in the clear
        unless you lock it with a password (the default in the page), so it needs an explicit confirm; the
        action row keeps counts only."""
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first: the file holds your personal details.")
        chosen, password = _export_inputs(body)
        now = _now()
        vault = chat_service.open_vault()
        conn = connect(db_path)
        try:
            data = mydata.build_export(conn, settings, vault, now=now, categories=chosen)
            payload, filename, media = mydata.make_export_file(data, now=now, password=password)
            mydata.record_export(conn, size=len(payload), zipped=filename.endswith(".zip"),
                                 counts=mydata.export_row_counts(data), now=now,
                                 encrypted=password is not None, categories=chosen)
        finally:
            conn.close()
            if vault is not None:
                vault.close()
        return Response(content=payload, media_type=media, headers={
            "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})

    # ---- restore from an export file (docs/PRIVACY_PROOF_SPEC.md C2). The file is the raw request body
    # (application/octet-stream; no multipart parser is needed). Two steps: preview signs the file's sha256 into
    # a single-use token, restore needs that token and the same bytes again.
    def _restore_password(request: Request) -> str | None:
        """The password for a protected file, as base64 of its UTF-8 text in a header (a header holds only latin-1,
        and it stays out of every URL and JSON body). Used for this request only."""
        raw = request.headers.get("x-export-password-b64")
        if not raw:
            return None
        try:
            return base64.b64decode(raw, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise HTTPException(status_code=400, detail="The password could not be read.") from exc

    async def _restore_body(request: Request) -> bytes:
        _no_my_data_in_sandbox()
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > mydata.RESTORE_MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail="That file is larger than 200 MB.")
        data = await request.body()
        if len(data) > mydata.RESTORE_MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail="That file is larger than 200 MB.")
        if not data:
            raise HTTPException(status_code=400, detail="The file is empty.")
        return data

    @app.post("/api/my-data/restore/preview", dependencies=[Depends(guard_upload)])
    async def api_my_data_restore_preview(request: Request) -> dict[str, Any]:
        data = await _restore_body(request)
        password = _restore_password(request)

        def work() -> dict[str, Any]:
            vault = chat_service.open_vault()
            conn = connect(db_path)
            try:
                try:
                    plan = mydata.plan_restore(conn, data, vault=vault, password=password)
                except mydata.RestoreError as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                proposal = approval_broker.propose(
                    action_type="restore_my_data", target=plan.sha256, arguments={"sha256": plan.sha256},
                    diff_summary=f"Restore from a file: {plan.counts_line()}")
                return {"ok": True, "plan": plan.as_dict(), "token_id": proposal.token_id,
                        "signature": proposal.signature, "expires_at": proposal.expires_at,
                        "preview": outbound_preview.preview("restore_my_data", proposal.arguments, settings)}
            finally:
                conn.close()
                if vault is not None:
                    vault.close()
        return await asyncio.to_thread(work)

    @app.post("/api/my-data/restore", dependencies=[Depends(guard_upload)])
    async def api_my_data_restore(request: Request) -> dict[str, Any]:
        data = await _restore_body(request)
        password = _restore_password(request)
        sha = hashlib.sha256(data).hexdigest()
        try:
            approval_broker.verify_and_consume(
                token_id=request.headers.get("x-restore-token-id", ""),
                signature=request.headers.get("x-restore-signature", ""),
                action_type="restore_my_data", target=sha, arguments={"sha256": sha},
                diff_acknowledged=request.headers.get("x-diff-acknowledged") == "1")
        except AutomationBiasGuardError as exc:
            raise HTTPException(status_code=428, detail=str(exc)) from exc
        except ApprovalError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        def work() -> dict[str, Any]:
            vault = chat_service.open_vault()
            conn = connect(db_path)
            try:
                try:
                    return mydata.execute_restore(conn, vault, data, expected_sha256=sha, now=_now(),
                                                  password=password)
                except mydata.RestoreError as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
            finally:
                conn.close()
                if vault is not None:
                    vault.close()
        result = await asyncio.to_thread(work)
        return {"ok": True, **result}

    def _my_data_delete(scope: str, key: str, confirm: bool) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        vault = chat_service.open_vault() if scope == "personal_detail" else None
        conn = connect(db_path)
        try:
            plan = mydata.plan_delete(conn, scope, key, vault=vault)
            if plan is None:
                raise HTTPException(status_code=404, detail="There is nothing like that to delete.")
            if not confirm:  # the confirm dialog lists these counts
                return {"ok": True, "confirmed": False, "scope": scope, "key": plan.key, "label": plan.label,
                        "counts": plan.counts, "counts_line": plan.counts_line(), "mutes_sender": plan.mute is not None}
            try:
                done = mydata.execute_delete(conn, vault, plan.arguments(), now=_now(), tier="T1",
                                             mute_threshold=MUTE_AFTER, run_ref=f"my-data-{uuid.uuid4().hex[:12]}")
            except mydata.DeleteError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return {"ok": True, "confirmed": True, "scope": scope, "counts": done["counts"],
                    "message": mydata.result_text(scope, done["counts"])}
        finally:
            conn.close()
            if vault is not None:
                vault.close()

    @app.post("/api/my-data/delete", dependencies=[Depends(guard_mutation)])
    def api_my_data_delete(body: MyDataDeletePayload) -> dict[str, Any]:
        """Delete one item, everything from one sender or source (and mute it), one contact, one personal
        detail or the notes index. With confirm false it only returns the counts for the dialog."""
        return _my_data_delete(body.scope, body.key, body.confirm)

    @app.delete("/api/contacts/{address}", dependencies=[Depends(guard_mutation)])
    def api_contact_delete(address: str, body: ConfirmPayload) -> dict[str, Any]:
        return _my_data_delete("contact", address, body.confirm)

    @app.post("/api/my-data/wipe", dependencies=[Depends(guard_mutation)])
    def api_my_data_wipe(body: WipePayload) -> dict[str, Any]:
        """Delete everything (`decommission_wipe`). Needs the typed word DELETE; nothing is touched without it."""
        _no_my_data_in_sandbox()
        if body.confirm_text != mydata.WIPE_WORD:
            raise HTTPException(status_code=400, detail=f"Type {mydata.WIPE_WORD} (capital letters) to delete everything.")
        receipt = mydata.wipe_everything(settings, now=_now())
        return {"ok": True, "message": "Everything stored on this PC was deleted.", **receipt}

    @app.patch("/api/items/{item_id}", dependencies=[Depends(guard_mutation)])
    def api_item_patch(item_id: int, body: ItemTextPayload) -> dict[str, Any]:
        """Correct an item's title and/or course (typed by you, one line, at most 120 characters)."""
        _no_my_data_in_sandbox()
        try:
            title, course = _one_line(body.title), _one_line(body.course)
        except ValueError:
            raise HTTPException(status_code=400, detail="Use plain text on one line.") from None
        if title is None and course is None:
            raise HTTPException(status_code=400, detail="Give a title or a course.")
        if title is not None and not title:
            raise HTTPException(status_code=400, detail="The title cannot be empty.")
        conn = connect(db_path)
        try:
            if conn.execute("SELECT 1 FROM item WHERE id = ?", (item_id,)).fetchone() is None:
                raise HTTPException(status_code=404, detail=f"No item #{item_id}.")
            requestlog.log(conn, "dashboard", "", "item_text", now=_now())
            changed = repo.update_item_text(conn, item_id, title=title, course=course, now=_now())
            return {"ok": True, "changed": changed, "message": ("Saved." if changed else "Nothing changed.")}
        finally:
            conn.close()

    # ---------------- Message warnings (docs/TRUST_UPGRADES_SPEC.md U3) ----------------
    @app.get("/api/mail-warnings")
    def api_mail_warnings() -> dict[str, Any]:
        """Messages with an open warning, worst first. Sender, subject and evidence lines are untrusted text:
        the page shows them with textContent only, and no link in them is ever opened."""
        conn = connect(db_path)
        try:
            return {"mails": mail_warn.warned_mails(conn)}
        finally:
            conn.close()

    @app.post("/api/mail-warnings/{raw_item_id}/dismiss", dependencies=[Depends(guard_mutation)])
    def api_mail_warning_dismiss(raw_item_id: int, body: ConfirmPayload) -> dict[str, Any]:
        """'This is fine': owner override for ONE message. Clears its warnings and releases only the items made
        from it; audited with ids and codes. Nothing else is touched."""
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first.")
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "mail_warning_dismiss", now=_now())
            done = mail_warn.dismiss(conn, raw_item_id, now=_now())
            if done is None:
                raise HTTPException(status_code=404, detail="No open warning for that message.")
            return {"ok": True, "message": "Marked as fine. Its items are no longer held back.", **done}
        finally:
            conn.close()

    @app.get("/api/lessons")
    def api_lessons() -> dict[str, Any]:
        """What the agent learned from your corrections (docs/EXPLAIN_CORRECT_SPEC.md B3), one plain line each.
        The sender and subject came from mail: the page shows them with textContent only."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            return {"lessons": [{"id": r["id"], "kind": r["kind"], "created_at": r["created_at"],
                                 "text": lessons.describe(r)} for r in lessons.list_lessons(conn)]}
        finally:
            conn.close()

    @app.post("/api/lessons/{lesson_id}/remove", dependencies=[Depends(guard_mutation)])
    def api_lesson_remove(lesson_id: int, body: ConfirmPayload) -> dict[str, Any]:
        """Switch one lesson off. Undoable from the timeline; a sender lesson also leaves the keep or skip list."""
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first.")
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "forget_lesson", now=_now())
            if not lessons.remove(conn, lesson_id, now=_now()):
                raise HTTPException(status_code=404, detail="That lesson is not active.")
            from secretary.pipeline.collect import requeue_after_prefs_change

            requeue_after_prefs_change(conn, now=_now(), use_model=settings.llm_triage)
            return {"ok": True, "message": f"Forgot lesson #{lesson_id}."}
        finally:
            conn.close()

    @app.get("/api/timeline")
    def api_timeline(days: int = Query(7, ge=1, le=90)) -> dict[str, Any]:
        """One plain line per thing the agent or you did, newest first, grouped by day (no prompts, no paths)."""
        conn = connect(db_path)
        try:
            return timeline.build_timeline(conn, settings, now=_now(), days=days)
        finally:
            conn.close()


    @app.post("/api/timeline/undo/{undo_id}", dependencies=[Depends(guard_mutation)])
    def api_timeline_undo(undo_id: int, body: ConfirmPayload) -> dict[str, Any]:
        """Put one of your own changes back (docs/PRIVACY_PROOF_SPEC.md B2). Refused if the data changed again
        since, if it was already undone, or after 7 days."""
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first.")
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "undo", now=_now())
            result = undo.undo(conn, undo_id, now=_now())
            return {"ok": result.ok, "message": result.message, "kind": result.kind}
        finally:
            conn.close()

    @app.post("/api/student/items/{item_id}/fix-date", dependencies=[Depends(guard_mutation)])
    def api_item_fix_date(item_id: int, body: FixDatePayload) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "fix_date", now=_now())
            msg = commands.cmd_fix_date(conn, item_id, date_str=body.date_str, time_str=body.time_str,
                                        now=datetime.now(settings.tz), tz=settings.tz)
            return {"ok": msg.startswith("✏️"), "message": msg}
        finally:
            conn.close()

    @app.post("/api/sandbox/inject", dependencies=[Depends(guard_mutation)])
    def api_sandbox_inject(body: SandboxInjectPayload) -> dict[str, Any]:
        """Judge sandbox: scan a pasted attack payload with the real detectors (simulated data only).

        Nothing is stored and no model is called; it only shows what the ingest guards would do."""
        if settings.data_label != "simulated":
            raise HTTPException(status_code=403, detail="Sandbox injection test is disabled on real data.")
        cleaned, stripped_fragments, stealth_hits = strip_hidden_content(body.payload_text)
        auto_q, reason = should_auto_quarantine(body.payload_text)
        detected = detect_injection(body.payload_text)
        bus.publish(node="quarantine" if detected else "ingest", status="quarantined" if detected else "ok",
                    tier="T0", counts={"stealth_hits": stealth_hits, "stripped": len(stripped_fragments)})
        return {
            "source": body.source,
            "detected": detected,
            "auto_quarantined": auto_q,
            "reason": reason or ("pattern_match" if detected else "clean"),
            "stealth_hits": stealth_hits,
            "stripped_fragments_count": len(stripped_fragments),
            "cleaned_preview": cleaned[:300],
        }

    @app.post("/api/sandbox/test-attack", dependencies=[Depends(guard_action)])
    def api_sandbox_test_attack() -> dict[str, Any]:
        """Judge sandbox: push one synthetic poisoned mail through the real AgentGraph (no model call).

        Simulated data only. The mail is stored as a simulated, quarantined item, so the count rises."""
        if settings.data_label != "simulated":
            raise HTTPException(status_code=403, detail="Test attack is disabled on real data.")
        return run_test_attack(db_path, settings, bus, now=_now())

    # ---------------- REST ----------------
    @app.get("/api/telemetry")
    def api_telemetry() -> dict[str, Any]:
        return collector.telemetry()

    @app.get("/api/nodes")
    def api_nodes() -> dict[str, Any]:
        return {"nodes": NODE_DEFS, "pipeline": ["ingest", "triage", "extract", "verify", "scout_propose", "commit"]}

    @app.get("/api/inbox")
    def api_inbox() -> dict[str, Any]:
        return collector.panel_inbox()

    @app.get("/api/calendar")
    def api_calendar() -> dict[str, Any]:
        return collector.panel_calendar()

    @app.get("/api/finance")
    def api_finance() -> dict[str, Any]:
        # no connection passed: the summary opens data/finance.db itself (a campus-DB connection here
        # made every query fail with "no such table" and the panel always said "not configured")
        return get_finance_panel(settings)

    @app.get("/api/dev")
    def api_dev() -> dict[str, Any]:
        return collector.panel_dev()

    @app.get("/api/memory")
    def api_memory() -> dict[str, Any]:
        return collector.panel_memory()

    @app.get("/api/notes")
    def api_notes(q: str = Query("", max_length=200), limit: int = 5) -> dict[str, Any]:
        return collector.search_notes(q, limit)

    @app.get("/api/notes/passage/{chunk_id}")
    def api_note_passage(chunk_id: int) -> dict[str, Any]:
        """One note passage with the passage before and after it. File names are relative to the notes folder,
        never absolute paths; the text is untrusted and the page shows it with textContent only."""
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Not available in the public sandbox.")
        conn = collector.conn()
        try:
            view = passage_view(conn, chunk_id)
        finally:
            conn.close()
        if view is None:
            raise HTTPException(status_code=404, detail="That passage is no longer in the index.")
        return view

    @app.get("/api/pipeline")
    def api_pipeline() -> dict[str, Any]:
        return collector.panel_pipeline()

    @app.get("/api/graph/events")
    def api_graph_events(since_seq: int = 0, since_chain: int = 0) -> dict[str, Any]:
        """Polling fallback for /ws/graph (used when no WebSocket library is installed)."""
        conn = collector.conn()
        try:
            db_events, last_chain = ev.db_events_since(conn, since_chain, skip_runs=bus.known_run)
        finally:
            conn.close()
        bus_events = bus.recent(100, since_seq)
        last_seq = max([since_seq] + [e["seq"] for e in bus_events])
        return {"events": bus_events + db_events, "last_seq": last_seq, "last_chain": last_chain}

    @app.get("/api/traces")
    def get_traces(limit: int = 50) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            ok, count = repo.verify_audit_chain(conn)
            rows = [dict(r) for r in repo.recent_audit_chain(conn, limit=limit)]
            return {"chain_valid": ok, "total_entries": count, "traces": rows}
        finally:
            conn.close()

    @app.get("/api/quarantine")
    def get_quarantine() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            rows = conn.execute(
                "SELECT id, raw_item_id, type, title, course, suspicious, status, created_at "
                "FROM item WHERE suspicious = 1 ORDER BY id DESC LIMIT 50"
            ).fetchall()
            return {"items": [dict(r) for r in rows]}
        finally:
            conn.close()

    @app.get("/api/dead-letters")
    def get_dead_letters() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            rows = [dict(r) for r in repo.recent_dead_letters(conn, limit=30)]
            return {"dead_letters": rows}
        finally:
            conn.close()

    @app.post("/api/dead-letters/{raw_item_id}/retry", dependencies=[Depends(guard_action)])
    def retry_dead_letter(raw_item_id: int) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            requeued = repo.retry_dead_letter(conn, raw_item_id)
            if not requeued:
                raise HTTPException(status_code=404, detail="raw_item not found")
            return {"ok": True, "raw_item_id": raw_item_id}
        finally:
            conn.close()

    # ---------------- WebSockets ----------------
    @app.websocket("/ws/telemetry")
    async def ws_telemetry(ws: WebSocket) -> None:
        await ws.accept()
        try:
            while True:
                frame = await asyncio.to_thread(collector.telemetry)
                await ws.send_text(json.dumps(frame))
                await asyncio.sleep(telemetry_interval)
        except Exception:  # client went away (WebSocketDisconnect / RuntimeError)
            pass

    @app.websocket("/ws/graph")
    async def ws_graph(ws: WebSocket) -> None:
        await ws.accept()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)

        def _push(event: dict[str, Any]) -> None:
            def _put() -> None:
                if not queue.full():
                    queue.put_nowait(event)
            loop.call_soon_threadsafe(_put)

        unsubscribe = bus.subscribe(_push)

        def _init() -> tuple[list[dict[str, Any]], int]:
            conn = collector.conn()
            try:
                head = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_chain").fetchone()[0]
                backlog, _ = ev.db_events_since(conn, max(0, head - 12), skip_runs=bus.known_run)
                return backlog, int(head)
            finally:
                conn.close()

        def _tail(last: int) -> tuple[list[dict[str, Any]], int]:
            conn = collector.conn()
            try:
                return ev.db_events_since(conn, last, skip_runs=bus.known_run)
            finally:
                conn.close()

        async def _drain_client() -> None:
            while True:
                await ws.receive_text()  # ignore input; returns/raises on disconnect

        reader: asyncio.Task | None = None
        try:
            backlog, last_chain = await asyncio.to_thread(_init)
            await ws.send_text(json.dumps({
                "type": "hello", "nodes": NODE_DEFS, "backlog": backlog + bus.recent(20),
            }))
            reader = asyncio.create_task(_drain_client())
            while not reader.done():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=min(2.0, max(0.05, telemetry_interval)))
                    await ws.send_text(json.dumps(event))
                except asyncio.TimeoutError:
                    new, last_chain = await asyncio.to_thread(_tail, last_chain)
                    for e in new:
                        await ws.send_text(json.dumps(e))
        except Exception:
            pass
        finally:
            unsubscribe()
            if reader is not None:
                reader.cancel()

    @app.exception_handler(Exception)
    async def _unhandled(_req: Any, exc: Exception) -> JSONResponse:  # never leak internals/paths
        return JSONResponse({"detail": "internal error", "type": type(exc).__name__}, status_code=500)

    return app


class _DropWinConnReset(logging.Filter):
    """Hide asyncio's 'Exception in callback ..._call_connection_lost' WinError 10054 noise.

    Logging-only on purpose: patching _ProactorBasePipeTransport._call_connection_lost to swallow
    the error would skip the socket close and server detach that follow it in CPython."""

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        return not (isinstance(exc, ConnectionResetError) and getattr(exc, "winerror", None) == 10054)


def serve_dashboard(db_path: Path | str, *, host: str = "127.0.0.1", port: int = 8765,
                    settings: Settings | None = None, llm: Any = None) -> None:
    import uvicorn

    assert_loopback_bind(host)
    if sys.platform == "win32":
        logging.getLogger("asyncio").addFilter(_DropWinConnReset())
    print(f"Campus Secretary workspace: http://{host}:{port}/", flush=True)
    uvicorn.run(create_dashboard_app(db_path, settings=settings, llm=llm), host=host, port=port,
                log_level="warning")
