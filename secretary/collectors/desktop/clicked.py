"""The place the owner clicked: remembered when he starts to talk or type to us, and where "write ... here" puts its text.

This works in any ordinary window, his everyday browser too, because it does one thing only: it puts text at his own caret, like
a paste. There is no press of a button, no Enter and no Send here, and nothing else in the window is touched. What stands in the
box stays; only words he had marked are replaced, and the app's own undo takes it back. When his caret is no longer in that box,
nothing is written: the text is kept for him. Password, code and card boxes, terminals, editors, installers, Windows' own
settings and password or money apps are refused.

Nothing is written down: the last place and the last unused text live in memory for a few minutes.
"""
from __future__ import annotations

import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

from secretary.collectors.desktop.policy import _BROWSERS, _HOSTS, _NEVER_AN_APP_RE, DENIED_PROCESSES, DENIED_TITLE_RE
from secretary.collectors.portal.agent_actions import _T3_FIELD_RE

FRESH_S = 120.0  # a place older than this was for something else
KEPT_S = 900.0
WAIT_S = 20.0  # for the owner to come back to the box, or to stop typing
STILL_S = 0.5
MAX_CHARS = 20_000
MAX_BOX_CHARS = 3_000

Kind = Literal["box", "other", "secret", "unknown"]

_TERMINAL_CLASSES = ("consolewindowclass", "cascadia_hosting", "pseudoconsole", "mintty", "putty", "kitty", "virtualconsole", "mobaxterm")
_ALSO_DENIED = frozenset({
    "explorer.exe", "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe", "lockapp.exe", "logonui.exe",
    "credentialuibroker.exe", "securityhealthsystray.exe", "mintty.exe", "alacritty.exe", "wezterm-gui.exe", "putty.exe",
    "kitty.exe", "hyper.exe", "tabby.exe", "conemu64.exe", "conemu.exe", "termius.exe", "mobaxterm.exe", "ssh.exe", "warp.exe",
    "mstsc.exe", "devenv.exe", "idea64.exe",
})
_TERMINAL_BOX_RE = re.compile(r"\bterminal\b|\bconsole\b|\bcommand line\b|終端|命令列", re.I)
_ADDRESS_BAR_RE = re.compile(r"omnibox|urlbar|address and search bar|網址", re.I)
_OURS = ("campus-secretary",)
_OUR_TITLE_RE = re.compile(r"^(?:Deskside|Campus Secretary)(?: \(Local Only\))?(?:$| [-\u2013\u2014] )")


@dataclass(frozen=True)
class Spot:
    """What has the keyboard: the window, and the box in it."""

    window: int
    process: str = ""
    title: str = ""
    window_class: str = ""
    kind: Kind = "unknown"
    label: str = ""
    box_id: tuple[int, ...] = ()  # Windows' own number of the box, as long as it is on the screen
    native: int = 0  # the box's own window, when it is an ordinary Windows text box
    text: str = ""  # what stands in it now
    marked: str = ""  # the part of it he marked
    at: float = 0.0
    large: bool = False  # a box for a whole text, not for one line (only known for the boxes of a page)
    behind: bool = False  # typed to us: the window he had in front before ours, not looked into yet

    @property
    def app(self) -> str:
        """A name to show: the browser's tab or the app's own name, never more than a few words."""
        name = re.split(r"\s[-\u2013\u2014|]\s", self.title.strip())[-1] if self.title.strip() else Path(self.process).stem
        return name.strip()[:40] or "that window"


class Eyes(Protocol):
    """What this file needs from Windows. Tests use a pretend one."""

    def front(self) -> int: ...
    def behind(self, window: int) -> int: ...
    def about(self, window: int) -> Spot: ...
    def caret(self, *, words: bool = False) -> Spot | None: ...  # None: Windows does not tell
    def bring_forward(self, window: int) -> bool: ...
    def owner_still_for(self) -> float: ...  # 0.0 while a key such as Ctrl or Shift is held
    def put_in_native(self, native: int, text: str) -> bool | None: ...  # None: not a box that takes it this way
    def paste(self, window: int, text: str) -> bool: ...
    def boxes(self, window: int) -> list[Spot]: ...  # the text boxes of the web page in this window, in reading order
    def focus(self, box: Spot) -> bool: ...  # the caret goes into this box, as with the Tab key


def is_ours(spot: Spot) -> bool:
    return spot.process.startswith(_OURS) or _OUR_TITLE_RE.match(spot.title) is not None


def why_not(spot: Spot) -> str:
    """"" when text may be put there, else the reason in a word: "app", "secret", "address" or "no_box"."""
    proc, cls = spot.process.casefold(), spot.window_class.casefold()
    if not proc or proc in DENIED_PROCESSES or proc in _ALSO_DENIED or cls.startswith(_TERMINAL_CLASSES):
        return "app"
    if proc not in _BROWSERS:  # a website writes a browser's title, so that says nothing there
        stem = re.sub(r"[_\-]+", " ", Path(proc).stem)
        if DENIED_TITLE_RE.search(spot.title) or proc not in _HOSTS and _NEVER_AN_APP_RE.search(stem):
            return "app"
    if spot.kind == "secret" or _T3_FIELD_RE.search(spot.label):
        return "secret"
    if _TERMINAL_BOX_RE.search(spot.label):
        return "app"
    if _ADDRESS_BAR_RE.search(spot.label):
        return "address"
    return "" if spot.kind == "box" else "no_box"


def same_box(a: Spot, b: Spot) -> bool:
    """The caret is still in the box he clicked. In doubt it is not."""
    if a.window != b.window or b.kind != "box":
        return False
    if a.box_id and b.box_id and a.box_id == b.box_id:
        return a.label == b.label or not (a.label and b.label)
    return False


@dataclass
class Result:
    how: Literal["written", "kept", "refused"]
    why: str = ""  # app, secret, address, no_box, moved, stopped, failed, unseen
    app: str = ""


@dataclass
class _Memory:
    spot: Spot | None = None
    looked: threading.Event = field(default_factory=threading.Event)
    kept: tuple[float, str] | None = None


class Clicked:
    def __init__(self, eyes: Callable[[], Eyes], *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._eyes, self._clock, self._sleep = eyes, clock, sleep
        self._m = _Memory()
        self._lock = threading.Lock()

    # ---- remembering

    def remember(self, front: Callable[[], int] | None = None) -> None:
        """Called when the talk key goes down. Takes no time: only which window is in front is read here; what kind of box
        has the caret is looked up beside it, while he speaks."""
        looked = threading.Event()
        with self._lock:
            self._m.spot, self._m.looked = None, looked
        window = front() if front is not None else 0
        threading.Thread(target=self._look, args=(looked, window), name="clicked", daemon=True).start()

    def _look(self, looked: threading.Event, window: int) -> None:
        spot: Spot | None = None
        try:
            eyes = self._eyes()
            window = window or eyes.front()
            spot = self._read(eyes, window) if window else None
        except Exception:  # noqa: BLE001 - no place, then
            spot = None
        with self._lock:
            if self._m.looked is looked:  # not when he pressed the key again meanwhile
                self._m.spot = spot
        looked.set()

    def _read(self, eyes: Eyes, window: int) -> Spot:
        about = replace(eyes.about(window), at=self._clock())
        if why_not(replace(about, kind="box")) or is_ours(about):
            return about  # nothing in such a window is looked at
        for _ in range(10):  # a browser starts to tell about its page only when it is asked
            caret = eyes.caret(words=True)
            if eyes.front() != window:
                break  # that is somebody else's box
            if caret is not None and caret.kind != "unknown":
                return replace(about, kind=caret.kind, label=caret.label, box_id=caret.box_id, native=caret.native,
                               text=caret.text[:MAX_BOX_CHARS], marked=caret.marked[:MAX_BOX_CHARS])
            self._sleep(0.15)
        return about

    def place(self, *, spoken: bool) -> Spot | None:
        """Where "here" is. Spoken: where the caret was when the key went down. Typed to us, or spoken with our own window
        in front: the window he had in front before ours; which box has the caret there shows when it is in front again."""
        if spoken:
            self._m.looked.wait(3.0)
            with self._lock:
                spot = self._m.spot
            if spot is None or self._clock() - spot.at > FRESH_S:
                return None
            if not is_ours(spot):
                return spot
        eyes = self._eyes()
        front = eyes.front()
        if not front or not is_ours(eyes.about(front)):
            return None  # he is somewhere else by now, so "here" is not known
        before = eyes.behind(front)
        return replace(eyes.about(before), at=self._clock(), behind=True) if before else None

    # ---- the text he did not get yet

    def keep(self, text: str) -> None:
        self._m.kept = (self._clock(), text)

    @property
    def kept(self) -> str:
        got = self._m.kept
        return got[1] if got and self._clock() - got[0] < KEPT_S else ""

    # ---- writing

    def put(self, text: str, spot: Spot, *, stopped: Callable[[], bool] = lambda: False, wait_s: float = WAIT_S) -> Result:
        """Put the text at his caret in that box, or keep it. Never a second try: a text must not stand there twice."""
        text = text.strip("\r\n")[:MAX_CHARS]
        self.keep(text)
        done = self._put(text, spot, stopped, wait_s)
        if done.how == "written":
            self._m.kept = None
        return done

    def _put(self, text: str, spot: Spot, stopped: Callable[[], bool], wait_s: float) -> Result:
        eyes, app = self._eyes(), spot.app
        whole = replace(spot, kind="box") if spot.behind else spot
        if (why := why_not(whole)):
            return Result("refused", why, app)
        if stopped():
            return Result("kept", "stopped", app)
        now = eyes.about(spot.window)
        if now.process != spot.process or not now.process:
            return Result("kept", "moved", app)  # the window is gone
        if spot.native and spot.kind == "box":  # an ordinary Windows box takes it at its own caret, also from behind
            took = eyes.put_in_native(spot.native, text)
            if took is not None:
                return Result("written", app=app) if took else Result("kept", "failed", app)
        until = self._clock() + wait_s
        if spot.behind:  # typed to us: go back to the window he came from, but only straight from ours
            front = eyes.front()
            if not front or not is_ours(eyes.about(front)):
                return Result("kept", "moved", app)
            if not eyes.bring_forward(spot.window):
                return Result("kept", "moved", app)
            self._sleep(0.3)
            found = self._read(eyes, spot.window)
            if (why := why_not(found)):
                eyes.bring_forward(front)
                return Result("refused" if why in ("app", "secret", "address") else "kept", why, app)
            spot = found
        while True:
            if stopped():
                return Result("kept", "stopped", app)
            if eyes.front() == spot.window and eyes.owner_still_for() >= STILL_S:
                caret = eyes.caret()
                if caret is not None and same_box(spot, replace(caret, window=spot.window)) and eyes.front() == spot.window:
                    if stopped():
                        return Result("kept", "stopped", app)
                    if not eyes.paste(spot.window, text):
                        return Result("kept", "failed", app)
                    return Result("written", app=app) if self._stands_there(eyes, spot, text) else Result("kept", "unseen", app)
            if self._clock() >= until:
                return Result("kept", "moved", app)
            self._sleep(0.15)

    # ---- the boxes of a web page (chat/write_page.py)

    def window(self, window: int) -> Spot:
        return self._eyes().about(window)

    def back_to(self, spot: Spot) -> bool:
        """Typed to us: the window he had before ours comes to the front again, but only straight from ours."""
        eyes = self._eyes()
        if not spot.behind or eyes.front() == spot.window:
            return eyes.front() == spot.window
        return is_ours(eyes.about(eyes.front())) and eyes.bring_forward(spot.window)

    def boxes(self, window: int) -> list[Spot]:
        """The boxes of the page this window shows, only in a browser and never one for a password."""
        eyes = self._eyes()
        about = eyes.about(window)
        if about.process.casefold() not in _BROWSERS:
            return []
        return [replace(b, window=window, process=about.process, title=about.title, window_class=about.window_class)
                for b in eyes.boxes(window) if b.kind == "box"]

    def put_in(self, text: str, box: Spot, *, stopped: Callable[[], bool] = lambda: False, wait_s: float = WAIT_S) -> Result:
        """Put the text into this box of the page in front. The caret goes there first, and only when it really stands there the
        text follows. Marked words would be replaced, so nothing is written then."""
        eyes, until = self._eyes(), self._clock() + wait_s
        while not stopped() and self._clock() < until:
            if eyes.front() == box.window and eyes.owner_still_for() >= STILL_S:
                if not eyes.focus(box):
                    return Result("kept", "failed", box.app)
                self._sleep(0.1)
                caret = eyes.caret(words=True)
                if caret is None or not same_box(box, replace(caret, window=eyes.front())) or caret.marked.strip():
                    return Result("kept", "failed", box.app)
                return self._put(text[:MAX_CHARS], replace(box, native=0, behind=False), stopped, 5.0)
            self._sleep(0.15)
        return Result("kept", "stopped" if stopped() else "moved", box.app)

    def open_page(self, address: str, start: Callable[[str], None], *, ready: Callable[[list[Spot]], bool],
                  stopped: Callable[[], bool] = lambda: False, wait_s: float = 20.0) -> tuple[int, str]:
        """Open one fixed address in the owner's browser and wait until its boxes are there: (window, "") or (0, why). A page
        that was there before does not count, so its title or boxes must have changed."""
        eyes = self._eyes()
        front = eyes.front()
        before = (front, eyes.about(front).title)
        start(address)
        until = self._clock() + wait_s
        while self._clock() < until:
            if stopped():
                return 0, "stopped"
            self._sleep(0.3)
            now = eyes.front()
            if (now, eyes.about(now).title) != before and ready(self.boxes(now)):
                return now, ""
        return 0, "sign_in"

    def _stands_there(self, eyes: Eyes, spot: Spot, text: str) -> bool:
        """False only when the box can be read and the text is not in it. A long box is read in part, so it is believed."""
        start = "".join(text.split())[:40]
        for _ in range(8):
            now = eyes.caret(words=True)
            if now is None or not same_box(spot, replace(now, window=spot.window)):
                return True  # he went on already: nothing to compare with
            if len(now.text) >= MAX_BOX_CHARS or not now.text and not spot.text or start in "".join(now.text.split()):
                return True
            self._sleep(0.15)
        return False


# ---- the one the app uses

def _windows_eyes() -> Eyes:
    from secretary.collectors.desktop.clicked_windows import WindowsEyes

    return WindowsEyes.for_this_thread()


CLICKED = Clicked(_windows_eyes)
SUPPORTED = sys.platform == "win32"


def remember() -> None:
    """For the talk key. Never raises, never waits."""
    if not SUPPORTED:
        return
    try:
        from secretary.collectors.desktop.clicked_windows import front_window

        CLICKED.remember(front_window)
    except Exception:  # noqa: BLE001 - talking must work without it
        pass
