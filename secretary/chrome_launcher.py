"""Start the agent Chrome so it stays signed in, like everyday Chrome does.

Everyday Chrome keeps you signed in after a restart for two reasons: it opens the same profile folder
every time, and it puts back the previous session ("Continue where you left off"). That second part
matters here: Canvas, Blackboard and Moodle keep you signed in with *session* cookies, which Chrome
throws away on exit unless it restores the last session.

`secretary chrome` starts Chrome with both: a fixed profile folder (`CHROME_PROFILE_DIR`, git-ignored)
and `--restore-last-session`. The owner still signs in by hand. The agent never sees, stores or types a
password, and never handles MFA (logging in stays T3). Chrome encrypts the cookies in that folder
itself (DPAPI on Windows).

`--autostart` puts a small launcher in the Windows Startup folder, so the agent Chrome comes back
after the PC restarts. `--remove-autostart` takes it out again.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from secretary.procutil import NO_WINDOW

AUTOSTART_NAME = "Campus Secretary Chrome.cmd"


def cdp_port(cdp_url: str) -> int:
    """The port of CHROME_CDP_URL (no URL library: this module opens no network connection)."""
    hostport = cdp_url.split("://", 1)[-1].split("/", 1)[0]
    tail = hostport.rsplit(":", 1)[-1] if ":" in hostport else ""
    return int(tail) if tail.isdigit() else 9333


def find_chrome(configured: str = "", *, env: dict[str, str] | None = None,
                exists: Callable[[Path], bool] = Path.is_file,
                which: Callable[[str], str | None] = shutil.which) -> Path | None:
    """The Chrome program: CHROME_PATH if set, else the usual install places."""
    env = os.environ if env is None else env
    if configured.strip():
        p = Path(configured.strip().strip('"'))
        return p if exists(p) else None
    candidates: list[Path] = []
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = env.get(var)
        if base:
            candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    candidates.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    for c in candidates:
        if exists(c):
            return c
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        found = which(name)
        if found:
            return Path(found)
    return None


def chrome_args(chrome: Path, profile_dir: Path, port: int) -> list[str]:
    """The command line: same profile folder every time, previous session (and its cookies) restored.

    The debugging port is bound to 127.0.0.1 only. Chrome 136+ refuses remote debugging on the
    default profile, so a separate folder is required anyway."""
    return [
        str(chrome),
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile_dir.resolve()}",
        "--restore-last-session",
        "--no-first-run",
        "--no-default-browser-check",
    ]


def launch(settings: Any, *, tcp_probe: Callable[[str, int], bool],
           popen: Callable[..., Any] = subprocess.Popen) -> tuple[int, str]:
    """Start the agent Chrome unless it is already running. Returns (exit code, message)."""
    port = cdp_port(settings.chrome_cdp_url)
    if tcp_probe("127.0.0.1", port):
        return 0, f"The agent Chrome is already running (port {port})."
    chrome = find_chrome(settings.chrome_path)
    if chrome is None:
        return 1, ("Chrome was not found. Install Google Chrome, or set CHROME_PATH in .env to "
                   "chrome.exe.")
    profile = Path(settings.chrome_profile_dir)
    first_time = not profile.exists()
    profile.mkdir(parents=True, exist_ok=True)
    popen(chrome_args(chrome, profile, port), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
          stderr=subprocess.DEVNULL, close_fds=True, **NO_WINDOW)
    msg = f"Started the agent Chrome (port {port}, profile {profile.resolve()})."
    if first_time:
        msg += ("\nFirst time: sign in to Canvas, Blackboard and Outlook in that window yourself, and "
                "choose 'Yes' when Microsoft asks 'Stay signed in?'. After that it stays signed in "
                "when Chrome or the PC restarts, as long as you start it with `secretary chrome`.")
    return 0, msg


def startup_folder(env: dict[str, str] | None = None) -> Path | None:
    env = os.environ if env is None else env
    appdata = env.get("APPDATA")
    if not appdata:
        return None
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def autostart_script(chrome: Path, profile_dir: Path, port: int) -> str:
    """A .cmd that starts Chrome directly (no Python), with the same arguments as `secretary chrome`."""
    args = chrome_args(chrome, profile_dir, port)
    quoted = " ".join(f'"{a}"' for a in args)
    return ("@echo off\r\n"
            "rem Campus Secretary: start the agent Chrome at sign-in so Canvas/Blackboard stay signed in.\r\n"
            "rem Remove with: python -m secretary chrome --remove-autostart\r\n"
            f'start "" {quoted}\r\n')


def set_autostart(settings: Any, enable: bool, *, env: dict[str, str] | None = None) -> tuple[int, str]:
    folder = startup_folder(env)
    if folder is None:
        return 1, "Start at sign-in is only available on Windows."
    target = folder / AUTOSTART_NAME
    if not enable:
        if target.exists():
            target.unlink()
            return 0, f"Removed {target}."
        return 0, "Start at sign-in was not set up."
    chrome = find_chrome(settings.chrome_path, env=env)
    if chrome is None:
        return 1, "Chrome was not found. Set CHROME_PATH in .env to chrome.exe."
    profile = Path(settings.chrome_profile_dir)
    profile.mkdir(parents=True, exist_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    target.write_text(autostart_script(chrome, profile, cdp_port(settings.chrome_cdp_url)), encoding="utf-8")
    return 0, f"The agent Chrome now starts when you sign in to Windows ({target})."


def run(settings: Any, *, autostart: bool, remove_autostart: bool,
        tcp_probe: Callable[[str, int], bool]) -> int:
    if remove_autostart:
        code, msg = set_autostart(settings, False)
    elif autostart:
        code, msg = set_autostart(settings, True)
        if code == 0:
            code2, msg2 = launch(settings, tcp_probe=tcp_probe)
            code, msg = code2, msg + "\n" + msg2
    else:
        code, msg = launch(settings, tcp_probe=tcp_probe)
    print(msg, file=sys.stderr if code else sys.stdout)
    return code
