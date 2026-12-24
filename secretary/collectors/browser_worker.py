"""One thread for all browser calls of a task, each with a time limit.

Playwright's objects work only in the thread that made them, and several of its calls (title, content, evaluate) wait
for the tab without a limit. A call that is over its limit has its driver process ended: that closes this app's
connection to Chrome (never Chrome or a tab), so the call fails, and any request rule it left on a tab goes with it.
"""
from __future__ import annotations

import contextvars
import queue
import threading
from collections.abc import Callable
from typing import Any

from secretary.collectors.cdp import DRIVER_STARTED

IDLE_S = 0.1  # how often `while_idle` runs between calls
UNSTICK_WAIT_S = 5.0  # how long an ended call gets to come back before its thread is left behind


class BrowserStuckError(RuntimeError):
    """A browser call did not finish in time and its connection was ended."""


class BrowserWorker:
    def __init__(self) -> None:
        self._jobs: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._stop_driver: Callable[[], None] | None = None
        self.while_idle: Callable[[], Any] | None = None  # set and cleared from inside a job; dropped when it fails
        # a daemon, so a call that never comes back cannot keep the app from closing
        self._thread = threading.Thread(target=self._work, name="agent-browser", daemon=True)
        self._thread.start()

    def _work(self) -> None:
        while True:
            try:
                job = self._jobs.get(timeout=IDLE_S if self.while_idle is not None else None)
            except queue.Empty:
                try:
                    self.while_idle()
                except Exception:  # noqa: BLE001 - Chrome is gone; the next call says so
                    self.while_idle = None
                continue
            if job is None:
                return
            job()

    def _driver_started(self, stop: Callable[[], None]) -> None:
        self._stop_driver = stop

    def run(self, fn: Callable[[], Any], timeout_s: float) -> Any:
        done = threading.Event()
        box: dict[str, Any] = {}
        ctx = contextvars.copy_context()
        ctx.run(DRIVER_STARTED.set, self._driver_started)

        def job() -> None:
            try:
                box["value"] = ctx.run(fn)
            except BaseException as exc:  # noqa: BLE001 - handed to the caller below
                box["error"] = exc
            finally:
                done.set()

        self._jobs.put(job)
        if not done.wait(timeout_s):
            self.end_connection()
            done.wait(UNSTICK_WAIT_S)
            raise BrowserStuckError(f"no answer in {timeout_s:.0f} s")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def end_connection(self) -> None:
        """Make every call in flight fail now. Safe from any thread."""
        if self._stop_driver is not None:
            self._stop_driver()

    def finish(self) -> None:
        """Let the thread end after its current call."""
        self._jobs.put(None)
