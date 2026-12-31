"""Localhost-only (127.0.0.1) FastAPI workspace: student chat (AG-UI), actions, AXON telemetry.

Hard rules: binds to loopback only; every HTTP/WebSocket request is rejected unless both the peer
address and the Host/Origin headers are loopback; the page loads nothing from the network.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from secretary import settings_edit
from secretary.chat.agui_stream import create_agui_router
from secretary.chat.service import UnifiedChatService
from secretary.collectors.notes_cortex import sync_notes
from secretary.config import Settings
from secretary.dashboard import events as ev
from secretary.dashboard.data import Collector
from secretary.dashboard.guards import (LoopbackGuard, VaultLockGuard, assert_loopback_bind,
                                        scope_is_loopback)  # noqa: F401 - scope_is_loopback is used from here by tests
from secretary.dashboard.page import STATIC_DIR, page_html  # noqa: F401
from secretary.dashboard.parts import DashboardParts
from secretary.codes.clipboard import CodeClipboard
from secretary.codes.notify import WindowsCodeNotifier
from secretary.codes.store import CodeStore
from secretary.codes.watcher import CodesWatcherManager
from secretary.dashboard.routes import (assistant, calendar, codes, connectors, friends, item_care as item_care_routes, health as health_routes, lectures as lecture_routes, life as life_routes, lock, memory,
                                        my_data, setup, sites, skills, status, student, voice, work)
from secretary.pipeline import mail_warn
from secretary.safety import egress
from secretary.safety.approval_token import ApprovalBroker
from secretary.safety.cross_site import make_guards, own_origin  # noqa: F401
from secretary.store import repo, vault_lock
from secretary.store.db import connect

FONT_PATH = STATIC_DIR / "fonts" / "NotoSansHK.woff2"
TELEMETRY_INTERVAL_S = 2.0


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
    codes_imap_factory: Any = None,
    codes_clipboard_backend: Any = None,
    codes_notifier: Any = None,
    codes_require_egress: bool = True,
) -> FastAPI:
    """`sandbox_public=True` is only for the hosted judge sandbox (sandbox/hosted.py): it drops the
    loopback guard, so it refuses to start unless the data is simulated and no secrets are loaded.
    `now_fn` (tests) replaces the clock used by /api/home and the test attack."""
    base = settings or Settings()
    settings = base.model_copy(update={"db_path": Path(db_path)})
    data_dir = Path(db_path).parent
    boot_state = {"unlocked_init_done": False}
    collect_state: dict[str, Any] = {"running": False, "message": "", "finished": None}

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
        codes_watcher.sync_accounts()
        _start_friends_listener_if_ready()
        _start_ai_room_if_ready()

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

    def _on_decision(decision: str, card: Any) -> None:
        from secretary.safety import approval_history

        conn = connect(db_path)
        try:
            approval_history.record(conn, decision, card.action_type, card.diff_summary, now=datetime.now(settings.tz))
        finally:
            conn.close()

    approval_broker = ApprovalBroker(policy_version=settings.policy_version, on_decision=_on_decision)
    chat_service = UnifiedChatService(db_path=db_path, settings=settings, llm=llm,
                                      allow_network=not sandbox_public, mail_client=mail_client,
                                      approval_broker=approval_broker)
    chat_service.keeps_chat = not sandbox_public  # visitors of the public sandbox share one service: nothing is kept there

    def _clock_now() -> datetime:
        return now_fn() if now_fn is not None else datetime.now(settings.tz)

    codes_clipboard = CodeClipboard(backend=codes_clipboard_backend)
    codes_store_ref: list[CodeStore] = []

    def _copy_by_id(entry_id: str) -> bool:
        if not codes_store_ref:
            return False
        entry = codes_store_ref[0].get(entry_id, now=_clock_now())
        return codes_clipboard.copy(entry.code) if entry is not None else False

    notifier = codes_notifier if codes_notifier is not None else WindowsCodeNotifier(on_copy=_copy_by_id)
    codes_store = CodeStore(
        now_fn=_clock_now,
        on_added=notifier.show,
        on_removed=notifier.remove,
    )
    codes_store_ref.append(codes_store)
    codes_watcher = CodesWatcherManager(
        db_path=db_path,
        settings=settings,
        store=codes_store,
        sandbox_public=sandbox_public,
        imap_factory=codes_imap_factory,
        now_fn=_clock_now,
        require_egress=codes_require_egress,
    )
    friends_runtime: dict[str, Any] = {"server": None, "thread": None}
    from secretary.friends.ai_room import AIRoomManager, start_ai_room_thread, stop_ai_room_server
    from secretary.friends import ai_room_muse_wake

    def _muse_wake_config() -> ai_room_muse_wake.MuseWakeConfig:
        _c = connect(db_path)
        try:
            return ai_room_muse_wake.config_from(_c, settings)
        finally:
            _c.close()

    ai_room_manager = AIRoomManager(
        db_path=str(db_path),
        now_fn=_clock_now,
        tz=settings.tz,
        llm=llm,
        vault_fn=chat_service.open_vault,
        claude_calls_per_day=settings.claude_calls_per_day,
        muse_wake_config=_muse_wake_config,
        offline_fn=lambda: bool(getattr(settings, "offline_mode", False)),
    )
    chat_service.ai_room_manager = ai_room_manager  # type: ignore[attr-defined]

    def _saved_ai_room_host() -> str:
        try:
            _c = connect(db_path)
            try:
                r = _c.execute("SELECT value FROM setting WHERE key = 'ai_room_host'").fetchone()
                if r and str(r["value"] or "").strip():
                    return str(r["value"]).strip()
            finally:
                _c.close()
        except Exception:  # noqa: BLE001
            pass
        return str(getattr(settings, "ai_room_host", "") or "").strip()

    def _start_ai_room_if_ready() -> None:
        if (
            sandbox_public
            or bool(getattr(settings, "offline_mode", False))
            or not bool(getattr(settings, "ai_room_enabled", False))
        ):
            return
        if vault_lock.is_locked(data_dir) or vault_lock.is_campus_locked(data_dir):
            return
        if ai_room_manager.is_running:
            return
        start_ai_room_thread(
            ai_room_manager,
            port=int(getattr(settings, "ai_room_port", 8771)),
            allowed_host_fn=_saved_ai_room_host,
            allow_loopback_host=False,
        )

    def _stop_ai_room() -> None:
        stop_ai_room_server(ai_room_manager)

    def _on_friend_incoming(friend_id: int, msg_id: str) -> None:
        if sandbox_public or vault_lock.is_locked(data_dir) or vault_lock.is_campus_locked(data_dir):
            return
        import threading as _threading

        def _work() -> None:
            from secretary.friends import service as fservice

            conn = connect(db_path)
            vault = chat_service.open_vault()
            try:
                if repo.is_paused(conn):
                    return
                owner_name = str(repo.get_profile(conn).get("name") or "Me")
                fservice.process_incoming_message(
                    conn, db_key=str(db_path), friend_id=friend_id, msg_id=msg_id,
                    owner_name=owner_name, llm=llm, now=_clock_now(), tz=settings.tz, vault=vault,
                )
            except Exception:  # noqa: BLE001
                pass
            finally:
                conn.close()
                if vault is not None:
                    vault.close()

        _threading.Thread(target=_work, daemon=True, name="friends-incoming-worker").start()

    def _on_group_incoming(group_id: int, msg_id: str) -> None:
        if sandbox_public or vault_lock.is_locked(data_dir) or vault_lock.is_campus_locked(data_dir):
            return
        import threading as _threading

        def _work() -> None:
            from secretary.friends import service as fservice

            conn = connect(db_path)
            vault = chat_service.open_vault()
            try:
                if repo.is_paused(conn):
                    return
                owner_name = str(repo.get_profile(conn).get("name") or "Me")
                fservice.process_incoming_group_message(
                    conn, db_key=str(db_path), group_id=group_id, msg_id=msg_id,
                    owner_name=owner_name, llm=llm, now=_clock_now(), tz=settings.tz, vault=vault,
                )
            except Exception:  # noqa: BLE001
                pass
            finally:
                conn.close()
                if vault is not None:
                    vault.close()

        _threading.Thread(target=_work, daemon=True, name="friends-group-incoming-worker").start()

    def _start_friends_listener_if_ready() -> None:
        if sandbox_public or not getattr(settings, "friends_enabled", False):
            return
        if vault_lock.is_locked(data_dir) or vault_lock.is_campus_locked(data_dir):
            return
        if friends_runtime["server"] is not None:
            return
        from secretary.friends import listener as flistener

        owner_label = "Me"
        try:
            _c = connect(db_path)
            try:
                owner_label = str(repo.get_profile(_c).get("name") or "Me")
            finally:
                _c.close()
        except Exception:  # noqa: BLE001
            pass
        srv, thr = flistener.start_listener_thread(
            name=owner_label, port=int(getattr(settings, "friends_port", 8770)),
            db_path=str(db_path), now_fn=_clock_now,
            on_message=_on_friend_incoming, on_group_message=_on_group_incoming,
        )
        friends_runtime["server"] = srv
        friends_runtime["thread"] = thr

    def _stop_friends_listener() -> None:
        srv = friends_runtime.get("server")
        if srv is not None:
            srv.should_exit = True
            friends_runtime["server"] = None
            friends_runtime["thread"] = None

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
            from secretary.llm import on_demand, vision

            while True:
                await asyncio.sleep(60)
                try:
                    await asyncio.to_thread(vision.rest, settings)
                    if not collect_state["running"]:
                        await asyncio.to_thread(on_demand.tick, settings)
                except Exception:  # noqa: BLE001 - never stops the dashboard
                    pass

        async def idle_lock_loop() -> None:
            """Check passphrase idle auto-lock every 30 seconds."""
            while True:
                await asyncio.sleep(30)
                try:
                    if vault_lock.check_idle_lock(data_dir):
                        codes_watcher.on_lock()
                        codes_clipboard.clear_now_if_matching()
                        notifier.clear_all()
                        hm = getattr(_app.state, "health_import_manager", None)
                        if hm is not None:
                            hm.cancel()
                        _stop_friends_listener()
                        _stop_ai_room()
                except Exception:  # noqa: BLE001
                    pass

        async def codes_sync_loop() -> None:
            """Prune expired codes (removing expired toasts) and sync Gmail IDLE watchers."""
            while True:
                await asyncio.sleep(10)
                try:
                    codes_store.prune_expired(now=_clock_now())
                    await asyncio.to_thread(codes_watcher.sync_accounts)
                except Exception:  # noqa: BLE001
                    pass

        async def watch_loop() -> None:
            """Watches run here only while the Discord bot is off (the bot runs them and sends the message)."""
            from secretary import watch as watch_mod
            from secretary.bot import process as bot_process

            def work() -> None:
                if vault_lock.is_campus_locked(data_dir) or bot_process.discord_running(settings):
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

        async def scheduled_loop() -> None:
            """Scheduled tasks (secretary/scheduled.py); the background part runs them too, each one only once."""
            from secretary import scheduled

            def work() -> None:
                if vault_lock.is_campus_locked(data_dir):
                    return
                scheduled.run_due(lambda: connect(db_path), lambda text: scheduled.look_up(db_path, settings, llm, text),
                                  scheduled.windows_tell(lambda: connect(db_path)), now=_now())

            while True:
                await asyncio.sleep(30)
                try:
                    await asyncio.to_thread(work)
                except Exception:  # noqa: BLE001 - a task problem must not stop the dashboard
                    pass

        async def memory_loop() -> None:
            """Learn from chats, mail and the calendar while it is quiet, and only with an AI that is already loaded."""
            from secretary import memory_learn
            from secretary.llm.on_demand import server_status

            def quiet() -> bool:
                return not (collect_state["running"] or vault_lock.is_locked(data_dir) or vault_lock.is_campus_locked(data_dir))

            def work() -> None:
                if not quiet():
                    return
                conn = connect(db_path)
                try:
                    if repo.is_paused(conn):
                        return
                finally:
                    conn.close()
                loaded = bool(server_status(settings.llm_base_url).get("up"))
                memory_learn.learn(lambda: connect(db_path), llm if loaded else None, now=_now(), may_go_on=quiet)

            while True:
                await asyncio.sleep(120)
                try:
                    await asyncio.to_thread(work)
                except Exception:  # noqa: BLE001 - nothing is learned this time
                    pass

        async def win_reminder_loop() -> None:
            """Windows notifications while only the app is open (the background part sends them when it runs)."""
            from secretary.bot import process as bot_process
            from secretary.win_notify import dispatch_windows_reminders

            def work() -> None:
                if vault_lock.is_campus_locked(data_dir) or bot_process.status(settings)["running"]:
                    return
                conn = connect(db_path)
                try:
                    dispatch_windows_reminders(conn, settings, now=_now())
                finally:
                    conn.close()

            while True:
                await asyncio.sleep(60)
                try:
                    await asyncio.to_thread(work)
                except Exception:  # noqa: BLE001 - a notification problem must not stop the dashboard
                    pass

        async def friends_bg_loop() -> None:
            """Flush due friend outbox messages, process pending incoming messages, and run daily checks."""
            from secretary.friends import service as fservice

            last_daily: dict[int, str] = {}
            while True:
                await asyncio.sleep(15)
                if not settings.friends_enabled:  # Friends can be turned on while the app runs
                    continue
                try:
                    _start_friends_listener_if_ready()
                    await fservice.flush_and_process_tick(
                        str(db_path), now=_clock_now(), tz=settings.tz, llm=llm, last_daily=last_daily,
                        vault_fn=chat_service.open_vault,
                    )
                except Exception:  # noqa: BLE001
                    pass

        friends_bg = None
        if not sandbox_public:
            _start_friends_listener_if_ready()
            friends_bg = asyncio.create_task(friends_bg_loop())
        _start_ai_room_if_ready()

        if not sandbox_public:
            await asyncio.to_thread(codes_watcher.sync_accounts)
        flusher = None if sandbox_public or not egress.is_installed() else asyncio.create_task(ledger_flush_loop())
        watcher = None if sandbox_public else asyncio.create_task(watch_loop())
        reminder = None if sandbox_public else asyncio.create_task(win_reminder_loop())
        idler = None if sandbox_public else asyncio.create_task(ai_idle_loop())
        own_time = [] if sandbox_public else [asyncio.create_task(scheduled_loop()), asyncio.create_task(memory_loop())]
        locker = None if sandbox_public else asyncio.create_task(idle_lock_loop())
        codes_syncer = None if sandbox_public else asyncio.create_task(codes_sync_loop())
        if not sandbox_public and voice.SUPPORTED:
            _app.state.voice_start()  # does nothing until the owner turns it on
        try:
            yield
        finally:
            if codes_syncer is not None:
                codes_syncer.cancel()
            await asyncio.to_thread(_app.state.voice.stop)
            codes_watcher.stop_all(clear_store=True, shutdown=True)
            codes_clipboard.clear_now_if_matching()
            notifier.clear_all()
            hm = getattr(_app.state, "health_import_manager", None)
            if hm is not None:
                hm.cancel()
            _stop_friends_listener()
            _stop_ai_room()
            if friends_bg is not None:
                friends_bg.cancel()
            if task is not None and not task.done():
                task.cancel()
            if flusher is not None:
                flusher.cancel()
            if watcher is not None:
                watcher.cancel()
            for job in own_time:
                job.cancel()
            if reminder is not None:
                reminder.cancel()
            if idler is not None:
                idler.cancel()
            if locker is not None:
                locker.cancel()

    app = FastAPI(title="Deskside Local Workspace", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    if not sandbox_public:
        app.add_middleware(VaultLockGuard, data_dir=data_dir)
        app.add_middleware(LoopbackGuard)
    app.state.bus = bus
    app.state.collector = collector
    app.state.approval_broker = approval_broker
    app.state.chat_service = chat_service
    app.state.codes_store = codes_store
    app.state.codes_watcher = codes_watcher
    app.state.codes_clipboard = codes_clipboard
    app.state.codes_notifier = notifier
    app.state.start_friends_listener = _start_friends_listener_if_ready
    app.state.stop_friends_listener = _stop_friends_listener
    app.state.start_ai_room = _start_ai_room_if_ready
    app.state.stop_ai_room = _stop_ai_room
    app.state.ai_room_manager = ai_room_manager

    # One set of cross-site guards for every mutating route (docs/HARDENING_BATCH2_SPEC.md D1). A web page open
    # in the same browser can reach 127.0.0.1, so each POST/PUT/PATCH/DELETE needs the header and own Origin.
    _guards = make_guards(allow_tauri=not sandbox_public)
    guard_mutation = _guards["mutation"]
    guard_action = _guards["action"]
    guard_upload = _guards["upload"]
    guard_file = _guards["file"]

    def _wake_ai() -> None:
        """A chat message loads the AI again if it was unloaded while idle, and waits for it."""
        if not sandbox_public:
            from secretary.llm import on_demand

            if on_demand.wake_and_wait(settings) and hasattr(chat_service.llm, "mark_online"):
                chat_service.llm.mark_online()

    def _runs_at_once(action_type: str, arguments: dict[str, Any]) -> bool:
        from secretary.agent_loop import auto_yes

        return not sandbox_public and auto_yes.is_on(settings, "chat") and auto_yes.basic_action(action_type, arguments)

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
        write_here=chat_service.route_write_here,
        runs_at_once=_runs_at_once,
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
        return page_html() or _fallback_html()

    def _now() -> datetime:
        return now_fn() if now_fn is not None else datetime.now(settings.tz)

    @app.get("/fonts/NotoSansHK.woff2")
    def font_noto_sans_hk() -> FileResponse:
        if not FONT_PATH.is_file():
            raise HTTPException(status_code=404, detail="font not installed")
        return FileResponse(FONT_PATH, media_type="font/woff2",
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})

    # ---------------- passphrase vault lock (RAM-only key) ----------------

    # ---------------- My data and What I did (docs/TRUST_UPGRADES_SPEC.md U2) ----------------
    def _no_my_data_in_sandbox() -> None:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="My data is off in the public sandbox.")

    # ---------------- Privacy report and Discord detail (docs/PRIVACY_PROOF_SPEC.md A3, A4) ----------------
    def _no_privacy_in_sandbox() -> None:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="The privacy report is off in the public sandbox.")

    parts = DashboardParts(
        _no_my_data_in_sandbox=_no_my_data_in_sandbox,
        _no_privacy_in_sandbox=_no_privacy_in_sandbox,
        _now=_now,
        _on_unlocked=_on_unlocked,
        approval_broker=approval_broker,
        bus=bus,
        chat_service=chat_service,
        collect_state=collect_state,
        collector=collector,
        data_dir=data_dir,
        db_path=db_path,
        guard_action=guard_action,
        guard_file=guard_file,
        guard_mutation=guard_mutation,
        guard_upload=guard_upload,
        llm=llm,
        sandbox_public=sandbox_public,
        settings=settings,
        telemetry_interval=telemetry_interval,
        codes_store=codes_store,
        codes_watcher=codes_watcher,
        codes_clipboard=codes_clipboard,
        codes_notifier=notifier,
        ai_room_manager=ai_room_manager,
    )
    for group in (assistant, calendar, connectors, life_routes, lock, student, memory, setup, work, sites, skills, friends, my_data, item_care_routes, status, codes, health_routes, lecture_routes, voice):
        group.register(app, parts)

    @app.exception_handler(sqlite3.OperationalError)
    async def _busy(_req: Any, exc: Exception) -> JSONResponse:
        if "locked" in str(exc) or "busy" in str(exc):
            return JSONResponse({"detail": "The app is busy saving something else, so nothing was changed. "
                                           "Please try again in a moment."}, status_code=503)
        return JSONResponse({"detail": "internal error", "type": type(exc).__name__}, status_code=500)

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
    print(f"Deskside workspace: http://{host}:{port}/", flush=True)
    uvicorn.run(create_dashboard_app(db_path, settings=settings, llm=llm), host=host, port=port,
                log_level="warning")
