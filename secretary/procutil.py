"""Child processes without a console window.

The desktop app runs the backend as `pythonw` (no console). On Windows every console program it
starts (nvidia-smi, git, a Python helper) would then get its own console window, which flashes up
and vanishes. Pass `**NO_WINDOW` to every subprocess call to prevent that; it is empty elsewhere.
"""
from __future__ import annotations

import subprocess
import sys
from typing import Any

NO_WINDOW: dict[str, Any] = (
    {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
)


def detached_kwargs(*, breakaway: bool = True) -> dict[str, Any]:
    """For a program that must outlive the app (Agent Chrome, the model server): its own process group, no
    console, and on Windows out of the app's job, so closing or restarting the dashboard does not close it."""
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        if breakaway:
            flags |= 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
        return {"creationflags": flags}
    return {"start_new_session": True}
