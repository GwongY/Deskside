"""Looking around this PC: space, files, running programs, the PC itself and its network. Reads only, no model.

File contents are never opened here, only names, sizes and dates."""
from __future__ import annotations

import csv
import io
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from secretary.pc import places
from secretary.procutil import NO_WINDOW

KINDS: dict[str, frozenset[str]] = {k: frozenset(v.split()) for k, v in {
    "document": ".pdf .doc .docx .odt .rtf .txt .md .pages",
    "pdf": ".pdf",
    "photo": ".jpg .jpeg .png .heic .webp .gif .bmp .tif .tiff",
    "video": ".mp4 .mov .mkv .avi .webm .m4v .wmv",
    "music": ".mp3 .m4a .wav .flac .aac .ogg .wma",
    "spreadsheet": ".xlsx .xls .csv .ods .numbers",
    "slides": ".pptx .ppt .odp .key",
    "zip": ".zip .rar .7z .tar .gz",
}.items()}
# Opened in their usual app. Anything else (a program, a script, a shortcut, an Office file with macros) is only shown in its folder.
OPENABLE = frozenset().union(*KINDS.values(), {".log", ".json", ".xml", ".ics", ".epub"})
FIND_SECONDS, SIZE_SECONDS = 10.0, 25.0
_BIG = 50_000_000


@dataclass(frozen=True)
class Found:
    path: Path
    is_dir: bool
    size: int
    changed: datetime
    cloud: bool = False


@lru_cache(maxsize=4096)
def _fold(text: str) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", unicodedata.normalize("NFKC", text or "").casefold()).split())


def _matches(name: str, words: str) -> int:
    """0 no, 1 every word is in the name, 2 it starts with them, 3 it is them. Short Latin words must stand alone."""
    folded, want = _fold(name), _fold(words)
    if not want:
        return 0
    if want in (folded, _fold(Path(name).stem)):
        return 3
    own = folded.split()
    for w in want.split():
        if w.isascii() and len(w) <= 3:
            if w not in own:
                return 0
        elif w not in folded:
            return 0
    return 2 if folded.startswith(want) else 1


def _found(e: os.DirEntry[str], st: os.stat_result, is_dir: bool) -> Found:
    return Found(Path(e.path), is_dir, 0 if is_dir else st.st_size, datetime.fromtimestamp(st.st_mtime).astimezone(), places.in_cloud(st))


def _roots(folder: Path | None) -> list[Path]:
    return [folder] if folder else [places.home(), *places.drives()]


def _kind_fits(name: str, is_dir: bool, kind: str) -> bool:
    if kind == "folder":
        return is_dir
    return kind in ("", "any") or (not is_dir and os.path.splitext(name)[1].casefold() in KINDS.get(kind, frozenset()))


def find(names: list[str], *, kind: str = "any", folder: Path | None = None, newer: datetime | None = None,
         limit: int = 8, seconds: float = FIND_SECONDS) -> tuple[list[Found], bool]:
    """Files and folders whose name holds the words. The first of `names` is the owner's own; the others are the model's
    guesses at what the file may be called, and rank below it. With no name: the newest of that kind. True = not all was seen."""
    stop, hits, seen = places.Stop(seconds), [], set()
    names, after = [n for n in names if _fold(n)], newer.timestamp() if newer else 0.0
    for root in _roots(folder):
        if hits and not root.is_relative_to(places.home()) and root.anchor != places.home().anchor:
            break  # found on the main drive: the other drives can take minutes
        for e, st, is_dir, _private in places.walk(root, stop):
            if (after and st.st_mtime < after) or (is_dir and not names) or not _kind_fits(e.name, is_dir, kind):
                continue
            ranks = [_matches(e.name, n) + (3 if i == 0 else 0) for i, n in enumerate(names) if _matches(e.name, n)]
            best = max(ranks, default=0 if names else 1)
            if not best or e.path in seen:
                continue
            seen.add(e.path)
            hits.append((best, st.st_mtime, _found(e, st, is_dir)))
    hits.sort(key=lambda h: (-h[0], -h[1]))
    return [h[2] for h in hits[:limit]], stop.early


def is_exact(found: Found, name: str) -> bool:
    return _matches(found.path.name, name) == 3


def list_folder(folder: Path, *, limit: int = 15) -> tuple[list[Found], int]:
    """The newest things directly in a folder, and how many there are in all."""
    rows: list[Found] = []
    for e in os.scandir(folder):
        try:
            st = e.stat(follow_symlinks=False)
            if places.is_private(Path(e.path)) or places._attributes(st) & 0x2 or places.is_link(e):
                continue
            rows.append(_found(e, st, e.is_dir(follow_symlinks=False)))
        except OSError:
            continue
    rows.sort(key=lambda f: f.changed, reverse=True)
    return rows[:limit], len(rows)


def disk_space() -> list[tuple[str, int, int]]:
    """(drive, free, total) in bytes."""
    out = []
    for d in places.drives() or [places.home()]:
        try:
            use = shutil.disk_usage(d)
        except OSError:
            continue
        out.append((str(d).rstrip("\\") or "/", use.free, use.total))
    return out


def biggest(folder: Path | None = None, *, limit: int = 6, seconds: float = SIZE_SECONDS,
            ) -> tuple[list[tuple[Path, int]], list[Found], bool]:
    """The folders directly below `folder` (the owner's own folder when none is given) that take the most space, and the
    biggest single files. Programs' own data counts in the folder sizes, but none of its files is named."""
    root = folder or places.home()
    stop, sizes, files = places.Stop(seconds), defaultdict(int), []
    cut = len(str(root).rstrip(os.sep)) + 1

    def add(top: Path) -> tuple[int, list[Found]]:
        total, big = 0, []
        for e, st, is_dir, private in places.walk(top, stop, names_only_private=True):
            if is_dir or places.in_cloud(st):
                continue
            total += st.st_size
            if st.st_size > _BIG and not private:
                big.append(_found(e, st, False))
        return total, big

    parts: list[Path] = []  # two folders deep, so that several can be read at the same time
    for e, st, is_dir, private in places.walk(root, stop, names_only_private=True, deep=2):
        top, below, rest = e.path[cut:].partition(os.sep)
        if is_dir:
            if below:
                parts.append(Path(e.path))
        elif not places.in_cloud(st):
            if below:
                sizes[root / top] += st.st_size
            if st.st_size > _BIG and not private:
                files.append(_found(e, st, False))
    with ThreadPoolExecutor(8) as pool:
        for part, (total, big) in zip(parts, pool.map(add, parts), strict=True):
            sizes[root / str(part)[cut:].partition(os.sep)[0]] += total
            files += big
    files.sort(key=lambda f: -f.size)
    return [r for r in sorted(sizes.items(), key=lambda r: -r[1])[:limit] if r[1]], files[:limit], stop.early


def system_tool(name: str) -> str:
    """Windows' own copy of a program, never one of the same name in another folder."""
    if sys.platform != "win32":
        return name
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name)


def run_tool(command: list[str], *, seconds: float = 20.0) -> str:
    """Run a program with its arguments as a list (no shell reads them) and return what it printed."""
    done = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=seconds, check=False,
                          cwd=places.home(), **NO_WINDOW)
    raw = done.stdout or done.stderr
    return raw.decode("oem" if sys.platform == "win32" else "utf-8", "replace").replace("\r", "").strip()


def programs() -> list[tuple[str, int, int]]:
    """(program, memory in bytes, how many copies), the biggest first."""
    if sys.platform != "win32":
        return []
    memory: dict[str, int] = defaultdict(int)
    copies: dict[str, int] = defaultdict(int)
    for row in csv.reader(io.StringIO(run_tool([system_tool("tasklist.exe"), "/fo", "csv", "/nh"]))):
        if len(row) >= 5:
            memory[row[0]] += int(re.sub(r"\D", "", row[4]) or 0) * 1024
            copies[row[0]] += 1
    return sorted(((n, m, copies[n]) for n, m in memory.items()), key=lambda r: -r[1])


@dataclass(frozen=True)
class PcFacts:
    system: str
    processor: str
    memory_total: int = 0
    memory_free: int = 0
    up: timedelta | None = None
    battery: int | None = None
    charging: bool = False


def pc_facts() -> PcFacts:
    if sys.platform != "win32":
        return PcFacts(platform.platform(), platform.machine())
    import ctypes
    import winreg

    class Memory(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                    *((n, ctypes.c_ulonglong) for n in ("total", "free", "tp", "fp", "tv", "fv", "fx"))]

    class Power(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte), ("saver", ctypes.c_ubyte),
                    ("left", ctypes.c_ulong), ("full", ctypes.c_ulong)]

    kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
    mem, power = Memory(), Power()
    mem.length = ctypes.sizeof(Memory)
    kernel.GlobalMemoryStatusEx(ctypes.byref(mem))
    kernel.GetSystemPowerStatus(ctypes.byref(power))
    kernel.GetTickCount64.restype = ctypes.c_ulonglong
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:  # type: ignore[attr-defined]
            cpu = " ".join(str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).split())  # type: ignore[attr-defined]
    except OSError:
        cpu = platform.processor()
    has_battery = not power.flag & 128 and power.percent <= 100
    return PcFacts(f"Windows {platform.release()} ({platform.version()})", cpu, mem.total, mem.free,
                   timedelta(milliseconds=kernel.GetTickCount64()), power.percent if has_battery else None, power.ac == 1)


def network() -> tuple[bool, list[str]]:
    """What Windows says about the connection, and this PC's addresses in its own network. Nothing is sent."""
    try:
        own = [a for a in socket.gethostbyname_ex(socket.gethostname())[2] if not a.startswith(("127.", "169.254."))]
    except OSError:
        own = []
    own.sort(key=lambda a: not a.startswith(("192.168.", "10.")))
    if sys.platform != "win32":
        return bool(own), own
    import ctypes

    return bool(ctypes.windll.wininet.InternetGetConnectedState(ctypes.byref(ctypes.c_ulong()), 0)), own  # type: ignore[attr-defined]


def open_path(path: Path) -> str:
    """Open a folder or an ordinary file; show anything else in its folder. Returns "opened" or "shown"."""
    if places.is_private(path) or not path.exists():
        raise ValueError("private or gone")
    if path.is_dir() or path.suffix.casefold() in OPENABLE:
        _start(path)
        return "opened"
    show_in_folder(path)
    return "shown"


def _start(path: Path) -> None:
    os.startfile(str(path))  # type: ignore[attr-defined]


def show_in_folder(path: Path) -> None:
    """File Explorer with the file marked. A Windows file name cannot hold a quotation mark, so this is one argument."""
    subprocess.Popen(f'"{Path(os.environ.get("SystemRoot", "C:/Windows")) / "explorer.exe"}" /select,"{path}"', **NO_WINDOW)
