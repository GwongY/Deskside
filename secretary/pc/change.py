"""The few changes on this PC the owner may ask for: a new folder, rename, move, copy, and closing a program.

Each one is a signed card first (T2). Nothing is ever deleted or written over: a name that is taken is refused, and
everything is checked again when the owner presses Approve. All but copying and closing can be undone."""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any

from secretary.pc import look, places

ACTIONS = ("new_folder", "rename", "move", "copy", "close_program")
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]|[. ]$|^(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$)|^\.', re.I)
# Windows itself, its safety programs, and this app: never closed from here.
_KEEP_OPEN = {"explorer", "system", "registry", "csrss", "wininit", "winlogon", "services", "lsass", "svchost", "dwm", "smss",
              "fontdrvhost", "sihost", "taskhostw", "ctfmon", "runtimebroker", "searchhost", "startmenuexperiencehost",
              "shellexperiencehost", "msmpeng", "securityhealthservice", "securityhealthsystray", "spoolsv", "audiodg",
              "python", "pythonw", "llama-server", "campus-secretary", "app"}


class CannotChange(ValueError):
    """`str()` is a short code; chat/pc_chat.py has the sentence for it in both languages."""


def clean_name(name: str) -> str:
    name = " ".join((name or "").split())
    if not name or len(name) > 120 or _BAD_NAME.search(name):
        raise CannotChange("name")
    return name


def _may_change(path: Path) -> None:
    """Only the owner's own files: not a drive, not Desktop or Downloads themselves, nothing private, no link."""
    if places.is_private(path) or path.parent == path or os.path.normcase(path.resolve()) != os.path.normcase(path):
        raise CannotChange("place")
    fixed = [places.home(), *(p for p in map(places.known, places.KNOWN) if p)]
    if any(f == path or f.is_relative_to(path) for f in fixed):
        raise CannotChange("place")
    if any(p.is_relative_to(path) for p in places.app_places()):  # a folder that holds this app
        raise CannotChange("place")


def _state(path: Path) -> list[int]:
    st = path.stat()
    return [0 if path.is_dir() else st.st_size, int(st.st_mtime)]


def plan(action: str, *, source: Path | None = None, folder: Path | None = None, name: str = "", program: str = "") -> dict[str, Any]:
    """The exact change, checked, as the arguments the card is signed over."""
    if action == "close_program":
        stem = re.sub(r"\.exe$", "", program.casefold())
        if not re.fullmatch(r"[\w .+\-()&]{1,80}", program) or stem in _KEEP_OPEN:
            raise CannotChange("program")
        return {"action": action, "program": program}
    if action == "new_folder":
        assert folder is not None
        target, state = folder / clean_name(name), []
    else:
        assert source is not None
        _may_change(source)
        if not source.exists():
            raise CannotChange("gone")
        state = _state(source)
        if action == "rename":
            name = clean_name(name)
            if not source.is_dir() and Path(name).suffix.casefold() != source.suffix.casefold():
                name = clean_name(name + source.suffix)  # the ending says which app opens it: it stays
            target = source.with_name(name)
        elif action in ("move", "copy"):
            assert folder is not None
            target = folder / source.name
        else:
            raise CannotChange("action")
    _may_change(target)
    if not target.parent.is_dir():
        raise CannotChange("folder")
    same = source is not None and action == "rename" and os.path.normcase(source) == os.path.normcase(target) and source != target
    if target.exists() and not same:
        raise CannotChange("taken")
    if source is not None:
        if source.is_dir() and target.is_relative_to(source):
            raise CannotChange("place")
        if source.is_dir() and (action == "copy" or (action == "move" and source.stat().st_dev != target.parent.stat().st_dev)):
            raise CannotChange("folder_copy")
    return {"action": action, "source": str(source or ""), "target": str(target), "state": state}


def execute(arguments: dict[str, Any]) -> None:
    """Do exactly the signed change, if it is still the same."""
    action = str(arguments.get("action"))
    if action == "close_program":
        program = plan(action, program=str(arguments.get("program") or ""))["program"]
        # without /F Windows only asks the program to close, so it can still ask him to save
        look.run_tool([look.system_tool("taskkill.exe"), "/IM", program])
        return
    source = Path(arguments["source"]) if arguments.get("source") else None
    target = Path(arguments["target"])
    if action not in ACTIONS or plan(action, source=source, folder=target.parent, name=target.name) != arguments:
        raise CannotChange("changed")
    _apply(action, source, target)


def _apply(action: str, source: Path | None, target: Path) -> None:
    if action == "new_folder":
        target.mkdir()
    elif action == "copy":
        shutil.copy2(source, target)  # type: ignore[arg-type]
    else:
        _move(source, target)  # type: ignore[arg-type]


def _move(source: Path, target: Path) -> None:
    """Not `shutil.move`: when a file is open in an app that one leaves a second copy behind."""
    if source.stat().st_dev == target.parent.stat().st_dev:
        os.rename(source, target)
        return
    shutil.copy2(source, target)  # to another drive: a file only, see `plan`
    if target.stat().st_size != source.stat().st_size:
        target.unlink()
        raise OSError("the copy is not complete")
    source.unlink()


# ---- undo (secretary/undo.py, kind "pc_change") ----

def read_state(ref: dict[str, Any]) -> dict[str, Any]:
    """Which of the two names exists now, and whether a new folder is still empty."""
    target = Path(ref["target"])
    return {**{k: str(ref[k]) for k in ("action", "source", "target")},
            "at_source": bool(ref["source"]) and Path(ref["source"]).exists(), "at_target": target.exists(),
            "empty": ref["action"] == "new_folder" and target.is_dir() and not any(target.iterdir())}


def undo(state: dict[str, Any]) -> None:
    if state["action"] == "new_folder":
        Path(state["target"]).rmdir()  # Windows refuses this for a folder with anything in it
    else:
        _move(Path(state["target"]), Path(state["source"]))
