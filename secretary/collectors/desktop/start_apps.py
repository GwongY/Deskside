"""Open an app the owner named, from the Start menu or a shortcut on the desktop. Nothing else can be started: no path, no command.

`Get-StartApps` is Windows' list of what the Start menu shows (name and app id). An app the owner built often has only a
shortcut on the desktop, so those are listed too, with the program each one starts. The planner only ever gives a name;
code looks it up in that list, refuses the kinds in `policy.is_app_name_allowed`, and hands the listed id to Windows.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from typing import Any

from secretary.collectors.desktop.policy import DENIED_PROCESSES, DesktopError, DesktopRefusedError, is_app_name_allowed
from secretary.procutil import NO_WINDOW

# A fixed command: no word of the owner, the model or a page is ever put into it.
_LIST_COMMAND = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                 "$sh = New-Object -ComObject WScript.Shell; "
                 "$own = foreach ($d in [Environment]::GetFolderPath('Desktop'),[Environment]::GetFolderPath('CommonDesktopDirectory')) "
                 "{ if ($d) { Get-ChildItem -LiteralPath $d -Filter *.lnk -ErrorAction SilentlyContinue | ForEach-Object "
                 "{ [pscustomobject]@{ Name=$_.BaseName; AppID=$_.FullName; Target=$sh.CreateShortcut($_.FullName).TargetPath } } } }; "
                 "@(Get-StartApps | Select-Object Name,AppID) + @($own) | Where-Object { $_ } | ConvertTo-Json -Compress")
_cache: list[tuple[str, str]] = []


def _norm(name: str) -> str:
    return " ".join(re.sub(r"[^\w+]+", " ", (name or "").casefold()).split())


def installed_apps() -> list[tuple[str, str]]:
    """(name, app id) of everything in the Start menu; read once, about a second."""
    if _cache or sys.platform != "win32":
        return _cache
    try:
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _LIST_COMMAND],
                              capture_output=True, timeout=20, check=False, **NO_WINDOW)
        rows: Any = json.loads(done.stdout.decode("utf-8", "replace") or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    rows = rows if isinstance(rows, list) else [rows]
    for r in rows:
        if isinstance(r, dict) and _harmless_target(str(r.get("Target") or "")):
            _cache.append((str(r.get("Name") or ""), str(r.get("AppID") or "")))
    return _cache


def open_windows() -> list[tuple[str, str]]:
    """(program, title) of the windows on the screen: an app that is running needs no shortcut to be used."""
    if sys.platform != "win32":
        return []
    from secretary.collectors.desktop.win_uia import Win32DesktopBackend  # noqa: PLC0415

    return [(w.process_name, w.title) for w in Win32DesktopBackend().list_windows()]


def _harmless_target(target: str) -> bool:
    """A shortcut that starts a terminal, a script runner of Windows or an installer is not an app to open."""
    program = re.split(r"[\\/]", target)[-1].casefold()
    return (program not in DENIED_PROCESSES and program not in ("wscript.exe", "cscript.exe", "mshta.exe")
            and not re.search(r"\.(?:bat|cmd|ps1|vbs|js|msi|reg|url)$", program))


def find_app(name: str, apps: Iterable[tuple[str, str]]) -> tuple[str, str] | None:
    """The one Start menu entry with this name; else the only one whose words include it. Never a guess between two."""
    want = _norm(name)
    rows = [(n, i) for n, i in apps if n and i]
    exact = [r for r in rows if _norm(r[0]) == want]
    if exact:
        return exact[0]
    close = [r for r in rows if want and set(want.split()) <= set(_norm(r[0]).split())]
    return close[0] if len(close) == 1 else None


def open_app(name: str, *, apps: Iterable[tuple[str, str]] | None = None, start: Callable[[str], Any] | None = None) -> str:
    """Start the named app and return its Start menu name."""
    ok, why = is_app_name_allowed(name)
    if not ok:
        raise DesktopRefusedError(why)
    found = find_app(name, installed_apps() if apps is None else apps)
    if found is None:
        raise DesktopError(f"I can't find an app called '{name}' in the Start menu or on the desktop. Open it yourself and "
                           "ask me again: I can use a window that is already open.")
    title, app_id = found
    ok, why = is_app_name_allowed(title)
    program = re.split(r"[\\/]", app_id)[-1].casefold()
    if not ok or program in DENIED_PROCESSES or re.search(r"\.(?:bat|cmd|ps1|vbs|js|msi|reg|url)$", program) or "://" in app_id:
        raise DesktopRefusedError(why or f"'{title}' is a kind of app I never open.")
    shortcut = app_id.casefold().endswith(".lnk")
    (start or os.startfile)(app_id if shortcut else f"shell:AppsFolder\\{app_id}")  # type: ignore[attr-defined]
    return title
