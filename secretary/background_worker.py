"""The background part for an owner without a Discord bot: `secretary background-worker`.

It does what the bot does without its messages: the hourly check (new mail waits), the two reading times that load
the AI only when something waits (docs/BACKGROUND_SPEC.md), and the reminders as Windows notifications. The timing
and reading code is the bot's own, so both behave the same. It is started, stopped and resumed through
`bot/process.py` and holds the same `bot` lock, so it never runs next to a bot.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any

from secretary.bot import discord_bot
from secretary.config import Settings
from secretary.llm.factory import make_llm
from secretary.safety import egress, outbound
from secretary.store.db import connect
from secretary.store.instance_lock import DatabaseInUse, acquire_db_lock

log = logging.getLogger("secretary.background")

TICK_SECONDS = 60.0
_Bot = discord_bot.SecretaryBot


class LocalWorker:
    """The bot's collecting and reading, with Windows notifications in place of Discord messages."""

    _collect_tick = _Bot._collect_tick
    _collect = _Bot._collect
    _ai_down = _Bot._ai_down
    _waiting = _Bot._waiting
    _slot_done = _Bot._slot_done
    _read_tick = _Bot._read_tick
    _read = _Bot._read
    _guarded = _Bot._guarded

    def __init__(self, settings: Settings, llm: Any = None) -> None:
        self.settings = settings
        self.llm = llm or make_llm(settings)
        self._reading = asyncio.Lock()
        self._started = time.monotonic()
        self._read_after: datetime | None = None
        self._left_unread = 0
        self._next_collect = 0.0

    def _now(self) -> datetime:
        return datetime.now(self.settings.tz)

    def _read_slot(self, now: datetime) -> tuple[str | None, bool]:
        slot, _hold = _Bot._read_slot(self, now)
        return slot, False  # no digest is written here, so the AI never stays loaded for one

    async def _send_alerts(self, stats: dict, now: datetime) -> None:
        """Nothing goes to Discord; the reminders have their own tick."""

    async def _remind(self) -> None:
        def work() -> None:
            from secretary.win_notify import dispatch_windows_reminders

            conn = connect(self.settings.db_path)
            try:
                dispatch_windows_reminders(conn, self.settings, now=self._now())
            finally:
                conn.close()

        await asyncio.to_thread(work)

    async def _scheduled(self) -> None:
        from secretary import scheduled

        def open_db() -> Any:
            return connect(self.settings.db_path)

        await asyncio.to_thread(scheduled.run_due, open_db, lambda text: scheduled.look_up(self.settings.db_path, self.settings, self.llm, text),
                                scheduled.windows_tell(open_db), now=self._now())

    _sync_live_settings = _Bot._sync_live_settings

    async def _refresh_live_settings(self) -> None:
        await asyncio.to_thread(self._sync_live_settings)

    async def _flush(self) -> None:
        await asyncio.to_thread(egress.flush_if_due, self.settings.db_path)

    async def tick(self) -> None:
        await self._guarded("live settings", lambda: asyncio.to_thread(self._sync_live_settings))
        if time.monotonic() >= self._next_collect:
            self._next_collect = time.monotonic() + self.settings.collect_interval_min * 60
            await self._guarded("collect", self._collect_tick)
        await self._guarded("read", self._read_tick)
        await self._guarded("reminders", self._remind)
        await self._guarded("scheduled", self._scheduled)
        await self._guarded("ledger", self._flush)

    async def run(self) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(TICK_SECONDS)


def run_worker(settings: Settings) -> int:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        lock = acquire_db_lock(settings.db_path, role="bot")
    except DatabaseInUse:
        print("The background part is already running.")
        return 3
    try:
        outbound.ensure_planted(settings.db_path)
        asyncio.run(LocalWorker(settings).run())
    except KeyboardInterrupt:
        pass
    finally:
        lock.release()
    return 0
