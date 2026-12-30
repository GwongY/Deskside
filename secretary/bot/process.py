"""Start and stop the Discord bot from the dashboard (Settings -> Discord bot), so nobody needs a command line.

It runs this same app (`python -m secretary bot`) as its own process, so closing or restarting the dashboard leaves
the bot running. Its process id is kept in data/discord-bot.json; Stop only closes a bot started here. A bot started
in a terminal is seen through its database lock and left alone (the page says to close that window).
"""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from secretary.procutil import NO_WINDOW, app_command, app_folder, detached_kwargs, own_copy_kwargs

STATE_NAME = "discord-bot.json"
LOG_NAME = "discord-bot.log"
AUTOSTART_NAME = "Deskside background.cmd"
_OLD_AUTOSTART_NAME = "Campus Secretary background.cmd"
MAC_AGENT = "app.campus-secretary.background"  # the macOS login item


def _state_path(settings: Any) -> Path:
    return Path(settings.db_path).parent / STATE_NAME


def _read_state(settings: Any) -> dict[str, Any]:
    try:
        return json.loads(_state_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _alive(pid: int) -> bool:
    from secretary.llm.server import _alive as alive

    return alive(pid)


def _lock_held(settings: Any) -> bool:
    """True when some bot holds this database's bot lock (one started here or in a terminal)."""
    from secretary.store.instance_lock import DatabaseInUse, acquire_db_lock

    try:
        lock = acquire_db_lock(settings.db_path, role="bot")
    except DatabaseInUse:
        return True
    except OSError:
        return False
    lock.release()
    return False


def missing(settings: Any) -> list[str]:
    out = []
    if not str(getattr(settings, "discord_bot_token", "") or "").strip():
        out.append("the bot token (paste it below, under Bot token)")
    return out


def status(settings: Any, *, alive: Callable[[int], bool] = _alive,
           lock_held: Callable[[Any], bool] = _lock_held) -> dict[str, Any]:
    state = _read_state(settings)
    pid = int(state.get("pid") or 0)
    mine = bool(pid) and alive(pid)
    running = mine or lock_held(settings)
    need = missing(settings)
    mode = str(state.get("mode") or ("discord" if not need else "local"))
    if running and mine:
        msg = ("The Discord bot is running. It keeps running when you close the dashboard."
               if mode == "discord"
               else "Running in the background. Reminders come as Windows notifications.")
    elif running:
        msg = "A Discord bot is running, started outside the dashboard (for example in a terminal). Close it there."
    elif need:
        msg = "The Discord bot is off. It needs a bot token (paste it below)."
    else:
        msg = "The Discord bot is off. Press Start to run it."
    return {"running": running, "started_here": mine, "can_start": not running, "missing": need,
            "mode": mode, "message": msg, "log": str(_state_path(settings).parent / LOG_NAME) if state else None}


def discord_running(settings: Any) -> bool:
    """A bot that can send Discord messages and run watches; the background part without Discord does neither."""
    st = status(settings)
    return bool(st["running"]) and st["mode"] == "discord"


def _quiet_python(python: str | None = None) -> str:
    exe = python or sys.executable
    if os.name == "nt" and exe.lower().endswith("python.exe"):
        quiet = exe[:-len("python.exe")] + "pythonw.exe"  # no console window for the bot
        if Path(quiet).is_file():
            return quiet
    return exe


def _mac_agent() -> Path | None:
    """The login item file on a Mac; None elsewhere."""
    return Path.home() / "Library" / "LaunchAgents" / f"{MAC_AGENT}.plist" if sys.platform == "darwin" else None


def _set_mac_agent(target: Path, enable: bool, python: str | None) -> tuple[int, str]:
    if not enable:
        target.unlink(missing_ok=True)
        return 0, "It no longer starts when you sign in to your Mac."
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(plistlib.dumps({
        "Label": MAC_AGENT, "ProgramArguments": app_command("background", python=python),
        "WorkingDirectory": str(app_folder()), "RunAtLoad": True,
        "AbandonProcessGroup": True}))  # `background` starts the bot and ends; the bot must stay
    return 0, "It now starts when you sign in to your Mac."


def autostart_on(*, env: dict[str, str] | None = None) -> bool | None:
    """Does the background part start at Windows sign-in? None where that is not possible."""
    from secretary.chrome_launcher import startup_folder

    agent = _mac_agent()
    if agent is not None:
        return agent.exists()
    folder = startup_folder(env)
    return None if folder is None else ((folder / AUTOSTART_NAME).exists() or (folder / _OLD_AUTOSTART_NAME).exists())


def set_autostart(enable: bool, *, env: dict[str, str] | None = None, python: str | None = None) -> tuple[int, str]:
    """One small file in the Windows Startup folder (a login item on a Mac) that runs `secretary background`. Remove it to undo."""
    from secretary.chrome_launcher import startup_folder

    agent = _mac_agent()
    if agent is not None:
        return _set_mac_agent(agent, enable, python)
    folder = startup_folder(env)
    if folder is None:
        return 1, "Start at sign-in is only available on Windows and Mac."
    target = folder / AUTOSTART_NAME
    old_target = folder / _OLD_AUTOSTART_NAME
    if not enable:
        target.unlink(missing_ok=True)
        old_target.unlink(missing_ok=True)
        return 0, "It no longer starts when you sign in to Windows."
    folder.mkdir(parents=True, exist_ok=True)
    old_target.unlink(missing_ok=True)
    command = app_command("background", python=_quiet_python(python))
    target.write_text("@echo off\r\nchcp 65001 >nul\r\n"
                      "rem Deskside: mail checks and reminders in the background, without the AI loaded.\r\n"
                      "rem Turn off in Settings, or delete this file.\r\n"
                      f'start "" /D "{app_folder()}" "{command[0]}" {" ".join(command[1:])}\r\n',
                      encoding="utf-8", newline="")
    return 0, "It now starts when you sign in to Windows."


def start(settings: Any, *, popen: Callable[..., Any] = subprocess.Popen, alive: Callable[[int], bool] = _alive,
          lock_held: Callable[[Any], bool] = _lock_held, python: str | None = None) -> tuple[int, str]:
    st = status(settings, alive=alive, lock_held=lock_held)
    if st["running"]:
        return 1, "It is already running." if st["missing"] else "The Discord bot is already running."
    use_local = bool(st["missing"])
    path = _state_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    args = app_command("background-worker" if use_local else "bot", python=_quiet_python(python))
    root = str(app_folder())
    log = open(path.parent / LOG_NAME, "ab")  # noqa: SIM115 - handed to the child process
    try:
        try:  # its own process: closing the dashboard leaves the worker running (Stop closes it)
            proc = popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, cwd=root,
                         close_fds=True, **own_copy_kwargs(), **detached_kwargs())
        except OSError:
            proc = popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, cwd=root,
                         close_fds=True, **own_copy_kwargs(), **detached_kwargs(breakaway=False))
    finally:
        log.close()
    path.write_text(json.dumps({"pid": int(getattr(proc, "pid", 0) or 0),
                                "mode": "local" if use_local else "discord",
                                "started": datetime.now().astimezone().isoformat(timespec="seconds")}),
                    encoding="utf-8")
    if use_local:
        return 0, "It is starting. Reminders come as Windows notifications."
    return 0, "Starting the Discord bot. It is ready when it answers a DM (about 10 seconds)."


def stop(settings: Any, *, alive: Callable[[int], bool] = _alive, kill: Callable[[int], None] | None = None,
         lock_held: Callable[[Any], bool] = _lock_held, wait_s: float = 10.0,
         sleep: Callable[[float], None] = time.sleep) -> tuple[int, str]:
    state = _read_state(settings)
    pid = int(state.get("pid") or 0)
    if not pid or not alive(pid):
        _state_path(settings).unlink(missing_ok=True)
        if lock_held(settings):
            return 1, "This Discord bot was not started from the dashboard. Close the window it runs in."
        return 0, "The Discord bot is not running."
    try:
        if kill is not None:
            kill(pid)
        elif os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20, **NO_WINDOW)
        else:
            os.kill(pid, 15)
    except (OSError, subprocess.SubprocessError):
        return 1, "Could not stop the Discord bot. Close it in Task Manager (python)."
    waited = 0.0
    while alive(pid) and waited < wait_s:
        sleep(0.5)
        waited += 0.5
    _state_path(settings).unlink(missing_ok=True)
    from secretary.llm import on_demand

    if on_demand.read_state(settings).get("reason") == on_demand.READ:
        on_demand.stop(settings)  # it was loading or reading: nobody else would unload the AI
    return 0, "Stopped the Discord bot."


def resume_after_restart(settings: Any, *, alive: Callable[[int], bool] = _alive,
                         lock_held: Callable[[Any], bool] = _lock_held,
                         popen: Callable[..., Any] = subprocess.Popen) -> bool:
    """When the dashboard starts: a bot started here and never stopped with Stop, but gone now, starts again.
    Stop removes the note, so a bot the owner stopped stays stopped. True when it was started again."""
    state = _read_state(settings)
    pid = int(state.get("pid") or 0)
    if not state or (pid and alive(pid)) or lock_held(settings):
        return False
    _state_path(settings).unlink(missing_ok=True)  # the old note names a process that is gone
    code, _msg = start(settings, popen=popen, alive=alive, lock_held=lock_held)
    return code == 0

