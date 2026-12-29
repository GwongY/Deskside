"""Keep a web app awake while its window is covered, without raising it over the owner's work.

An app built with web parts (Gemini, Slack, Teams ...) stops drawing and stops telling Windows about its buttons as soon as
no part of its window can be seen. While a task runs, such a window is moved so that a strip two pixels wide shows at the edge
of its screen. It never becomes the active window, and it goes back to its exact place when the task stops or waits.
"""

from __future__ import annotations

import contextlib
import ctypes
import time
from ctypes import wintypes
from typing import Any

_STRIP = 2
_TOPMOST, _NOT_TOPMOST = -1, -2
_QUIET = 0x0010 | 0x0200  # not activated, owner windows left alone


class _Monitor(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("whole", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def edge_place(rect: tuple[int, int, int, int], screens: list[tuple[int, int, int, int]], home: int) -> tuple[int, int] | None:
    """Where the window's top left corner goes: a strip at the right or left edge of its own screen, none of it on another."""
    left, top, right, bottom = rect
    w, h = right - left, bottom - top
    s_left, s_top, s_right, s_bottom = screens[home]
    y = max(s_top, min(top, s_bottom - 60))
    for x in (s_right - _STRIP, s_left - w + _STRIP):
        if not any(i != home and x < s[2] and x + w > s[0] and y < s[3] and y + h > s[1] for i, s in enumerate(screens)):
            return x, y
    return None


class StayAwake:
    def __init__(self, user32: Any, hold: Any = lambda _hwnd: contextlib.nullcontext()) -> None:
        self._hold = hold  # while it lasts no program can put itself in front: some do when they are shown again
        self._u = user32
        self._moved: dict[int, tuple[tuple[int, int, int, int], tuple[int, int], int, bool]] = {}
        self._nudged: dict[int, float] = {}

    def _nudge(self, hwnd: int) -> bool:
        """Keep a visible but unfocused window (e.g. on a second screen) painting and responsive without
        moving it, changing Z-order, or taking mouse/keyboard focus."""
        now = time.monotonic()
        if now - self._nudged.get(hwnd, 0.0) < 0.4:
            return False
        self._nudged[hwnd] = now
        h = ctypes.c_void_p(hwnd)
        post = getattr(self._u, "PostMessageW", None)
        if callable(post):
            try:
                post(h, 0x0000, 0, 0)  # WM_NULL
            except Exception:  # noqa: BLE001
                pass
        redraw = getattr(self._u, "RedrawWindow", None)
        if callable(redraw):
            try:
                redraw(h, None, None, 0x0001 | 0x0080 | 0x0100)  # RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW
            except Exception:  # noqa: BLE001
                pass
        swp = getattr(self._u, "SetWindowPos", None)
        if callable(swp):
            try:
                swp(h, ctypes.c_void_p(0), 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0004 | 0x0010 | 0x4000)
            except Exception:  # noqa: BLE001
                pass
        return True

    def _rect(self, hwnd: int) -> tuple[int, int, int, int]:
        rc = wintypes.RECT()
        self._u.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rc))
        return rc.left, rc.top, rc.right, rc.bottom

    def _seen(self, hwnd: int) -> bool:
        """Some part of it can be seen (looked up at 49 points)."""
        at = self._u.WindowFromPoint
        at.restype, at.argtypes = ctypes.c_void_p, [wintypes.POINT]
        root = self._u.GetAncestor
        root.restype, root.argtypes = ctypes.c_void_p, [ctypes.c_void_p, wintypes.UINT]
        left, top, right, bottom = self._rect(hwnd)
        w, h = right - left, bottom - top
        for i in range(1, 14, 2):
            for j in range(1, 14, 2):
                hit = at(wintypes.POINT(left + w * i // 14, top + h * j // 14))
                if hit and root(hit, 2) == hwnd:
                    return True
        return False

    def _screens(self, hwnd: int) -> tuple[list[tuple[int, int, int, int]], int]:
        found: list[tuple[int, int, int, int]] = []
        handles: list[int] = []
        kind = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

        def add(monitor: int, _dc: int, _rc: int, _data: int) -> int:
            info = _Monitor(ctypes.sizeof(_Monitor))
            self._u.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info))
            found.append((info.whole.left, info.whole.top, info.whole.right, info.whole.bottom))
            handles.append(monitor)
            return 1

        self._u.EnumDisplayMonitors(None, None, kind(add), 0)
        of = self._u.MonitorFromWindow
        of.restype, of.argtypes = ctypes.c_void_p, [ctypes.c_void_p, wintypes.DWORD]
        mine = of(hwnd, 2)
        return found, handles.index(mine) if mine in handles else 0

    def _place(self, hwnd: int, after: int, x: int, y: int, flags: int = 0) -> None:
        self._u.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(after), x, y, 0, 0, 0x0001 | _QUIET | flags)

    def keep(self, hwnd: int) -> bool:
        """Make sure the app goes on drawing. True when the window had to be moved now."""
        moved = self._moved.get(hwnd)
        if moved is not None and self._rect(hwnd)[:2] == moved[1]:
            return False
        minimised = bool(self._u.IsIconic(ctypes.c_void_p(hwnd)))
        if not minimised and (self._seen(hwnd) or self._u.GetForegroundWindow() == hwnd):
            self._moved.pop(hwnd, None)  # the owner has it in view, or put it somewhere else
            if self._u.GetForegroundWindow() != hwnd:
                self._nudge(hwnd)
            return False
        above = self._u.GetWindow
        above.restype, above.argtypes = ctypes.c_void_p, [ctypes.c_void_p, wintypes.UINT]
        prev = int(above(hwnd, 3) or 1)  # the window just above it, else the bottom of the pile
        if minimised:
            with self._hold(hwnd):
                self._u.ShowWindow(ctypes.c_void_p(hwnd), 4)
        rect = self._rect(hwnd)
        screens, home = self._screens(hwnd)
        to = edge_place(rect, screens, home) if screens else None
        if to is None:
            to = rect[:2]  # no free edge: shown in place, still not active
        self._moved[hwnd] = (rect, to, prev, minimised)
        self._place(hwnd, _TOPMOST, *to)  # only so do two pixels stay in view beside a window that fills the screen
        time.sleep(0.25)
        return True

    def let_go(self) -> None:
        """Put every moved window back, unless the owner has taken it since."""
        for hwnd, (rect, to, prev, minimised) in list(self._moved.items()):
            self._moved.pop(hwnd, None)
            if not self._u.IsWindow(ctypes.c_void_p(hwnd)) or self._rect(hwnd)[:2] != to:
                continue
            self._place(hwnd, _NOT_TOPMOST, *to)
            front = self._u.GetForegroundWindow() == hwnd
            if minimised and not front:
                self._place(hwnd, 1, *rect[:2])
                self._u.ShowWindow(ctypes.c_void_p(hwnd), 7)
                continue
            after = prev if self._u.IsWindow(ctypes.c_void_p(prev)) else 1
            self._place(hwnd, after, *rect[:2], flags=0x0004 if front else 0)
