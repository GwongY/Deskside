"""Where the owner's files are, and which places are never listed or changed."""
from __future__ import annotations

import os
import stat
import string
import sys
from collections.abc import Iterator
from pathlib import Path

# The model picks one of these words; code turns it into the real folder (also when OneDrive moved it).
KNOWN = {
    "desktop": ("Desktop", "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"),
    "downloads": ("Downloads", "{374DE290-123F-4565-9164-39C4925E467B}"),
    "documents": ("Documents", "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"),
    "pictures": ("Pictures", "{33E28130-4E1E-4676-835A-98395C3BC3BB}"),
    "videos": ("Videos", "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}"),
    "music": ("Music", "{4BD8D571-6D19-48D3-BE97-422220080E43}"),
}
# Keys, passwords, browser profiles and programs' own data: never listed by name, opened or changed.
_PRIVATE = {"appdata", ".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker", "application data", "chrome-profile"}
_SYSTEM = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information",
           "recovery", "perflogs", "$windows.~bt", "windows.old", "msocache", "$winreagent"}
_NOISE = {"node_modules", "__pycache__", "site-packages", "venv"}  # thousands of files nobody asks for by name
_HIDDEN, _SYSTEM_ATTR, _OFFLINE, _CLOUD = 0x2, 0x4, 0x1000, 0x400000


def home() -> Path:
    return Path.home()


def app_places() -> list[Path]:
    """This app's own data (mail, vault, signed-in browser): not files to look through or move."""
    from secretary.procutil import app_folder

    return [app_folder() / "data", app_folder() / "chrome-profile"]


def drives() -> list[Path]:
    """Fixed drives only: no network drive, USB stick or DVD is walked."""
    if sys.platform != "win32":
        return []
    import ctypes

    kind = ctypes.windll.kernel32.GetDriveTypeW  # type: ignore[attr-defined]
    return [Path(f"{c}:\\") for c in string.ascii_uppercase if kind(f"{c}:\\") == 3]


def known(name: str) -> Path | None:
    """The owner's own Desktop, Downloads and so on, or None for a word that is not one of them."""
    if name == "home":
        return home()
    if name not in KNOWN:
        return None
    folder, guid = KNOWN[name]
    if sys.platform == "win32":
        import ctypes
        import uuid

        out = ctypes.c_wchar_p()
        ident = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
        shell = ctypes.windll.shell32  # type: ignore[attr-defined]
        try:
            if shell.SHGetKnownFolderPath(ctypes.byref(ident), 0, None, ctypes.byref(out)) == 0 and out.value:
                return Path(out.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)  # type: ignore[attr-defined]
    return home() / folder


def _attributes(st: os.stat_result) -> int:
    return int(getattr(st, "st_file_attributes", 0))


def in_cloud(st: os.stat_result) -> bool:
    """A file that is only a name here (OneDrive, iCloud): it takes no space, and opening it downloads it."""
    return bool(_attributes(st) & (_OFFLINE | _CLOUD))


def _under(path: Path, parent: Path) -> bool:
    try:
        return path == parent or path.is_relative_to(parent)
    except ValueError:
        return False


def is_private(path: Path) -> bool:
    """True for a place that is not looked into: keys, programs' own data, Windows itself, this app's data."""
    parts = [p.casefold() for p in path.parts[1:]]
    if any(p in _PRIVATE or p in _SYSTEM or p.startswith(".") for p in parts):
        return True
    return any(_under(path, p) for p in app_places())


def is_link(entry: os.DirEntry[str] | Path) -> bool:
    if entry.is_symlink():
        return True
    junction = getattr(entry, "is_junction", None)  # Python 3.12
    return bool(junction and junction())


def walk(root: Path, stop: "Stop", *, names_only_private: bool = False,
         deep: int = 0) -> Iterator[tuple[os.DirEntry[str], os.stat_result, bool, bool]]:
    """(entry, stat, is folder, is private) below `root`, nearest first, never through a link. Places in `is_private` are
    left out; with `names_only_private` they still come, for a total of sizes in which none of them is named.

    `deep`: how many folders down to go, 0 for all. A PC has hundreds of thousands of files, so each one costs only a look at its own name: what its folder is, is known."""
    own = {os.path.normcase(p) for p in app_places()}
    todo: list[tuple[str, bool]] = [(str(root), is_private(root))]
    level = 0
    while todo and not stop.now() and (not deep or level < deep):
        level += 1
        following: list[tuple[str, bool]] = []
        for folder, folder_private in todo:
            if stop.now():
                return
            try:
                with os.scandir(folder) as entries:
                    for e in entries:
                        try:
                            if is_link(e):
                                continue
                            st = e.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        is_dir, name = stat.S_ISDIR(st.st_mode), e.name.casefold()
                        private = (folder_private or name.startswith(".") or name in _PRIVATE or name in _SYSTEM
                                   or bool(_attributes(st) & (_HIDDEN | _SYSTEM_ATTR))
                                   or (is_dir and (name in _NOISE or os.path.normcase(e.path) in own)))
                        if private and not names_only_private:
                            continue
                        yield e, st, is_dir, private
                        if is_dir:
                            following.append((e.path, private))
            except OSError:
                continue
        todo = following


class Stop:
    """A look ends after some seconds, or when the owner says stop."""

    def __init__(self, seconds: float) -> None:
        import time

        from secretary.agent_loop.runner import OWNER_STOP

        self._clock, self._end = time.monotonic, time.monotonic() + seconds
        self._token = OWNER_STOP.get()
        self.early = False

    def now(self) -> bool:
        token = self._token
        if self._clock() > self._end or (token is not None and token.is_cancelled()):
            self.early = True
        return self.early
