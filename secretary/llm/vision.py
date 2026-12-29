"""The screen-reading helper (Fara1.5-4B) works by itself: no switch, and it is asked only for what has no name.

It finds one thing on a picture of a page or a window (`collectors/portal/vision_cua.py`); code then takes the real button at that
place. The first question starts it, a short rest ends it, because it holds graphics memory the owner may want for other things.
It is left out quietly, and the task goes on without it, when its files are not on this PC, when the owner turned the AI off, or
when the graphics card has too little room beside the AI. Only a helper this app started is ever stopped.
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from secretary.llm import on_demand, server
from secretary.llm.client import server_status

NEEDS_MIB = 4800  # its two files are 3.4 GB, and it needs room to think about a picture
READY_S = 60.0
REST_S = 120.0


class NotAvailable(OSError):
    """No helper right now: the task goes on without it."""


def installed(settings: Any) -> bool:
    """Could it be used on this PC? Looks at files only."""
    return bool((getattr(settings, "vision_base_url", "") or "").strip()) and not on_demand.turned_off(settings) and not server.vision_missing(settings)


def running_here(settings: Any) -> bool:
    """One this app started is running. Windows gives process ids again after a restart, so its name is checked too."""
    pid = int(server._read_state(settings, "vision").get("pid") or 0)
    return pid > 0 and on_demand._process_name(pid) in ("llama-server.exe", "llama-server")


def _note_use(settings: Any, now: float) -> None:
    state = server._read_state(settings, "vision")
    if state:
        p = server._state_path(settings, "vision")
        tmp = p.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({**state, "used": now}), encoding="utf-8")
        os.replace(tmp, p)


def wake(settings: Any, *, probe: Callable[..., dict[str, Any]] = server_status, start: Callable[[Any], tuple[int, str]] = server.start_vision,
         here: Callable[[Any], bool] = running_here, sleep: Callable[[float], None] = time.sleep,
         clock: Callable[[], float] = time.monotonic, stopped: Callable[[], bool] = lambda: False) -> None:
    """Make sure it answers, or raise `NotAvailable`."""
    if stopped() or on_demand.turned_off(settings):
        raise NotAvailable("stopped or the AI is off")
    if probe(settings.vision_base_url).get("up"):
        return
    if not installed(settings):
        raise NotAvailable("the helper is not on this PC, or the AI is off")
    if not here(settings):
        card = on_demand.gpu()
        if card is not None and card[0] < NEEDS_MIB:
            raise NotAvailable("not enough graphics memory")
        if stopped() or on_demand.turned_off(settings):
            raise NotAvailable("stopped or the AI is off")
        if start(settings)[0] != 0:
            raise NotAvailable("it did not start")
        _note_use(settings, time.time())
    end = clock() + READY_S
    while clock() < end and not stopped() and not on_demand.turned_off(settings):
        st = probe(settings.vision_base_url)
        if st.get("up"):
            return
        if st.get("error") != "loading" and not here(settings):
            break  # its program ended
        sleep(0.3)
    let_go(settings)
    raise NotAvailable("it did not get ready")


def point(settings: Any, description: str, png: bytes, context_label: str, *, stopped: Callable[[], bool] = lambda: False) -> Any:
    from secretary.collectors.portal.vision_cua import ask_fara_point

    wake(settings, stopped=stopped)
    if stopped() or on_demand.turned_off(settings):
        raise NotAvailable("stopped or the AI is off")
    _note_use(settings, time.time())
    try:
        result = ask_fara_point(description, png, context_label=context_label, base_url=str(settings.vision_base_url))
        if stopped() or on_demand.turned_off(settings):
            raise NotAvailable("stopped or the AI is off")
        return result
    finally:
        _note_use(settings, time.time())


def let_go(settings: Any) -> bool:
    """End the helper this app started, now."""
    state = server._read_state(settings, "vision")
    if not state:
        return False
    if not running_here(settings):
        server._state_path(settings, "vision").unlink(missing_ok=True)  # it ended itself, or the PC restarted
        return False
    return server.stop_vision(settings)[0] == 0


def _last_used(state: dict[str, Any]) -> float:
    """When it was asked last, else when it was started: one that nobody asked yet has not rested since 1970."""
    try:
        return float(state.get("used") or 0) or datetime.fromisoformat(str(state.get("started"))).timestamp()
    except ValueError:
        return 0.0


def rest(settings: Any, *, clock: Callable[[], float] = time.time) -> bool:
    """Called every minute: end it when nobody asked it anything for a while. True when it was ended."""
    state = server._read_state(settings, "vision")
    if not state or clock() - _last_used(state) < REST_S:
        return False
    return let_go(settings)
