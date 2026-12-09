"""The desktop app runs the backend as pythonw: every child process must be started without a console
window, or Windows flashes one up each time (nvidia-smi on every telemetry tick did exactly that)."""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

from secretary.dashboard import data as dashboard_data
from secretary.procutil import NO_WINDOW

SECRETARY = Path(__file__).resolve().parents[1] / "secretary"
SPAWNING = {"run", "call", "check_call", "check_output", "Popen"}


def _passes_no_window(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg is None and isinstance(kw.value, ast.Name) and kw.value.id == "NO_WINDOW":
            return True  # **NO_WINDOW
        if kw.arg == "creationflags":
            return True
    return False


def test_every_subprocess_call_hides_its_console_window():
    missing = []
    for path in SECRETARY.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess"
                    and node.func.attr in SPAWNING and not _passes_no_window(node)):
                missing.append(f"{path.relative_to(SECRETARY.parent)}:{node.lineno}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in {"system", "popen"} \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "os":
                missing.append(f"{path.relative_to(SECRETARY.parent)}:{node.lineno} (os.{node.func.attr})")
    assert missing == [], "subprocess calls without **NO_WINDOW:\n" + "\n".join(missing)


def test_no_window_flag_is_windows_only():
    if sys.platform == "win32":
        assert NO_WINDOW == {"creationflags": subprocess.CREATE_NO_WINDOW}
    else:
        assert NO_WINDOW == {}


def test_gpu_probe_is_cached_between_telemetry_ticks(monkeypatch):
    calls = []

    def fake_gpu():
        calls.append(1)
        return {"available": True, "gpu": "Test GPU", "used_mb": 1, "total_mb": 2}

    clock = [1000.0]
    monkeypatch.setattr(dashboard_data.time, "monotonic", lambda: clock[0])
    col = dashboard_data.Collector(settings=None, bus=None, gpu_fn=fake_gpu)
    for _ in range(10):
        assert col._gpu() == {"name": "Test GPU", "used_mb": 1, "total_mb": 2}
    assert len(calls) == 1
    clock[0] += dashboard_data.GPU_TTL_S + 0.1
    col._gpu()
    assert len(calls) == 2
