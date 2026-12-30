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
import time
from pathlib import Path
from typing import Any, Callable

from secretary.procutil import NO_WINDOW, detached_kwargs

AUTOSTART_NAME = "Deskside Chrome.cmd"
_OLD_AUTOSTART_NAME = "Campus Secretary Chrome.cmd"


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


def profile_in_use(profile: Path) -> bool:
    """True when a Chrome process already holds this profile folder (Chrome's own lock file is there)."""
    return (profile / "lockfile").exists() or os.path.lexists(profile / "SingletonLock")


def devtools_port(profile: Path) -> int | None:
    """The debugging port Chrome wrote into the profile the last time it opened one (DevToolsActivePort)."""
    try:
        first = (profile / "DevToolsActivePort").read_text(encoding="utf-8").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    return int(first) if first.isdigit() else None


def agent_chrome_pids(profile: Path, *, run: Callable[..., Any] = subprocess.run) -> list[int]:
    """The Chrome processes that use the agent profile folder (never your everyday Chrome, which uses another)."""
    want = str(profile.resolve()).lower().rstrip("\\/")
    pids: list[int] = []
    try:
        if os.name == "nt":
            out = run(["powershell", "-NoProfile", "-Command",
                       "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'chrome.exe' } | "
                       "ForEach-Object { [string]$_.ProcessId + [char]9 + $_.CommandLine }"],
                      capture_output=True, text=True, timeout=20, **NO_WINDOW).stdout or ""
        else:
            out = run(["ps", "-eo", "pid=,args="], capture_output=True, text=True, timeout=20, **NO_WINDOW).stdout or ""
            out = "\n".join("\t".join(line.strip().split(None, 1)) for line in out.splitlines() if line.strip())
    except (OSError, subprocess.SubprocessError):
        return []
    for line in out.splitlines():
        pid, _, cmd = line.partition("\t")
        low = cmd.lower().replace('"', "")
        if pid.strip().isdigit() and "--user-data-dir=" in low:
            used = low.split("--user-data-dir=", 1)[1].split(" --", 1)[0].strip().rstrip("\\/")
            if used == want:
                pids.append(int(pid.strip()))
    return pids


def close_agent_chrome(settings: Any, *, run: Callable[..., Any] = subprocess.run,
                       kill: Callable[[int], None] | None = None) -> int:
    """Close every window of the Agent Chrome (only the processes on its own profile). Returns how many."""
    pids = agent_chrome_pids(Path(settings.chrome_profile_dir), run=run)
    for pid in pids:
        try:
            if kill is not None:
                kill(pid)
            elif os.name == "nt":
                run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20, **NO_WINDOW)
            else:
                os.kill(pid, 15)
        except (OSError, subprocess.SubprocessError):
            pass
    return len(pids)


def why_no_port(profile: Path, port: int, *, exited: bool) -> tuple[str, str]:
    """(problem code, plain message) when Chrome started but the agent connection never opened."""
    other = devtools_port(profile)
    if profile_in_use(profile):
        msg = ("An Agent Chrome window is already open without the agent connection, so the new one handed over to "
               "it and closed. Close every Agent Chrome window (and its icon by the clock), or press "
               "\"Close and restart\", then start it again.")
        if other and other != port:
            msg = (f"An Agent Chrome window is already open, but on port {other}, not {port}. Press \"Close and "
                   "restart\", or set CHROME_CDP_URL to that port.")
        return "profile_in_use", msg
    if exited:
        return "exited", ("Chrome closed straight away and the agent connection did not open. This usually means "
                          "another Chrome window was still closing; wait a few seconds and press Start again.")
    return "slow", (f"Chrome started but the agent connection (port {port}) is not open yet. Wait a few seconds "
                    "and check again.")


def _spawn_detached(popen: Callable[..., Any], args: list[str]) -> Any:
    """Start Agent Chrome on its own, so closing or restarting the dashboard leaves it open and signed in.
    Some launchers keep their children in a job that may not be left: then it starts inside it."""
    try:
        return popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True, **detached_kwargs())
    except OSError:
        return popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True, **detached_kwargs(breakaway=False))


def launch(settings: Any, *, tcp_probe: Callable[[str, int], bool],
           popen: Callable[..., Any] = subprocess.Popen, wait_s: float = 12.0,
           sleep: Callable[[float], None] = time.sleep,
           pids_fn: Callable[[Path], list[int]] | None = None) -> tuple[int, str]:
    """Start the agent Chrome unless it is already running, then wait until its agent connection is open.
    Returns (exit code, message)."""
    pids_fn = pids_fn or agent_chrome_pids
    port = cdp_port(settings.chrome_cdp_url)
    if tcp_probe("127.0.0.1", port):
        return 0, f"The agent Chrome is already running (port {port})."
    chrome = find_chrome(settings.chrome_path)
    if chrome is None:
        return 1, ("Chrome was not found. Install Google Chrome, or set the Chrome program in Settings -> Agent "
                   "Chrome to "
                   "chrome.exe.")
    profile = Path(settings.chrome_profile_dir)
    first_time = not profile.exists()
    profile.mkdir(parents=True, exist_ok=True)
    if profile_in_use(profile):
        if pids_fn(profile):  # a window on this profile is open without the agent connection
            _code, msg = why_no_port(profile, port, exited=True)
            return 1, msg
        for stale in ("lockfile", "SingletonLock"):  # left behind by a crash: Chrome would start fine anyway
            try:
                (profile / stale).unlink()
            except OSError:
                pass
    proc = _spawn_detached(popen, chrome_args(chrome, profile, port))
    waited, exited = 0.0, False
    while not tcp_probe("127.0.0.1", port):
        if waited >= wait_s:
            _code, msg = why_no_port(profile, port, exited=exited)
            return 1, msg
        poll = getattr(proc, "poll", None)
        exited = exited or (poll is not None and poll() is not None)
        sleep(0.5)
        waited += 0.5
    msg = f"Started the agent Chrome (port {port}, profile {profile.resolve()})."
    if first_time:
        msg += ("\nFirst time: sign in to Canvas, Blackboard and Outlook in that window yourself, and "
                "choose 'Yes' when Microsoft asks 'Stay signed in?'. After that it stays signed in "
                "when Chrome or the PC restarts, as long as you start it the same way (Settings -> Agent Chrome).")
    return 0, msg


def status(settings: Any, *, tcp_probe: Callable[[str, int], bool]) -> dict[str, Any]:
    """What the Settings page shows: is the Agent Chrome up, and if not, why."""
    port = cdp_port(settings.chrome_cdp_url)
    profile = Path(settings.chrome_profile_dir)
    running = bool(tcp_probe("127.0.0.1", port))
    folder = startup_folder()
    out: dict[str, Any] = {"running": running, "port": port, "profile": str(profile.resolve()),
                           "chrome_found": find_chrome(settings.chrome_path) is not None,
                           "autostart": (folder / AUTOSTART_NAME).exists() if folder else None,
                           "problem": None, "message": ""}
    if running:
        out["message"] = f"Agent Chrome is open and connected (port {port})."
    elif not out["chrome_found"]:
        out.update(problem="no_chrome", message="Chrome was not found. Install Google Chrome, or set the Chrome program in "
                   "Settings -> Agent Chrome.")
    elif profile.exists() and profile_in_use(profile):
        out["problem"], out["message"] = why_no_port(profile, port, exited=True)
    else:
        out.update(problem="not_running", message="Agent Chrome is not open. Press Start to open it.")
    return out


def restart(settings: Any, *, tcp_probe: Callable[[str, int], bool], **kw: Any) -> tuple[int, str]:
    """Close the Agent Chrome windows (its own profile only) and start it again with the agent connection."""
    closed = close_agent_chrome(settings)
    for _ in range(20):  # give Chrome a moment to let go of the profile
        if not profile_in_use(Path(settings.chrome_profile_dir)):
            break
        time.sleep(0.25)
    code, msg = launch(settings, tcp_probe=tcp_probe, **kw)
    return code, (f"Closed {closed} Agent Chrome process{'es' if closed != 1 else ''}. " if closed else "") + msg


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
            "rem Deskside: start the agent Chrome at sign-in so Canvas/Blackboard stay signed in.\r\n"
            "rem Remove with: python -m secretary chrome --remove-autostart\r\n"
            f'start "" {quoted}\r\n')


def set_autostart(settings: Any, enable: bool, *, env: dict[str, str] | None = None) -> tuple[int, str]:
    folder = startup_folder(env)
    if folder is None:
        return 1, "Start at sign-in is only available on Windows."
    target = folder / AUTOSTART_NAME
    old_target = folder / _OLD_AUTOSTART_NAME
    if not enable:
        removed = False
        for p in (target, old_target):
            if p.exists():
                p.unlink()
                removed = True
        if removed:
            return 0, f"Removed {target}."
        return 0, "Start at sign-in was not set up."
    chrome = find_chrome(settings.chrome_path, env=env)
    if chrome is None:
        return 1, "Chrome was not found. Set the Chrome program in Settings -> Agent Chrome to chrome.exe."
    profile = Path(settings.chrome_profile_dir)
    profile.mkdir(parents=True, exist_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    old_target.unlink(missing_ok=True)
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
