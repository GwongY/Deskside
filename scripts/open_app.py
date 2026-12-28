"""One click: start the local AI model, open the desktop app, and free the graphics card when the app quits.

Run by the "Campus Secretary" desktop shortcut with pythonw, so no console window shows. Windows only.
  pythonw scripts/open_app.py                open the app with its AI
  python  scripts/open_app.py --shortcut     put the shortcut on this user's desktop

A model that is already running is used. One started by hand is left running; one this app loaded is unloaded when
the app quits (and earlier, when nobody has used it for AI_IDLE_MINUTES).
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)  # .env and data/ are found from here

from secretary import settings_edit  # noqa: E402
from secretary.config import Settings  # noqa: E402
from secretary.llm import on_demand, vision  # noqa: E402
from secretary.llm.client import server_status  # noqa: E402
from secretary.procutil import NO_WINDOW  # noqa: E402

NAME = "Campus Secretary"
WINDOW_TITLE = "Campus Secretary (Local Only)"
APP = "campus-secretary-desktop.exe"
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateMutexW.restype = wintypes.HANDLE
_k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_u32.FindWindowW.restype = wintypes.HWND
_u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
_u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.SetForegroundWindow.argtypes = [wintypes.HWND]


def say(text: str, *, ask: bool = False) -> bool:
    """A small Windows message. With `ask`, Yes / No; True for Yes."""
    return _u32.MessageBoxW(None, text, NAME, (0x4 | 0x30 | 0x100) if ask else 0x30) == 6


def show_open_window() -> bool:
    """Bring back the app's window if it is open or hidden in the tray."""
    hwnd = _u32.FindWindowW(None, WINDOW_TITLE)
    if not hwnd:
        return False
    _u32.ShowWindow(hwnd, 5)  # show (it may be hidden in the tray)
    _u32.ShowWindow(hwnd, 9)  # restore (it may be minimised)
    _u32.SetForegroundWindow(hwnd)
    return True


def find_app() -> Path | None:
    built = [ROOT / "desktop" / "src-tauri" / "target" / kind / APP for kind in ("release", "debug")]
    built = [p for p in built if p.is_file()]
    return max(built, key=lambda p: p.stat().st_mtime) if built else None


def start_model(settings: Settings) -> None:
    """Load the AI, hidden (secretary/llm/on_demand.py), and ask first when something else is using the card."""
    if on_demand.turned_off(settings):
        return  # the owner turned the AI off in Settings: it stays off
    if server_status(settings.llm_base_url)["up"] or on_demand.running_here(settings):
        on_demand.keep(settings)
        return
    if on_demand.gpu_in_use(quiet=False) and not say(
            "The graphics card is busy, perhaps with a game or another AI chat. Starting this app's AI as well could "
            "slow the PC down.\n\nStart the AI anyway? (No opens the app without it.)", ask=True):
        return
    if not on_demand.start(settings):
        say(f"The app will open without its AI: press Get the AI in Settings, AI.")


def make_shortcut() -> int:
    """The desktop folder comes from Windows, because OneDrive may have moved it."""
    ps = ("$d=[Environment]::GetFolderPath('Desktop');$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
          "(Join-Path $d ($env:CS_NAME+'.lnk')));$s.TargetPath=$env:CS_PY;$s.Arguments=$env:CS_ARGS;"
          "$s.WorkingDirectory=$env:CS_ROOT;$s.IconLocation=$env:CS_ICON;"
          "$s.Description='Open Campus Secretary with its local AI';$s.Save();$s.FullName")
    env = {**os.environ, "CS_NAME": NAME, "CS_PY": str(ROOT / ".venv" / "Scripts" / "pythonw.exe"),
           "CS_ARGS": f'"{Path(__file__).resolve()}"', "CS_ROOT": str(ROOT),
           "CS_ICON": str(ROOT / "desktop" / "src-tauri" / "icons" / "icon.ico")}
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, capture_output=True, text=True, **NO_WINDOW)
    print((r.stdout or r.stderr).strip())
    return r.returncode


def main() -> int:
    if "--shortcut" in sys.argv[1:]:
        return make_shortcut()
    if show_open_window():
        return 0
    _mutex = _k32.CreateMutexW(None, True, "CampusSecretaryLauncher")  # held until this script ends
    if ctypes.get_last_error() == 183:  # a second click while the first is still opening
        return 0
    app = find_app()
    if app is None:
        say("The app window is not built yet. See desktop/README.md (cargo tauri build).")
        return 1
    settings = Settings()
    settings_edit.apply_overrides_from_db(settings)
    start_model(settings)
    started, code = time.monotonic(), 0
    child_env = {**os.environ, "SECRETARY_PROJECT_ROOT": str(ROOT)}
    # Hand valid local AI file paths to the frozen desktop app when not already set in its environment.
    for env_key, attr in (
        ("LLAMA_SERVER_BIN", "llama_server_bin"),
        ("LLM_MODEL_FILE", "llm_model_file"),
        ("LLM_LORA_FILES", "llm_lora_files"),
        ("VISION_MODEL_FILE", "vision_model_file"),
        ("VISION_MMPROJ_FILE", "vision_mmproj_file"),
    ):
        val = str(getattr(settings, attr, "") or "").strip()
        if not val or child_env.get(env_key):
            continue
        if attr == "llm_lora_files":
            parts = [p.strip() for p in val.split(",") if p.strip()]
            if parts and all(Path(p).is_file() for p in parts):
                child_env[env_key] = val
        elif Path(val).is_file():
            child_env[env_key] = val
    try:
        code = subprocess.Popen([str(app)], cwd=ROOT, env=child_env).wait()
    finally:
        if on_demand.read_state(settings).get("reason") != on_demand.READ:  # else a background read still needs it
            on_demand.stop(settings)
        vision.let_go(settings)
    if code and time.monotonic() - started < 15:  # after unloading: this message waits for a click
        say("The app closed right after it started. Try again, or run: secretary doctor")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
