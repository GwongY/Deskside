"""Load the local AI only when there is work, and unload it when nobody uses it (docs/BACKGROUND_SPEC.md).

The checks that run all day (mail, sites, reminders) need no model. A big model fills the graphics card for as long as
it is loaded, so the background program loads it to read waiting messages, and the app loads it to chat. The bot, the
dashboard and the desktop shortcut share one note, data/ai-on-demand.json, so any of them can unload it later.

- Start: Strata's own start file for LLM_MODEL when it exists, else llama-server (secretary/llm/server.py).
- Only a model started here is ever stopped. One started by hand (Strata, LM Studio) is used and left alone.
- Last use = the newest finished call in run_log or the newest line in the model's log, so a chat in any process counts.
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
LOG_NAME = "strata-start.log"
MIN_FREE_GPU_MIB = 6000  # less than this: a game or another model is using the card
QUIET_GPU_PERCENT = 40  # background work also waits while something is working the card this hard
READY_WAIT_S = 600.0  # the first load after a restart took about four minutes on the owner's PC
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


def start_file(settings: Any) -> Path | None:
    """Strata's start file for LLM_MODEL, if Strata installed one."""
    base, name = os.environ.get("LOCALAPPDATA"), str(getattr(settings, "llm_model", "") or "")
    if os.name != "nt" or not base or not name or any(c in name for c in "\\/:"):
        return None
    p = Path(base) / "Strata" / "install" / f"run-{name}.bat"
    return p if p.is_file() else None


def available(settings: Any) -> bool:
    """True when this app can load the model by itself. Otherwise everything works as it did before."""
    if not getattr(settings, "ai_on_demand", True):
        return False
    return start_file(settings) is not None or not server.missing(settings, experts=False)


def gpu(run: Callable[..., Any] = subprocess.run) -> tuple[int, int] | None:
    """(free MiB, busy percent) of the first graphics card; None when it cannot be read."""
    try:
        out = run(["nvidia-smi", "--query-gpu=memory.free,utilization.gpu", "--format=csv,noheader,nounits"],
                  capture_output=True, text=True, timeout=10, **NO_WINDOW).stdout
        free, busy = (int(x) for x in out.strip().splitlines()[0].split(","))
        return free, busy
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def gpu_in_use(*, quiet: bool, probe: Callable[[], tuple[int, int] | None] = gpu) -> bool:
    """Is something else using the card? `quiet`: background work, which also waits while the card is working hard."""
    got = probe()
    return got is not None and (got[0] < MIN_FREE_GPU_MIB or (quiet and got[1] >= QUIET_GPU_PERCENT))


def _process_name(pid: int) -> str:
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True,
                             timeout=10, **NO_WINDOW).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.split('","')[0].strip().strip('"').casefold() if f'"{pid}"' in out else ""


def _is_ours(state: dict[str, Any]) -> bool:
    """The noted process is still the start file's own cmd.exe (Windows reuses process ids after a restart)."""
    pid = int(state.get("pid") or 0)
    return pid > 0 and _process_name(pid) == "cmd.exe"


def running_here(settings: Any) -> bool:
    """A model this app loaded is running or still loading."""
    state = read_state(settings)
    if not state:
        return False
    if state.get("kind") == "llama":
        return bool(server.status(settings).get("started_here"))
    return _is_ours(state)


def start(settings: Any, *, reason: str = CHAT, popen: Callable[..., Any] = subprocess.Popen,
          probe: Callable[..., dict[str, Any]] = server_status, clock: Callable[[], float] = time.time) -> bool:
    """Load the model unless one is up or loading. Returns True when it is up, loading or was just started."""
    st = probe(settings.llm_base_url)
    if st.get("up") or st.get("error") == "loading" or running_here(settings):
        if reason == CHAT:
            keep(settings)
        return True
    note: dict[str, Any] = {"reason": reason, "started": clock(), "ready": None}
    bat = start_file(settings)
    if bat is None:
        code, _msg = server.start(settings, experts=False, popen=popen, probe=probe)
        if code == 0:
            _write_state(settings, {**note, "kind": "llama"})
        return code == 0
    log = _path(settings).parent / LOG_NAME
    log.parent.mkdir(parents=True, exist_ok=True)
    # One hidden console shared by everything the start file runs, in its own group and (where Windows allows it) out
    # of the caller's job, so closing the app or the bot does not end a load that the other one is waiting for.
    base = NO_WINDOW.get("creationflags", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    with log.open("wb") as out:
        for flags in (base | 0x01000000, base):  # CREATE_BREAKAWAY_FROM_JOB first
            try:
                proc = popen(["cmd.exe", "/d", "/c", str(bat)], stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT, creationflags=flags)
                break
            except OSError:
                continue
        else:
            return False
    _write_state(settings, {**note, "kind": "strata", "pid": int(proc.pid)})
    return True


def wake_for_chat(settings: Any) -> bool:
    """The owner wrote something: load the model for the next answers (this one falls back to keywords). Not after
    they turned the AI off themselves, and not while a game or another model is using the card."""
    try:
        if not available(settings) or _off_path(settings).exists():
            return False
        if running_here(settings):
            keep(settings)
            return True
        if server_status(settings.llm_base_url).get("up") or gpu_in_use(quiet=False):
            return False
        return start(settings, reason=CHAT)
    except Exception:  # noqa: BLE001 - loading the model must never break a chat message
        return False


def _off_path(settings: Any) -> Path:
    return _path(settings).with_name("ai-turned-off")


def set_owner_off(settings: Any, off: bool) -> None:
    """Turn off in Settings: chat does not load it again until Turn on or the desktop shortcut. Reading times still do."""
    p = _off_path(settings)
    if off:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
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


def stop(settings: Any, *, run: Callable[..., Any] = subprocess.run) -> bool:
    """Unload the model this app loaded. A model started elsewhere is never touched. True when one was stopped."""
    state = read_state(settings)
    if not state:
        return False
    stopped = False
    if state.get("kind") == "llama":
        stopped = bool(server.status(settings).get("started_here")) and server.stop(settings)[0] == 0
    elif _is_ours(state):
        try:
            run(["taskkill", "/PID", str(int(state["pid"])), "/T", "/F"], capture_output=True, timeout=30, **NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return False  # the note stays, so the next check tries again
        stopped = True
    _path(settings).unlink(missing_ok=True)
    return stopped


def last_used(settings: Any, state: dict[str, Any]) -> float:
    """When the model was last busy (seconds since 1970): ready, a finished call, or a line in its log."""
    newest = float(state.get("ready") or state.get("started") or 0)
    if state.get("kind") == "strata":
        try:
            newest = max(newest, (_path(settings).parent / LOG_NAME).stat().st_mtime)
        except OSError:
            pass
    try:
        conn = sqlite3.connect(f"{Path(settings.db_path).resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT finished FROM run_log WHERE error IS NULL ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            conn.close()
        if row and row[0]:
            done = datetime.fromisoformat(row[0])
            newest = max(newest, (done if done.tzinfo else done.replace(tzinfo=timezone.utc)).timestamp())
    except (sqlite3.Error, ValueError):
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
