"""Load the local AI only when there is work, and unload it when nobody uses it (docs/BACKGROUND_SPEC.md).

The checks that run all day (mail, sites, reminders) need no model. The model holds graphics memory for as long as
it is loaded, so the background program loads it to read waiting messages, and the app loads it to chat. The bot, the
dashboard and the desktop shortcut share one note, data/ai-on-demand.json, so any of them can unload it later.

- Start: llama-server with the model file and program set in Settings (secretary/llm/server.py).
- Only a model started here is ever stopped. One started by hand is used and left alone.
- Last use = the newest finished call in run_log, so a chat in any process counts.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from secretary.llm import server
from secretary.llm.client import server_status
from secretary.procutil import NO_WINDOW

STATE_NAME = "ai-on-demand.json"
MIN_FREE_GPU_MIB = 6000  # less than this: a game or another model is using the card
QUIET_GPU_PERCENT = 40  # background work also waits while something is working the card this hard
READY_WAIT_S = 600.0  # a first load from a slow disk can take minutes
CHAT_WAIT_S = 60.0  # a chat message waits this long for a resting model (about 20 s on the owner's PC)
READ, CHAT = "read", "chat"  # why it was loaded: a background read unloads it at once, a chat when it is idle


def _path(settings: Any) -> Path:
    return Path(settings.db_path).parent / STATE_NAME


def read_state(settings: Any) -> dict[str, Any]:
    try:
        out = json.loads(_path(settings).read_text(encoding="utf-8"))
        return out if isinstance(out, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(settings: Any, state: dict[str, Any]) -> None:
    p = _path(settings)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, p)


def available(settings: Any) -> bool:
    """True when this app can load the model by itself. Otherwise everything works as it did before."""
    if not getattr(settings, "ai_on_demand", True):
        return False
    return not server.missing(settings, experts=False)


def gpu(run: Callable[..., Any] = subprocess.run) -> tuple[int, int] | None:
    """(free MiB, busy percent) of the first graphics card; None when it cannot be read."""
    try:
        out = run(["nvidia-smi", "--query-gpu=memory.free,utilization.gpu", "--format=csv,noheader,nounits"],
                  capture_output=True, text=True, timeout=10, **NO_WINDOW).stdout
        free, busy = (int(x) for x in out.strip().splitlines()[0].split(","))
        return free, busy
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def gpu_in_use(*, quiet: bool, probe: Callable[[], tuple[int, int] | None] | None = None,
               sleep: Callable[[float], None] = time.sleep) -> bool:
    """Is something else using the card? `quiet`: background work, which also waits while the card is working hard
    (in three looks in a row, because opening a window alone can show 100% for a moment)."""
    for look in range(3):
        got = (probe or gpu)()
        if got is None:
            return False
        if got[0] < MIN_FREE_GPU_MIB:
            return True
        if not quiet or got[1] < QUIET_GPU_PERCENT:
            return False
        if look < 2:
            sleep(2.0)
    return True


def _process_name(pid: int) -> str:
    if os.name != "nt":
        try:
            out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, timeout=10,
                                 **NO_WINDOW).stdout or ""
        except (OSError, subprocess.SubprocessError):
            return ""
        return out.strip().rsplit("/", 1)[-1].casefold()
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True,
                             timeout=10, **NO_WINDOW).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.split('","')[0].strip().strip('"').casefold() if f'"{pid}"' in out else ""


def running_here(settings: Any) -> bool:
    """A model this app loaded is running or still loading (Windows reuses process ids after a restart, so the
    program's name is checked too)."""
    pid = server.started_pid(settings)
    return bool(read_state(settings)) and pid > 0 and _process_name(pid) in ("llama-server.exe", "llama-server")


def start(settings: Any, *, reason: str = CHAT, experts: bool | None = None,
          popen: Callable[..., Any] = subprocess.Popen, probe: Callable[..., dict[str, Any]] = server_status,
          clock: Callable[[], float] = time.time) -> bool:
    """Load the model unless one is up or loading. Returns True when it is up, loading or was just started.
    `experts`: None = with the campus experts when their files and steps are set up, else the base model."""
    st = probe(settings.llm_base_url)
    if st.get("up") or st.get("error") == "loading" or running_here(settings):
        if reason == CHAT:
            keep(settings)
        return True
    if experts is None:
        experts = not server.missing(settings, experts=True)
    if server.start(settings, experts=experts, popen=popen, probe=probe)[0] != 0:
        return False
    _write_state(settings, {"reason": reason, "started": clock(), "ready": None})
    return True


def wake_for_chat(settings: Any) -> bool:
    """The owner wrote something, or holds the talk key: load the model. Not after
    they turned the AI off themselves, and not while a game or another model is using the card."""
    try:
        if not available(settings) or _off_path(settings).exists():
            return False
        if running_here(settings):
            keep(settings)
            return True
        if server_status(settings.llm_base_url).get("up"):
            return False
        from secretary.llm import vision

        vision.let_go(settings)  # the AI itself comes first when both want the graphics memory
        if gpu_in_use(quiet=False):
            return False
        return start(settings, reason=CHAT)
    except Exception:  # noqa: BLE001 - loading the model must never break a chat message
        return False


def wake_and_wait(settings: Any, *, timeout_s: float = CHAT_WAIT_S) -> bool:
    """The same for a message that needs its answer now: it waits until the model answers, instead of being read by
    keywords because the model was resting."""
    return wake_for_chat(settings) and wait_ready(settings, timeout_s=timeout_s, sleep=lambda _s: time.sleep(0.5))


def turned_off(settings: Any) -> bool:
    """The owner turned it off (it is not only resting)."""
    return _off_path(settings).exists()


def _off_path(settings: Any) -> Path:
    return _path(settings).with_name("ai-turned-off")


def set_owner_off(settings: Any, off: bool) -> None:
    """The AI switch in Settings. Off holds everywhere until it is turned on again: chat, reading times, talking and
    the desktop shortcut. New mail waits unread."""
    p = _off_path(settings)
    if off:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
        from secretary.llm import vision

        vision.let_go(settings)  # one switch for everything the AI uses
    else:
        p.unlink(missing_ok=True)


def keep(settings: Any) -> None:
    """Someone is chatting: a model loaded for a background read now stays until it is idle."""
    state = read_state(settings)
    if state and state.get("reason") != CHAT:
        _write_state(settings, {**state, "reason": CHAT})


def wait_ready(settings: Any, *, timeout_s: float = READY_WAIT_S, probe: Callable[..., dict[str, Any]] = server_status,
               here: Callable[[Any], bool] = running_here, sleep: Callable[[float], None] = time.sleep,
               clock: Callable[[], float] = time.monotonic) -> bool:
    """Wait until the model answers. False when it did not in time, or when its program ended."""
    end = clock() + timeout_s
    while True:
        st = probe(settings.llm_base_url)
        if st.get("up"):
            return True
        if clock() >= end or (st.get("error") != "loading" and not here(settings)):
            return False
        sleep(3.0)


def stop(settings: Any, *, stop_server: Callable[[Any], tuple[int, str]] = server.stop) -> bool:
    """Unload the model this app loaded. A model started elsewhere is never touched. True when one was stopped."""
    if not read_state(settings):
        return False
    if not running_here(settings):
        _path(settings).unlink(missing_ok=True)
        return False
    if stop_server(settings)[0] != 0:
        return False  # the note stays, so the next check tries again
    _path(settings).unlink(missing_ok=True)
    return True


def last_used(settings: Any, state: dict[str, Any]) -> float:
    """When the model was last busy (seconds since 1970): ready, or a finished call."""
    newest = float(state.get("ready") or state.get("started") or 0)
    try:
        from secretary.store import db as campus_db, vault_lock

        db_p = Path(settings.db_path)
        if vault_lock.is_passphrase_mode(db_p.parent):
            if vault_lock.is_locked(db_p.parent):
                return newest
            conn = campus_db.connect(db_p)
        else:
            conn = sqlite3.connect(f"{db_p.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT finished FROM run_log WHERE error IS NULL ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            conn.close()
        if row and row[0]:
            done = datetime.fromisoformat(row[0])
            newest = max(newest, (done if done.tzinfo else done.replace(tzinfo=timezone.utc)).timestamp())
    except (sqlite3.Error, ValueError, RuntimeError):
        pass
    return newest


def tick(settings: Any, *, hold: bool = False, probe: Callable[..., dict[str, Any]] = server_status,
         clock: Callable[[], float] = time.time, here: Callable[[Any], bool] = running_here,
         stop_fn: Callable[[Any], bool] = stop) -> str:
    """Called every minute by the bot and the dashboard: unload the model once it is idle. Returns what it saw."""
    state = read_state(settings)
    if not state or not getattr(settings, "ai_on_demand", True):
        return "none"
    if not here(settings):  # it crashed, or the PC restarted: forget it
        _path(settings).unlink(missing_ok=True)
        return "gone"
    if not probe(settings.llm_base_url).get("up"):
        if clock() - float(state.get("started") or 0) > 2 * READY_WAIT_S:  # never became ready
            stop_fn(settings)
            return "stopped"
        return "loading"
    if not state.get("ready"):
        _write_state(settings, {**read_state(settings), "ready": clock()})
        return "ready"
    if hold:
        return "held"
    if clock() - last_used(settings, state) >= max(5, int(settings.ai_idle_minutes)) * 60:
        stop_fn(settings)
        return "stopped"
    return "in use"
