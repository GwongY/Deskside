"""Small local background worker used when no Discord token is configured.

Runs the same hourly collect (`defer_ai=True`, store only) and dispatches due
Windows notifications (`secretary/win_notify.py`). Uses the same start/stop/autostart
state file (`data/discord-bot.json`) via `secretary/bot/process.py` and holds the
`role="bot"` database lock so two workers never overlap.
"""
from __future__ import annotations

import logging
import signal
import threading
from datetime import datetime, timedelta
from typing import Any, Callable

from secretary.config import Settings
from secretary.store.db import connect
from secretary.store.instance_lock import DatabaseInUse, acquire_db_lock

log = logging.getLogger(__name__)

TICK_SECONDS = 60.0
COLLECT_EVERY = timedelta(minutes=60)


def run_once(
    settings: Settings,
    *,
    now: datetime,
    collect_fn: Callable[..., Any] | None = None,
    notify_fn: Callable[..., list[str]] | None = None,
    do_collect: bool = False,
) -> list[str]:
    """Perform one safe background cycle: optional hourly collect (defer_ai=True) + Windows reminders."""
    conn = connect(settings.db_path)
    try:
        if do_collect and not settings.offline_mode:
            fn = collect_fn
            if fn is None:
                from secretary.pipeline import collect as collect_mod

                fn = collect_mod.collect_all
            try:
                fn(conn, settings, now=now, defer_ai=True)
            except Exception as exc:  # noqa: BLE001 - collect failure must not stop reminders
                log.warning("background collect failed: %s", type(exc).__name__)
        nfn = notify_fn
        if nfn is None:
            from secretary.win_notify import dispatch_windows_reminders

            nfn = dispatch_windows_reminders
        return nfn(conn, settings, now=now)
    finally:
        conn.close()


def run_worker(
    settings: Settings,
    *,
    stop_event: threading.Event | None = None,
    tick_seconds: float = TICK_SECONDS,
) -> int:
    """Loop until SIGTERM/SIGINT or `stop_event` is set. Safe with no Discord token."""
    try:
        lock = acquire_db_lock(settings.db_path, role="bot")
    except DatabaseInUse:
        print("A background worker or Discord bot is already running.")
        return 1

    ev = stop_event or threading.Event()

    def _stop(_sig: int, _frame: Any) -> None:
        ev.set()

    if stop_event is None:
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    signal.signal(sig, _stop)
                except (ValueError, OSError):
                    pass

    last_collect: datetime | None = None
    try:
        while not ev.is_set():
            now = datetime.now(settings.tz)
            due_collect = last_collect is None or (now - last_collect) >= COLLECT_EVERY
            try:
                run_once(settings, now=now, do_collect=due_collect)
                if due_collect:
                    last_collect = now
            except Exception as exc:  # noqa: BLE001
                log.warning("background tick failed: %s", type(exc).__name__)
            ev.wait(timeout=tick_seconds)
    finally:
        lock.release()
    return 0
