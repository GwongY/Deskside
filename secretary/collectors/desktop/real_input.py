"""The real mouse, keyboard and clipboard, for apps that ignore background input. Windows only, stdlib only.

Used only in an app the owner named for the task (`SafeDesktopSurface.may_use_front`) or after a card. The owner always
wins: when the mouse or keyboard was used since our last step, the next one is refused and the task stops.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from secretary.collectors.desktop.policy import DesktopError, DesktopRefusedError, normalize_shortcut

_JITTER_PX = 12  # a mouse on a table reports tiny moves by itself
_CALM_S = 0.6  # the owner must have been still this long before the first step
_WAIT_CALM_S = 6.0

_VK: dict[str, int] = {
    "enter": 0x0D, "escape": 0x1B, "tab": 0x09, "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "arrowleft": 0x25, "arrowup": 0x26, "arrowright": 0x27,
    "arrowdown": 0x28, "space": 0x20, "backspace": 0x08, "ctrl": 0x11, "alt": 0x12, "shift": 0x10,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}


class OwnerTookOverError(DesktopRefusedError):
    """The owner used the mouse or keyboard while the task was working."""

    def __init__(self) -> None:
        super().__init__("You used the mouse or keyboard, so I stopped and left the app as it is. Tell me to go on when you are ready.")


class OwnerWatch:
    """Did anyone but us touch the mouse or keyboard since our last step?

    `last_input` is the time of the newest input of any kind, ours included, so it is noted again after each step."""

    def __init__(self, last_input: Callable[[], int], idle_s: Callable[[], float], cursor: Callable[[], tuple[int, int]],
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._last_input, self._idle_s, self._cursor, self._sleep = last_input, idle_s, cursor, sleep
        self._seen: tuple[int, tuple[int, int]] | None = None

    def forget(self) -> None:
        """After a card: pressing Approve is the owner's own input and must not count as taking over."""
        self._seen = None

    def before_step(self) -> None:
        if self._seen is None:  # the first step waits until the owner has let go
            waited = 0.0
            while self._idle_s() < _CALM_S:
                if waited >= _WAIT_CALM_S:
                    raise OwnerTookOverError
                self._sleep(0.1)
                waited += 0.1
            return
        if not self.untouched():
            raise OwnerTookOverError

    def untouched(self) -> bool:
        """Nobody but us used the mouse or keyboard since our last step."""
        if self._seen is None:
            return False
        tick, (x, y) = self._seen
        if self._last_input() == tick:
            return True
        nx, ny = self._cursor()
        moved = max(abs(nx - x), abs(ny - y))
        return 0 < moved <= _JITTER_PX  # else a key or a click without a move, or a real move

    def after_step(self) -> None:
        self._seen = (self._last_input(), self._cursor())


class RealInput:
    def __init__(self) -> None:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        self._c, self._w = ctypes, wintypes
        self._u, self._k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
        ptr = ctypes.c_void_p
        for lib, name, res, args in (
            (self._k, "GlobalAlloc", ptr, [wintypes.UINT, ctypes.c_size_t]), (self._k, "GlobalLock", ptr, [ptr]),
            (self._k, "GlobalUnlock", wintypes.BOOL, [ptr]), (self._k, "GlobalFree", ptr, [ptr]),
            (self._u, "GetClipboardData", ptr, [wintypes.UINT]), (self._u, "SetClipboardData", ptr, [wintypes.UINT, ptr]),
            (self._u, "OpenClipboard", wintypes.BOOL, [ptr]), (self._u, "GetForegroundWindow", ptr, []),
            (self._u, "SetForegroundWindow", wintypes.BOOL, [ptr]), (self._u, "WindowFromPoint", ptr, [wintypes.POINT]),
            (self._u, "GetAncestor", ptr, [ptr, wintypes.UINT]), (self._u, "IsIconic", wintypes.BOOL, [ptr]),
            (self._u, "IsWindow", wintypes.BOOL, [ptr]),
            (self._u, "ShowWindow", wintypes.BOOL, [ptr, ctypes.c_int]),
            (self._u, "GetWindowThreadProcessId", wintypes.DWORD, [ptr, ptr]),
        ):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = res, args

        class _Mouse(ctypes.Structure):
            _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

        class _Key(ctypes.Structure):
            _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

        class _Any(ctypes.Union):
            _fields_ = [("mi", _Mouse), ("ki", _Key)]

        class _Input(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _Any)]

        class _Last(ctypes.Structure):
            _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]

        self._Input, self._Last = _Input, _Last
        self.watch = OwnerWatch(self._last_tick, self._idle_s, self.cursor)
        self._was: tuple[tuple[int, int], int] | None = None  # the owner's pointer and window before our first step

    # ---- the owner's own input

    def _last_tick(self) -> int:
        info = self._Last(self._c.sizeof(self._Last), 0)
        self._u.GetLastInputInfo(self._c.byref(info))
        return int(info.tick)

    def _idle_s(self) -> float:
        return ((int(self._k.GetTickCount()) - self._last_tick()) & 0xFFFFFFFF) / 1000.0

    def cursor(self) -> tuple[int, int]:
        pt = self._w.POINT()
        self._u.GetCursorPos(self._c.byref(pt))
        return int(pt.x), int(pt.y)

    # ---- windows

    def _process(self, hwnd: Any) -> int:
        pid = self._w.DWORD(0)
        self._u.GetWindowThreadProcessId(hwnd, self._c.byref(pid))
        return int(pid.value)

    def in_front(self, hwnd: int) -> bool:
        """The window itself, or a menu or dialog of the same app, has the keyboard."""
        front = self._u.GetForegroundWindow()
        return bool(front) and (int(front) == hwnd or self._process(front) == self._process(hwnd))

    def shows_at(self, hwnd: int, x: int, y: int) -> bool:
        """What is drawn at this point belongs to the app (nothing else lies on top of it there)."""
        under = self._u.WindowFromPoint(self._w.POINT(int(x), int(y)))
        return bool(under) and self._process(under) == self._process(hwnd)

    def bring_forward(self, hwnd: int) -> None:
        if self._u.IsIconic(hwnd):
            self._u.ShowWindow(hwnd, 9)  # restore
        for attempt in range(3):
            if self.in_front(hwnd):
                return
            if attempt:  # Windows lets a program come forward only after an input; Alt alone changes nothing
                self._send([self._key(_VK["alt"]), self._key(_VK["alt"], up=True)])
            self._u.SetForegroundWindow(hwnd)
            time.sleep(0.12)
        if not self.in_front(hwnd):
            raise DesktopError("Windows did not let me bring that app to the front.")

    # ---- input

    def _key(self, vk: int, *, up: bool = False) -> Any:
        one = self._Input(type=1)
        one.u.ki.vk, one.u.ki.flags = vk, (2 if up else 0) | (1 if 0x21 <= vk <= 0x28 else 0)
        return one

    def _mouse(self, flags: int, data: int = 0) -> Any:
        one = self._Input(type=0)
        one.u.mi.flags, one.u.mi.data = flags, data & 0xFFFFFFFF
        return one

    def _send(self, items: list[Any]) -> None:
        block = (self._Input * len(items))(*items)
        if self._u.SendInput(len(items), block, self._c.sizeof(self._Input)) != len(items):
            raise DesktopError("Windows refused the mouse or keyboard input (the screen may be locked).")

    def _step(self, hwnd: int, act: Callable[[], None]) -> None:
        self.watch.before_step()
        if self._was is None:
            self._was = (self.cursor(), int(self._u.GetForegroundWindow() or 0))
        self.bring_forward(hwnd)
        try:
            act()
            time.sleep(0.03)
        finally:
            self.watch.after_step()

    def give_back(self) -> None:
        """The task stops or waits: pointer and front window are where the owner had them, unless he has moved on himself."""
        was, self._was = self._was, None
        if was is None or not self.watch.untouched():
            return
        self._u.SetCursorPos(*was[0])
        if was[1] and self._u.IsWindow(was[1]) and not self._u.IsIconic(was[1]):
            self._u.SetForegroundWindow(was[1])
        self.watch.after_step()

    def _click_now(self, hwnd: int, place: Callable[[], tuple[int, int]]) -> None:
        x, y = place()  # looked up now that the window is in front: it may have been minimised or have moved
        if not self.shows_at(hwnd, x, y):
            raise DesktopError("Another window covers that place, so I did not click.")
        self._u.SetCursorPos(int(x), int(y))
        time.sleep(0.04)  # lets the app show its hover state first, as with a hand
        self._send([self._mouse(0x0002), self._mouse(0x0004)])

    def click(self, hwnd: int, place: Callable[[], tuple[int, int]]) -> None:
        self._step(hwnd, lambda: self._click_now(hwnd, place))

    def _chord_now(self, hwnd: int, key: str) -> None:
        parts = normalize_shortcut(key).split("+")
        codes = [_VK.get(p) or (ord(p.upper()) if len(p) == 1 and p.isascii() and p.isalnum() else 0) for p in parts]
        if not all(codes):
            raise DesktopError(f"I can't press the key '{key}'.")
        if not self.in_front(hwnd):
            raise DesktopError("The app is no longer in front, so I pressed nothing.")
        self._send([*(self._key(c) for c in codes), *(self._key(c, up=True) for c in reversed(codes))])

    def press(self, hwnd: int, key: str) -> None:
        self._step(hwnd, lambda: self._chord_now(hwnd, key))

    def paste(self, hwnd: int, place: Callable[[], tuple[int, int]], text: str) -> None:
        """Click the box, paste, and give the owner's clipboard back. Never presses Enter."""

        def act() -> None:
            self._click_now(hwnd, place)
            time.sleep(0.08)
            before = self.clipboard()
            self.set_clipboard(text)
            try:
                self._chord_now(hwnd, "ctrl+v")
                time.sleep(0.35)  # the app reads the clipboard a moment after the keys
            finally:
                if before is not None:
                    self.set_clipboard(before)

        self._step(hwnd, act)

    def scroll(self, hwnd: int, x: int, y: int, direction: str) -> None:
        def act() -> None:
            self._u.SetCursorPos(int(x), int(y))
            self._send([self._mouse(0x0800, 480 if direction == "up" else -480)])

        self._step(hwnd, act)

    # ---- clipboard (text only: another kind of content is left out, never read)

    def _open_clipboard(self) -> None:
        for _ in range(20):
            if self._u.OpenClipboard(None):
                return
            time.sleep(0.02)
        raise DesktopError("Another app is holding the clipboard.")

    def clipboard(self) -> str | None:
        self._open_clipboard()
        try:
            handle = self._u.GetClipboardData(13)
            if not handle:
                return None
            raw = self._k.GlobalLock(handle)
            try:
                return self._c.wstring_at(raw) if raw else None
            finally:
                self._k.GlobalUnlock(handle)
        finally:
            self._u.CloseClipboard()

    def set_clipboard(self, text: str) -> None:
        data = (text.replace("\r\n", "\n").replace("\n", "\r\n") + "\0").encode("utf-16-le")
        handle = self._k.GlobalAlloc(0x0002, len(data))
        if not handle:
            raise DesktopError("There is no memory for the clipboard.")
        self._c.memmove(self._k.GlobalLock(handle), data, len(data))
        self._k.GlobalUnlock(handle)
        self._open_clipboard()
        try:
            self._u.EmptyClipboard()
            if not self._u.SetClipboardData(13, handle):
                self._k.GlobalFree(handle)
                raise DesktopError("Windows refused the clipboard text.")
        finally:
            self._u.CloseClipboard()
