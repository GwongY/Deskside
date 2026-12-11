"""One backend per database file.

Two copies of the app (for example the desktop shell and a terminal) must not serve the same SQLite
file at once. `acquire_db_lock` takes an exclusive, non-blocking OS lock on `<db_path>.lock` and
keeps it until the handle is closed or the process ends (the OS drops the lock if the process dies,
so a crash never leaves a stale lock). The file holds the PID of the owner, for the error message.
"""
from __future__ import annotations

import atexit
import os
import sys
from pathlib import Path
from typing import IO

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


_WIN_LOCK_OFFSET = 1024


class DatabaseInUse(RuntimeError):
    """Another process already runs a backend on this database."""


class DbLock:
    def __init__(self, path: Path, fh: IO[bytes]) -> None:
        self.path = path
        self._fh: IO[bytes] | None = fh
        atexit.register(self.release)

    @property
    def held(self) -> bool:
        return self._fh is not None

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if sys.platform == "win32":
                fh.seek(_WIN_LOCK_OFFSET)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            fh.close()

    close = release

    def __enter__(self) -> "DbLock":
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def lock_path_for(db_path: Path | str, role: str | None = None) -> Path:
    """`<db>.lock`, or `<db>.<role>.lock` when a role is given (see acquire_db_lock)."""
    p = Path(db_path)
    return p.with_name(f"{p.name}.{role}.lock" if role else f"{p.name}.lock")


def _read_pid(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="ascii", errors="ignore").strip()
    except OSError:
        return None
    return text if text.isdigit() else None


def acquire_db_lock(db_path: Path | str, role: str | None = None) -> DbLock:
    """Take the exclusive lock for `db_path` or raise `DatabaseInUse`.

    `role` (for example "dashboard" or "bot") gives each kind of long-running process its own lock
    file, so the dashboard and the Discord bot can run side by side on one database while two
    copies of the same one cannot."""
    path = lock_path_for(db_path, role)
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")  # never truncates, so the owner's PID stays readable while we probe
    try:
        if sys.platform == "win32":
            fh.seek(_WIN_LOCK_OFFSET)  # lock a byte past the PID text so other processes can read it
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        pid = _read_pid(path)
        who = f" (process {pid})" if pid else ""
        raise DatabaseInUse(
            f"Another Campus Secretary is already using this database{who}. "
            "Close it first, or point this copy at a different DB_PATH."
        ) from None
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()).encode("ascii"))
    fh.flush()
    return DbLock(path, fh)
