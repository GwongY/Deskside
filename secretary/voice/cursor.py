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

GLIDE_S, LONG_S, RING_S, STAY_S = 0.28, 0.2, 0.35, 8.0  # a way across the screen takes LONG_S more
_TAIL, _FAST = math.radians(45), 1500.0  # where the arrow's tail points at rest; from this speed on (px/s) it trails fully
AWAY_S = 4.0  # the owner has not touched the PC for this long: they are watching
_HOT, _WIDE, _HIGH = 26, 84, 74  # the tip of the arrow inside the picture, and the picture's size, before scaling
_ARROW = ((0, 0), (5.4, 18.0), (9.0, 9.9), (17.4, 7.0))
_ALL = ("ring", "arrow", "name")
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


class Lean:
    """How far the cursor is turned around its tip. In a fast move the tail swings to the side it comes from, like something
    pulled along, and it swings back softly when the cursor stops."""

    def __init__(self) -> None:
        self.angle = self._turning = 0.0

    @property
    def still(self) -> bool:
        return abs(self.angle) < 0.01 and abs(self._turning) < 0.1

    def step(self, dt: float, vx: float, vy: float) -> float:
        """The angle in radians after `dt` seconds at this speed in pixels a second."""
        fast, goal = min(1.0, math.hypot(vx, vy) / _FAST), 0.0
        if fast > 0.02:
            behind = math.atan2(-vy, -vx) - _TAIL
            goal = math.remainder(behind, 2 * math.pi) * fast
        for _ in range(8):  # a spring, in small steps so that a slow frame cannot throw it off
            part = min(dt, 0.1) / 8
            self._turning += (500.0 * (goal - self.angle) - 32.0 * self._turning) * part
            self.angle += self._turning * part
        if goal == 0.0 and self.still:
            self.angle = self._turning = 0.0
        return self.angle


def way(done: float) -> float:
    """The part of the way that lies behind after this part of the time: it starts and stops gently, like a hand."""
    t = max(0.0, min(1.0, done))
    return t * t * t * (t * (t * 6 - 15) + 10)


def picture(scale: float, ring: float = 0.0, parts: tuple[str, ...] = _ALL) -> tuple[int, int, bytes]:
    """The cursor as width, height and top-down premultiplied BGRA. `ring` from 0 to 1 is the ripple of a press."""
    w, h, out = int(_WIDE * scale), int(_HIGH * scale), bytearray()

    def cover(distance: float) -> float:
        return max(0.0, min(1.0, 0.5 - distance * scale))

    for row in range(h):
        y = (row + 0.5) / scale - _HOT
        for col in range(w):
            x = (col + 0.5) / scale - _HOT
            r = g = b = a = 0.0
            pill = math.hypot(max(abs(x - 39) - 7, 0), max(abs(y - 28.5) - 0.5, 0)) - 9 if "name" in parts and x > 10 and y > 5 else 1e9
            arrow = _arrow(x, y) - 1.2 if "arrow" in parts and -9 < x < 28 and -9 < y < 28 else 1e9
            shade = min(arrow, pill, _arrow(x, y - 2) - 1.2 if arrow < 9 else 1e9)
            layers = []
            if "ring" in parts and 0 < ring < 1:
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
        self._pictures: dict[tuple[float, str, int], tuple[Any, int, int, Any]] = {}
        self._canvas: tuple[float, int, Any, Any, Any] | None = None  # scale, size, where Windows reads it, how we draw on it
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

    def _start_drawing(self) -> None:
        """GDI+, the drawing library that is a part of Windows: it turns the pictures while the cursor moves."""
        p, i, n, f = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_float
        self._d = d = ctypes.WinDLL("gdiplus")
        for name, args in (
            ("GdiplusStartup", [p, p, p]), ("GdipCreateBitmapFromScan0", [i, i, i, i, p, p]), ("GdipGetImageGraphicsContext", [p, p]),
            ("GdipSetInterpolationMode", [p, i]), ("GdipSetPixelOffsetMode", [p, i]), ("GdipGraphicsClear", [p, n]),
            ("GdipResetWorldTransform", [p]), ("GdipTranslateWorldTransform", [p, f, f, i]), ("GdipRotateWorldTransform", [p, f, i]),
            ("GdipDrawImageRectI", [p, p, i, i, i, i]), ("GdipFlush", [p, i]), ("GdipDeleteGraphics", [p]), ("GdipDisposeImage", [p]),
        ):
            getattr(d, name).restype, getattr(d, name).argtypes = i, args
        d.GdiplusShutdown.restype, d.GdiplusShutdown.argtypes = None, [ctypes.c_size_t]
        self._token = ctypes.c_size_t()
        start = (ctypes.c_uint64 * 3)(1, 0, 0)  # version 1, nothing special
        if d.GdiplusStartup(ctypes.byref(self._token), start, None):
            raise OSError("no drawing")
        flush = ctypes.WinDLL("dwmapi").DwmFlush
        flush.restype, flush.argtypes = ctypes.c_long, []
        self._next_frame = flush  # waits until the screen shows the next picture

    def _image(self, w: int, h: int, bits: Any) -> Any:
        image = ctypes.c_void_p()
        if self._d.GdipCreateBitmapFromScan0(w, h, w * 4, 0xE200B, bits, ctypes.byref(image)):
            raise OSError("no picture")
        return image

    def _part(self, name: str, ring: int = 0) -> tuple[Any, int, int, Any]:
        key = (self._scale, name, ring)
        if key not in self._pictures:
            w, h, pixels = picture(self._scale, ring / 8, (name,))
            kept = ctypes.create_string_buffer(pixels, len(pixels))
            self._pictures[key] = (self._image(w, h, kept), w, h, kept)
        return self._pictures[key]

    def _paper(self) -> tuple[int, Any, Any]:
        """What Windows shows: large enough for the cursor turned to any side, with the tip in the middle."""
        if self._canvas is None or self._canvas[0] != self._scale:
            self._drop_paper()
            size = 2 * int(80 * self._scale)
            head = (ctypes.c_uint32 * 10)(40, size, (-size) & 0xFFFFFFFF, 1 | 32 << 16)
            bits, dc, g = ctypes.c_void_p(), self._g.CreateCompatibleDC(None), ctypes.c_void_p()
            sheet = self._g.CreateDIBSection(dc, head, 0, ctypes.byref(bits), None, 0)
            old, image = self._g.SelectObject(dc, sheet), self._image(size, size, bits)
            self._d.GdipGetImageGraphicsContext(image, ctypes.byref(g))
            self._d.GdipSetInterpolationMode(g, 6)
            self._d.GdipSetPixelOffsetMode(g, 4)  # a picture that is not turned stays exactly as it is
            self._canvas = (self._scale, size, dc, g, (image, sheet, old))
        return self._canvas[1:4]

    def _drop_paper(self) -> None:
        if self._canvas is not None:
            _scale, _size, dc, g, (image, sheet, old) = self._canvas
            self._canvas = None
            self._d.GdipDeleteGraphics(g)
            self._d.GdipDisposeImage(image)
            self._g.SelectObject(dc, old)
            self._g.DeleteObject(sheet)
            self._g.DeleteDC(dc)

    def _show(self, x: float, y: float, ring: int = 0, strength: float = 1.0, lean: float = 0.0) -> None:
        size, dc, g = self._paper()
        hot, mid, d = int(_HOT * self._scale), size // 2, self._d
        left, top = math.floor(x), math.floor(y)
        # the name stays upright and moves around the tip with the tail
        nx, ny = 39 * self._scale, 28.5 * self._scale
        turn = (nx * math.cos(lean) - ny * math.sin(lean) - nx, nx * math.sin(lean) + ny * math.cos(lean) - ny) if lean else (0.0, 0.0)
        d.GdipGraphicsClear(g, 0)
        for name, angle, (dx, dy) in ((("ring", 0.0, (0.0, 0.0)),) if ring else ()) + (("arrow", lean, (0.0, 0.0)), ("name", 0.0, turn)):
            image, w, h, _kept = self._part(name, ring if name == "ring" else 0)
            d.GdipResetWorldTransform(g)
            d.GdipTranslateWorldTransform(g, mid + x - left + dx, mid + y - top + dy, 0)
            if angle:
                d.GdipRotateWorldTransform(g, math.degrees(angle), 0)
            d.GdipDrawImageRectI(g, image, -hot, -hot, w, h)
        d.GdipFlush(g, 1)
        at, room, zero = self._w.POINT(left - mid, top - mid), self._w.SIZE(size, size), self._w.POINT(0, 0)
        blend = (ctypes.c_ubyte * 4)(0, 0, int(255 * strength), 1)
        self._u.UpdateLayeredWindow(self._hwnd, None, ctypes.byref(at), ctypes.byref(room), dc, ctypes.byref(zero), 0,
                                    ctypes.byref(blend), 2)
        self._u.SetWindowPos(self._hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)

    def _animated(self) -> bool:
        """Windows' own switch: Settings, Accessibility, Visual effects, Animation effects."""
        on = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
        return bool(on.value)

    def _run(self) -> None:
        try:
            self._setup()
            self._screen()
            self._start_drawing()
            for name in ("arrow", "name"):  # drawn once, before the first job
                self._part(name)
            for ring in range(1, 8):
                self._part("ring", ring)
        except Exception:  # noqa: BLE001 - only a picture
            return
        msg, shown, was, start, glide, hide_at = self._w.MSG(), False, (0.0, 0.0), 0.0, GLIDE_S, 0.0
        lean, before = Lean(), (0.0, 0.0, 0.0)  # when and where the last picture was
        try:
            while not self._closed.is_set():
                while self._u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    self._u.DispatchMessageW(ctypes.byref(msg))
                moving = shown and (time.monotonic() - start < glide + RING_S or not lean.still)
                if moving and self._next_frame():
                    time.sleep(0.015)
                try:
                    move = self._moves.get_nowait() if moving else self._moves.get(timeout=0.15)
                except queue.Empty:
                    move = ()
                if move is None:
                    break
                now = time.monotonic()
                if move:
                    place = self._place_of(*move)
                    if place is None:
                        continue
                    was = self._now_at(was, start, now, glide) if shown else (place[0] + 90.0, place[1] + 60.0)
                    self._last, start, hide_at = place, now, now + STAY_S
                    glide = GLIDE_S + LONG_S * min(1.0, math.hypot(place[0] - was[0], place[1] - was[1]) / 900)
                    if not self._animated():
                        start -= glide + RING_S  # it stands there at once
                        lean = Lean()
                    before = (now, *self._now_at(was, start, now, glide))
                    self._screen(place[:2])
                if self._last is None:
                    continue
                if now > max(hide_at, self._hold_until) or not self._in_view(*self._last):
                    if shown:
                        self._u.ShowWindow(self._hwnd, 0)
                    shown, lean = False, Lean()
                    continue
                if shown and not moving and not move:
                    continue
                x, y = self._now_at(was, start, now, glide)
                dt = now - before[0]
                if dt > 0:
                    lean.step(dt, (x - before[1]) / dt, (y - before[2]) / dt)
                before = (now, x, y)
                ring = int(8 * (now - start - glide) / RING_S)
                self._show(x, y, ring if 0 < ring < 8 else 0, 1.0 if shown else 0.6, lean.angle)
                shown = True
        except OSError:
            return  # only a picture
        finally:
            self._drop_paper()
            for image, *_rest in self._pictures.values():
                self._d.GdipDisposeImage(image)
            self._d.GdiplusShutdown(self._token)
            self._u.DestroyWindow(self._hwnd)
            self._u.UnregisterClassW(self._CLASS, self._inst)

    def _now_at(self, was: tuple[float, float], start: float, now: float, glide: float) -> tuple[float, float]:
        assert self._last is not None
        t = way((now - start) / glide)
        return was[0] + (self._last[0] - was[0]) * t, was[1] + (self._last[1] - was[1]) * t
