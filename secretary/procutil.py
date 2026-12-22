"""Child processes without a console window.

The desktop app runs the backend as `pythonw` (no console). On Windows every console program it
starts (nvidia-smi, git, a Python helper) would then get its own console window, which flashes up
and vanishes. Pass `**NO_WINDOW` to every subprocess call to prevent that; it is empty elsewhere.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

NO_WINDOW: dict[str, Any] = (
    {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
)


SCOUT_PARSER = "--scout-parser"  # desktop/backend_entry.py runs the isolated page parser for this word


def frozen() -> bool:
    """True in the installed app, where one program file holds Python and the app (PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


def app_command(*args: str, python: str | None = None) -> list[str]:
    """The command line for this app's own CLI: `python -m secretary ...`, or the installed program itself."""
    exe = python or sys.executable
    return [exe, *args] if frozen() else [exe, "-m", "secretary", *args]


def app_folder() -> Path:
    """Where `.env` and `data/` live: the repository, or the per-user data folder an installed app is started in."""
    return Path.cwd() if frozen() else Path(__file__).resolve().parents[1]


def own_copy_kwargs() -> dict[str, Any]:
    """For another copy of the installed app that outlives this one: it must unpack its own files, because this
    copy removes the ones it shares when it closes."""
    return {"env": {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}} if frozen() else {}


def detached_kwargs(*, breakaway: bool = True) -> dict[str, Any]:
    """For a program that must outlive the app (Agent Chrome, the model server): its own process group, no
    console, and on Windows out of the app's job, so closing or restarting the dashboard does not close it."""
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        if breakaway:
            flags |= 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
        return {"creationflags": flags}
    return {"start_new_session": True}
