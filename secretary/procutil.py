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
