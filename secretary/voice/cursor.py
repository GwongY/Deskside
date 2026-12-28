"""The AI's own small cursor: a picture that glides to the place the AI acts on, in the window it works in.

It lets every click through, never gets the keyboard and is not the owner's mouse. It shows only while that place can be
seen, so it stays away when the owner has another window over it."""
from __future__ import annotations

import ctypes
import math
import queue
import time
from typing import Any

from secretary.collectors import pointer
from secretary.voice.windows import WinBox

GLIDE_S, RING_S, STAY_S = 0.28, 0.35, 8.0
AWAY_S = 4.0  # the owner has not touched the PC for this long: they are watching
_HOT, _WIDE, _HIGH = 26, 84, 74  # the tip of the arrow inside the picture, and the picture's size, before scaling
_ARROW = ((0, 0), (5.4, 18.0), (9.0, 9.9), (17.4, 7.0))
_LETTERS = (((33, 33.5), (36.5, 23.5)), ((36.5, 23.5), (40, 33.5)), ((34.3, 30.3), (38.7, 30.3)), ((45, 23.5), (45, 33.5)))


def _segment(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - a[0] - t * dx, py - a[1] - t * dy)


def _arrow(px: float, py: float) -> float:
    """Distance to the arrow's edge, below 0 inside."""
    near, inside = 1e9, False
    for i, a in enumerate(_ARROW):
        b = _ARROW[(i + 1) % len(_ARROW)]
        near = min(near, _segment(px, py, a, b))
        if (a[1] > py) != (b[1] > py) and px < (b[0] - a[0]) * (py - a[1]) / (b[1] - a[1]) + a[0]:
            inside = not inside
    return -near if inside else near


def picture(scale: float, ring: float = 0.0) -> tuple[int, int, bytes]:
    """The cursor as width, height and top-down premultiplied BGRA. `ring` from 0 to 1 is the ripple of a press."""
    w, h, out = int(_WIDE * scale), int(_HIGH * scale), bytearray()

    def cover(distance: float) -> float:
        return max(0.0, min(1.0, 0.5 - distance * scale))

    for row in range(h):
        y = (row + 0.5) / scale - _HOT
        for col in range(w):
            x = (col + 0.5) / scale - _HOT
            r = g = b = a = 0.0
            pill = math.hypot(max(abs(x - 39) - 7, 0), max(abs(y - 28.5) - 0.5, 0)) - 9 if x > 10 and y > 5 else 1e9
            arrow = _arrow(x, y) - 1.2 if -9 < x < 28 and -9 < y < 28 else 1e9
            shade = min(arrow, pill, _arrow(x, y - 2) - 1.2 if arrow < 9 else 1e9)
            layers = []
            if 0 < ring < 1:
                layers.append((cover(abs(math.hypot(x, y) - 6 - 17 * ring) - 1.6) * (1 - ring), (124, 92, 255)))
            if shade < 6:
                layers.append((0.28 * max(0.0, 1 - max(shade, 0) / 6) ** 2, (0, 0, 0)))
            if arrow < 3:
                layers += [(cover(arrow - 1.7), (255, 255, 255)), (cover(arrow), (124, 92, 255))]
            if pill < 1:
                layers.append((cover(pill), (124, 92, 255)))
                layers.append((cover(min(_segment(x, y, p, q) for p, q in _LETTERS) - 0.85), (255, 255, 255)))
            for part, (red, green, blue) in layers:
                r, g, b, a = (red * part + r * (1 - part), green * part + g * (1 - part), blue * part + b * (1 - part),
                              part + a * (1 - part))
            out += bytes((int(b), int(g), int(r), int(a * 255)))
    return w, h, bytes(out)


class WinCursor(WinBox):
    _CLASS = "CampusSecretaryCursor"
    _SOLID = False  # the picture brings its own see-through edges

    def __init__(self) -> None:
        self._moves: queue.Queue[tuple[int, int, str, str] | None] = queue.Queue()
        self._pictures: dict[tuple[float, int], tuple[int, int, Any]] = {}
        self._hold_until = 0.0
        self._last: tuple[int, int, int] | None = None  # x, y, the window
        super().__init__()

    def to(self, x: int, y: int, window_id: str, page_title: str) -> None:
        self._moves.put((x, y, window_id, page_title))

    def stay(self, on: bool) -> None:
        """Keep showing the place while a question about it waits."""
        self._hold_until = time.monotonic() + 300 if on else 0.0

    def close(self) -> None:
        pointer.listen(None)
        self._moves.put(None)
        super().close()

    def spot(self) -> tuple[int, int] | None:
        """Where the AI last acted, when the owner can see it and is not busy in another window."""
        last = self._last
        try:
            if last is None or not self._in_view(*last):
                return None
            if self._root(self._u.GetForegroundWindow()) != last[2] and self._idle_s() < AWAY_S:
                return None
        except (AttributeError, OSError):
            return None
        return last[0], last[1]

    # ---- on the cursor's own thread (spot is called from the bubble's)

    def _setup(self) -> None:
        super()._setup()
        p, i, n = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint
        for lib, name, res, args in (
            (self._u, "WindowFromPoint", p, [self._w.POINT]), (self._u, "GetAncestor", p, [p, n]),
            (self._u, "GetClassNameW", i, [p, ctypes.c_wchar_p, i]), (self._u, "GetWindowTextW", i, [p, ctypes.c_wchar_p, i]),
            (self._u, "FindWindowExW", p, [p, p, ctypes.c_wchar_p, ctypes.c_wchar_p]), (self._u, "IsIconic", i, [p]),
            (self._u, "GetLastInputInfo", i, [p]), (self._u, "IsWindowVisible", i, [p]),
            (self._u, "UpdateLayeredWindow", i, [p, p, p, p, p, p, n, p, n]),
            (self._g, "CreateCompatibleDC", p, [p]), (self._g, "DeleteDC", i, [p]),
            (self._g, "CreateDIBSection", p, [p, p, n, p, p, n]),
        ):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = res, args

    def _root(self, hwnd: Any) -> int:
        return int(self._u.GetAncestor(hwnd, 2) or 0) if hwnd else 0

    def _class_of(self, hwnd: Any) -> str:
        name = ctypes.create_unicode_buffer(64)
        self._u.GetClassNameW(hwnd, name, 64)
        return name.value

    def _in_view(self, x: int, y: int, window: int) -> bool:
        over = self._root(self._u.WindowFromPoint(self._w.POINT(x, y)))
        return over == window or bool(over) and self._class_of(over).startswith("CampusSecretary")

    def _idle_s(self) -> float:
        class _Last(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint), ("at", ctypes.c_uint)]

        info = _Last(ctypes.sizeof(_Last))
        self._u.GetLastInputInfo(ctypes.byref(info))
        return ((ctypes.windll.kernel32.GetTickCount() - info.at) & 0xFFFFFFFF) / 1000

    def _place_of(self, x: int, y: int, window_id: str, page_title: str) -> tuple[int, int, int] | None:
        if window_id:
            root = self._root(int(window_id.split(":")[-1]))
            return (x, y, root) if root else None
        hwnd, name = None, ctypes.create_unicode_buffer(300)
        while hwnd := self._u.FindWindowExW(None, hwnd, "Chrome_WidgetWin_1", None):
            self._u.GetWindowTextW(hwnd, name, 300)
            if name.value.startswith(page_title[:60]) and self._u.IsWindowVisible(hwnd) and not self._u.IsIconic(hwnd):
                page = self._u.FindWindowExW(hwnd, None, "Chrome_RenderWidgetHostHWND", None)
                rect = self._w.RECT()
                if page and self._u.GetWindowRect(page, ctypes.byref(rect)) and 0 <= y < rect.bottom - rect.top:
                    return rect.left + x, rect.top + y, int(hwnd)
        return None

    def _show(self, x: float, y: float, ring: int = 0, strength: float = 1.0) -> None:
        key = (self._scale, ring)
        if key not in self._pictures:
            self._pictures[key] = self._bitmap(*picture(self._scale, ring / 8))
        w, h, dc = self._pictures[key]
        hot = int(_HOT * self._scale)
        at, size, zero = self._w.POINT(int(x) - hot, int(y) - hot), self._w.SIZE(w, h), self._w.POINT(0, 0)
        blend = (ctypes.c_ubyte * 4)(0, 0, int(255 * strength), 1)
        self._u.UpdateLayeredWindow(self._hwnd, None, ctypes.byref(at), ctypes.byref(size), dc, ctypes.byref(zero), 0,
                                    ctypes.byref(blend), 2)
        self._u.SetWindowPos(self._hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)

    def _bitmap(self, w: int, h: int, pixels: bytes) -> tuple[int, int, Any]:
        head = (ctypes.c_uint32 * 10)(40, w, (-h) & 0xFFFFFFFF, 1 | 32 << 16)
        bits, dc = ctypes.c_void_p(), self._g.CreateCompatibleDC(None)
        self._g.SelectObject(dc, self._g.CreateDIBSection(dc, head, 0, ctypes.byref(bits), None, 0))
        ctypes.memmove(bits, pixels, len(pixels))
        return w, h, dc

    def _run(self) -> None:
        try:
            self._setup()
            self._screen()
            for ring in range(8):  # drawn once, before the first job
                self._pictures[(self._scale, ring)] = self._bitmap(*picture(self._scale, ring / 8))
        except Exception:  # noqa: BLE001 - only a picture
            return
        msg, shown, was, start, hide_at = self._w.MSG(), False, (0.0, 0.0), 0.0, 0.0
        try:
            while not self._closed.is_set():
                while self._u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    self._u.DispatchMessageW(ctypes.byref(msg))
                moving = shown and time.monotonic() - start < GLIDE_S + RING_S
                try:
                    move = self._moves.get(timeout=0.015 if moving else 0.15)
                except queue.Empty:
                    move = ()
                if move is None:
                    break
                now = time.monotonic()
                if move:
                    place = self._place_of(*move)
                    if place is None:
                        continue
                    was = self._now_at(was, start, now) if shown else (place[0] + 90.0, place[1] + 60.0)
                    self._last, start, hide_at = place, now, now + STAY_S
                    self._screen(place[:2])
                if self._last is None:
                    continue
                if now > max(hide_at, self._hold_until) or not self._in_view(*self._last):
                    if shown:
                        self._u.ShowWindow(self._hwnd, 0)
                    shown = False
                    continue
                if shown and not moving and not move:
                    continue
                x, y = self._now_at(was, start, now)
                ring = int(8 * (now - start - GLIDE_S) / RING_S)
                self._show(x, y, ring if 0 < ring < 8 else 0, 1.0 if shown else 0.6)
                shown = True
        finally:
            for _w, _h, dc in self._pictures.values():
                self._g.DeleteDC(dc)
            self._u.DestroyWindow(self._hwnd)
            self._u.UnregisterClassW(self._CLASS, self._inst)

    def _now_at(self, was: tuple[float, float], start: float, now: float) -> tuple[float, float]:
        assert self._last is not None
        t = 1 - (1 - min(1.0, (now - start) / GLIDE_S)) ** 3
        return was[0] + (self._last[0] - was[0]) * t, was[1] + (self._last[1] - was[1]) * t
