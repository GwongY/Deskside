"""The Windows side of hold-to-talk: the key, the microphone, the small box and the voice. Standard library only.
Nothing here takes the front window, the mouse or the keyboard."""
from __future__ import annotations

import array
import ctypes
import io
import json
import queue
import threading
import time
import uuid
import wave
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from secretary.voice import buttons
from secretary.voice.service import NoMicrophone, Parts
from secretary.voice.sound import speech_in

RATE = 16000


# key -> the number RegisterHotKey uses for Alt 1, Ctrl 2, Shift 4, Windows 8
_MODIFIER = {0x12: 1, 0xA4: 1, 0xA5: 1, 0x11: 2, 0xA2: 2, 0xA3: 2, 0x10: 4, 0xA0: 4, 0xA1: 4, 0x5B: 8, 0x5C: 8}


class WinKeys:
    """Looks at the key's state. It installs no keyboard hook and keeps no record of what is typed."""

    _ID = 0x5EC

    def __init__(self) -> None:
        self._state = ctypes.WinDLL("user32").GetAsyncKeyState
        self._state.restype, self._state.argtypes = ctypes.c_short, [ctypes.c_int]
        self._u = ctypes.WinDLL("user32")
        self._u.RegisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
        self._u.UnregisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._u.PeekMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
        self._claimed = False

    def down(self, keys: tuple[int, ...]) -> bool:
        return all(self._state(k) & 0x8000 for k in keys)

    def other_down(self, keys: tuple[int, ...]) -> bool:
        mine = buttons.mine(keys)
        return any(self._state(k) & 0x8000 for k in range(0x08, 0xE0) if k not in mine)

    def claim(self, keys: tuple[int, ...]) -> bool:
        """Asks Windows to give this key to us alone (Ctrl + D then adds no bookmark and deletes no file). Belongs to the
        thread that asks, and ends with it."""
        self.close()
        main = [k for k in keys if k not in _MODIFIER]
        self._claimed = len(main) == 1 and bool(self._u.RegisterHotKey(
            None, self._ID, sum({_MODIFIER[k] for k in keys if k in _MODIFIER}) | 0x4000, main[0]))  # no repeats
        return self._claimed

    def tapped(self) -> bool:
        """The claimed key was pressed since the last look, however short the press was."""
        msg, got = ctypes.create_string_buffer(64), False
        while self._claimed and self._u.PeekMessageW(msg, None, 0x0312, 0x0312, 1):  # WM_HOTKEY
            got = True
        return got

    def close(self) -> None:
        if self._claimed:
            self.tapped()
            self._u.UnregisterHotKey(None, self._ID)
            self._claimed = False

    def pressed(self) -> set[int]:
        """Read only while the owner chooses a key in Settings. Left and right click are left out."""
        return {k for k in range(0x04, 0xFF) if k not in (0x07, 0xE5, 0xE7) and self._state(k) & 0x8000}


class _Format(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("tag", ctypes.c_ushort), ("channels", ctypes.c_ushort), ("rate", ctypes.c_uint), ("bytes_s", ctypes.c_uint),
                ("align", ctypes.c_ushort), ("bits", ctypes.c_ushort), ("extra", ctypes.c_ushort)]


class _Header(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("length", ctypes.c_uint), ("recorded", ctypes.c_uint), ("user", ctypes.c_size_t),
                ("flags", ctypes.c_uint), ("loops", ctypes.c_uint), ("next", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]


class WinMic:
    """The default microphone, 16 kHz mono, open between start() and stop() only. The sound stays in memory."""

    _SECONDS = 32

    def __init__(self) -> None:
        self._mm = ctypes.WinDLL("winmm")
        p = ctypes.c_void_p
        self._mm.waveInOpen.argtypes = [p, ctypes.c_uint, p, p, p, ctypes.c_uint]
        for name in ("waveInPrepareHeader", "waveInUnprepareHeader", "waveInAddBuffer"):
            getattr(self._mm, name).argtypes = [p, p, ctypes.c_uint]
        for name in ("waveInStart", "waveInReset", "waveInClose"):
            getattr(self._mm, name).argtypes = [p]
        self._handle: Any = None

    def start(self) -> None:
        fmt = _Format(1, 1, RATE, RATE * 2, 2, 16, 0)
        handle = ctypes.c_void_p()
        if self._mm.waveInOpen(ctypes.byref(handle), 0xFFFFFFFF, ctypes.byref(fmt), None, None, 0):
            raise NoMicrophone
        # one memory block in pieces of a tenth of a second: each full piece can be listened to while the next one fills
        count, piece, size = self._SECONDS * 10, RATE * 2 // 10, ctypes.sizeof(_Header)
        self._buffer = ctypes.create_string_buffer(count * piece)
        start = ctypes.addressof(self._buffer)
        self._headers = (_Header * count)(*[_Header(start + i * piece, piece) for i in range(count)])
        self._read = 0
        if (any(self._mm.waveInPrepareHeader(handle, ctypes.byref(h), size)
                or self._mm.waveInAddBuffer(handle, ctypes.byref(h), size) for h in self._headers) or self._mm.waveInStart(handle)):
            self._shut(handle)
            raise NoMicrophone
        self._handle = handle

    def stop(self) -> tuple[bytes, float, int]:
        handle, self._handle = self._handle, None
        if handle is None:
            return b"", 0.0, 0
        self._shut(handle)
        raw = self._buffer.raw[:sum(h.recorded for h in self._headers) // 2 * 2]
        ctypes.memset(self._buffer, 0, len(self._buffer))
        return wav_of(raw)

    def new(self) -> bytes:
        """The full pieces since the last look."""
        if self._handle is None:
            return b""
        first = self._read
        while self._read < len(self._headers) and self._headers[self._read].flags & 1:  # WHDR_DONE
            self._read += 1
        piece = RATE * 2 // 10
        return ctypes.string_at(ctypes.addressof(self._buffer) + first * piece, (self._read - first) * piece)

    def _shut(self, handle: Any) -> None:
        self._mm.waveInReset(handle)  # hands back every piece, the last one partly filled
        for h in self._headers:
            self._mm.waveInUnprepareHeader(handle, ctypes.byref(h), ctypes.sizeof(_Header))
        self._mm.waveInClose(handle)


def wav_of(raw: bytes) -> tuple[bytes, float, int]:
    """(wav, seconds, loudest sample); the loudest is 0 when nobody spoke."""
    samples = array.array("h", raw)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(raw)
    loudest = max((abs(s) for s in samples), default=0)
    return out.getvalue(), len(samples) / RATE, loudest if speech_in(samples, RATE) else 0


_WNDPROC = ctypes.CFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)


class WinBox:
    """A small dark box near the bottom of the screen, above all windows. Clicks go through it and it never gets the
    keyboard. It has its own thread, because a window belongs to the thread that made it."""

    _CLASS = "CampusSecretaryVoiceBox"
    _STYLE_EX = 0x08000000 | 0x00000008 | 0x00000080 | 0x00000020 | 0x00080000  # no activate, on top, tool, click-through
    _RIGHT = 0  # room kept free beside the text
    _SOLID = True

    def __init__(self) -> None:
        self._orders: queue.Queue[tuple[str, str, float, bool] | None] = queue.Queue()
        self._text, self._asks = ("", ""), False
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name="voice-box", daemon=True)
        self._thread.start()

    def show(self, title: str, body: str = "", seconds: float = 0) -> None:
        self._orders.put((title, body, seconds, False))

    def hide(self) -> None:
        self._orders.put(("", "", 0, False))

    def close(self) -> None:
        self._closed.set()
        self._orders.put(None)
        self._thread.join(2)

    # ---- on the box's own thread

    def _setup(self) -> None:
        from ctypes import wintypes

        self._u, self._g = u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        self._w = wintypes
        p, i, n = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint
        for lib, name, res, args in (
            (u, "DefWindowProcW", ctypes.c_ssize_t, [p, n, ctypes.c_size_t, ctypes.c_ssize_t]),
            (u, "CreateWindowExW", p, [n, ctypes.c_wchar_p, ctypes.c_wchar_p, n, i, i, i, i, p, p, p, p]),
            (u, "SetWindowPos", i, [p, p, i, i, i, i, n]), (u, "ShowWindow", i, [p, i]), (u, "DestroyWindow", i, [p]),
            (u, "SetLayeredWindowAttributes", i, [p, n, ctypes.c_ubyte, n]), (u, "InvalidateRect", i, [p, p, i]),
            (u, "UpdateWindow", i, [p]), (u, "BeginPaint", p, [p, p]), (u, "EndPaint", i, [p, p]),
            (u, "GetClientRect", i, [p, p]), (u, "FillRect", i, [p, p, p]), (u, "SetWindowRgn", i, [p, p, i]),
            (u, "DrawTextW", i, [p, ctypes.c_wchar_p, i, p, n]), (u, "GetDC", p, [p]), (u, "ReleaseDC", i, [p, p]),
            (u, "TranslateMessage", i, [p]), (u, "SendMessageW", ctypes.c_ssize_t, [p, n, ctypes.c_size_t, p]),
            (u, "MoveWindow", i, [p, i, i, i, i, i]), (u, "SetForegroundWindow", i, [p]), (u, "SetFocus", p, [p]),
            (u, "GetWindowRect", i, [p, p]), (u, "SetWindowTextW", i, [p, ctypes.c_wchar_p]), (u, "ScreenToClient", i, [p, p]),
            (u, "GetWindowTextW", i, [p, ctypes.c_wchar_p, i]), (u, "MonitorFromPoint", p, [wintypes.POINT, n]),
            (u, "PeekMessageW", i, [p, p, n, n, n]), (u, "DispatchMessageW", ctypes.c_ssize_t, [p]),
            (u, "GetForegroundWindow", p, []), (u, "MonitorFromWindow", p, [p, n]), (u, "GetMonitorInfoW", i, [p, p]),
            (u, "UnregisterClassW", i, [ctypes.c_wchar_p, p]),
            (g, "CreateSolidBrush", p, [n]), (g, "CreateRoundRectRgn", p, [i] * 6), (g, "SelectObject", p, [p, p]),
            (g, "DeleteObject", i, [p]), (g, "SetTextColor", n, [p, n]), (g, "SetBkColor", n, [p, n]), (g, "SetBkMode", i, [p, i]),
            (g, "CreateFontW", p, [i, i, i, i, i, n, n, n, n, n, n, n, n, ctypes.c_wchar_p]),
        ):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = res, args
        try:
            u.SetThreadDpiAwarenessContext.restype, u.SetThreadDpiAwarenessContext.argtypes = p, [p]
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # sharp on every screen
        except AttributeError:
            pass

        class _Class(ctypes.Structure):
            _fields_ = [("style", n), ("proc", _WNDPROC), ("a", i), ("b", i), ("inst", p), ("icon", p), ("cursor", p),
                        ("brush", p), ("menu", ctypes.c_wchar_p), ("name", ctypes.c_wchar_p)]

        k = ctypes.WinDLL("kernel32")
        k.GetModuleHandleW.restype, k.GetModuleHandleW.argtypes = p, [ctypes.c_wchar_p]
        self._inst = k.GetModuleHandleW(None)
        self._proc = _WNDPROC(self._message)
        cls = _Class(0, self._proc, 0, 0, self._inst, None, None, None, None, self._CLASS)
        u.RegisterClassW.argtypes = [p]
        u.RegisterClassW(ctypes.byref(cls))
        self._hwnd = u.CreateWindowExW(self._STYLE_EX, self._CLASS, "", 0x80000000, 0, 0, 10, 10, None, None, self._inst, None)
        if not self._hwnd:
            raise OSError("no box")
        if self._SOLID:
            u.SetLayeredWindowAttributes(self._hwnd, 0, 250, 2)
        self._scale = 1.0

    def _run(self) -> None:
        try:
            self._setup()
        except Exception:  # noqa: BLE001 - without the box the key still works, and the voice still answers
            return
        msg, until = self._w.MSG(), 0.0
        try:
            while not self._closed.is_set():
                while self._u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    if not self._key(msg):
                        self._u.TranslateMessage(ctypes.byref(msg))
                        self._u.DispatchMessageW(ctypes.byref(msg))
                try:
                    order = self._orders.get(timeout=0.05)
                except queue.Empty:
                    if until and time.monotonic() > until:
                        until = 0.0
                        self._u.ShowWindow(self._hwnd, 0)
                    continue
                if order is None:
                    break
                title, body, seconds, self._asks = order
                until = time.monotonic() + seconds if seconds else 0.0
                if title or body:
                    self._place(title, body)
                else:
                    self._u.ShowWindow(self._hwnd, 0)
        finally:
            self._u.DestroyWindow(self._hwnd)
            self._u.UnregisterClassW(self._CLASS, self._inst)

    def _key(self, _msg: Any) -> bool:
        return False

    def _font(self, px: int, weight: int) -> Any:
        return self._g.CreateFontW(-int(px * self._scale), 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft JhengHei UI")

    def _draw(self, dc: Any, rect: Any, *, measure: bool) -> int:
        """Draws (or only measures) the two texts; returns the height they need."""
        pad, gap = int(18 * self._scale), int(6 * self._scale)
        top = pad
        for text, px, weight, colour in ((self._text[0], 19, 600, 0xFFFFFF), (self._text[1], 15, 400, 0xD0C8C0)):
            if not text:
                continue
            font = self._font(px, weight)
            old = self._g.SelectObject(dc, font)
            self._g.SetTextColor(dc, colour)
            self._g.SetBkMode(dc, 1)
            r = self._w.RECT(pad, top, rect.right - pad - int(self._RIGHT * self._scale), 4000 if measure else rect.bottom)
            height = self._u.DrawTextW(dc, text, -1, ctypes.byref(r), 0x10 | 0x800 | (0x400 if measure else 0))  # wrap
            if measure:
                height = r.bottom - r.top
            self._g.SelectObject(dc, old)
            self._g.DeleteObject(font)
            top += height + gap
        return top - gap + pad

    def _screen(self, at: tuple[int, int] | None = None) -> Any:
        """The free part of the screen the owner is working on (or of the one at a point), and its scale."""

        class _Monitor(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint), ("all", self._w.RECT), ("work", self._w.RECT), ("flags", ctypes.c_uint)]

        info = _Monitor(ctypes.sizeof(_Monitor))
        monitor = (self._u.MonitorFromPoint(self._w.POINT(*at), 2) if at
                   else self._u.MonitorFromWindow(self._u.GetForegroundWindow(), 1))
        self._u.GetMonitorInfoW(monitor, ctypes.byref(info))
        dpi_x, dpi_y = ctypes.c_uint(96), ctypes.c_uint(96)
        try:
            sh = ctypes.WinDLL("shcore")
            sh.GetDpiForMonitor.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
            sh.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        except (OSError, AttributeError):
            pass
        self._scale = max(1.0, dpi_x.value / 96)
        return info.work

    def _height(self, width: int) -> int:
        dc = self._u.GetDC(self._hwnd)
        height = self._draw(dc, self._w.RECT(0, 0, width, 4000), measure=True)
        self._u.ReleaseDC(self._hwnd, dc)
        return height

    def _put(self, x: int, y: int, width: int, height: int) -> None:
        round_ = int(22 * self._scale)
        self._u.SetWindowRgn(self._hwnd, self._g.CreateRoundRectRgn(0, 0, width + 1, height + 1, round_, round_), 1)
        self._u.SetWindowPos(self._hwnd, ctypes.c_void_p(-1), x, y, width, height, 0x0010 | 0x0040)  # no activate, show
        self._u.InvalidateRect(self._hwnd, None, 1)
        self._u.UpdateWindow(self._hwnd)

    def _place(self, title: str, body: str) -> None:
        self._text = (title, body)
        work = self._screen()
        width = min(int(520 * self._scale), work.right - work.left - 40)
        height = self._height(width)
        self._put(work.left + (work.right - work.left - width) // 2, work.bottom - height - int(28 * self._scale), width, height)

    def _message(self, hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
        if msg == 0x000F:  # WM_PAINT
            ps = ctypes.create_string_buffer(128)
            dc = self._u.BeginPaint(hwnd, ps)
            rect = self._w.RECT()
            self._u.GetClientRect(hwnd, ctypes.byref(rect))
            brush = self._g.CreateSolidBrush(0x2E2420)  # BGR: a dark blue-grey
            self._u.FillRect(dc, ctypes.byref(rect), brush)
            self._g.DeleteObject(brush)
            self._draw(dc, rect, measure=False)
            self._u.EndPaint(hwnd, ps)
            return 0
        if msg == 0x0021:  # WM_MOUSEACTIVATE
            return 3
        return int(self._u.DefWindowProcW(hwnd, msg, wparam, lparam))


class WinBubble(WinBox):
    """The question bubble: a box that can be moved, closed with its X and typed into. It appears without taking the front
    window; only a click into its text line gives it the keyboard. It opens beside the AI's cursor when the owner can see that,
    otherwise in the upper middle of the screen, or where the owner last dragged it."""

    _CLASS = "CampusSecretaryBubble"
    _STYLE_EX = 0x08000000 | 0x00000008 | 0x00000080 | 0x00080000 | 0x02000000  # as the box, but it can be clicked
    _RIGHT = 26
    _LINE = 34  # height of the text line

    def __init__(self, place_file: Path | None = None, cursor: Any = None) -> None:
        self._place_file, self._cursor = place_file, cursor
        self._beside = False  # it stands beside the cursor now
        self._said: queue.Queue[tuple[str, str]] = queue.Queue()
        super().__init__()

    def ask(self, title: str, body: str, *, typing: bool, seconds: float = 0) -> None:
        self._orders.put((title, body, seconds, typing))

    def hide(self) -> None:
        if self._cursor is not None:
            self._cursor.stay(False)
        super().hide()

    def got(self) -> tuple[str, str] | None:
        """("text", what was typed) or ("closed", ""), once each."""
        try:
            return self._said.get_nowait()
        except queue.Empty:
            return None

    # ---- on the bubble's own thread

    def _setup(self) -> None:
        super()._setup()
        self._edit = self._u.CreateWindowExW(0, "EDIT", "", 0x40000000 | 0x00800000 | 0x80, 0, 0, 10, 10, self._hwnd, None,
                                             self._inst, None)
        self._edit_font: Any = None
        self._line_brush = self._g.CreateSolidBrush(0x4A3F38)

    def _saved(self) -> tuple[int, int] | None:
        try:
            x, y = json.loads(self._place_file.read_text(encoding="utf-8")) if self._place_file else (None, None)
            return int(x), int(y)
        except (OSError, ValueError, TypeError):
            return None

    def _place(self, title: str, body: str) -> None:
        self._text = (title, body)
        spot = self._cursor.spot() if self._cursor is not None else None
        self._beside = spot is not None
        if self._cursor is not None:
            self._cursor.stay(self._beside and self._asks)
        at = None if spot else self._saved()
        work = self._screen(spot or at)
        line = int((self._LINE + 14) * self._scale) if self._asks else 0
        room = work.bottom - work.top - 20
        for wide in (400, 640, 900):  # everything a yes covers must be readable, so a long text gets a wider bubble
            width = min(int(wide * self._scale), work.right - work.left - 20)
            height = self._height(width) + line
            if height <= room * 0.7:
                break
        height, gap = min(height, room), int(24 * self._scale)
        if spot:
            right = spot[0] + int(62 * self._scale)
            x = right if right + width <= work.right else spot[0] - width - gap
            y = spot[1] - gap
        else:
            x, y = at or (work.left + (work.right - work.left - width) // 2, work.top + (work.bottom - work.top) // 10)
        x = max(work.left, min(x, work.right - width))
        y = max(work.top, min(y, work.bottom - height))
        self._u.SetWindowTextW(self._edit, "")
        if self._asks:
            if self._edit_font:
                self._g.DeleteObject(self._edit_font)
            self._edit_font = self._font(16, 400)
            self._u.SendMessageW(self._edit, 0x0030, self._edit_font, None)  # WM_SETFONT
            pad, tall = int(18 * self._scale), int(self._LINE * self._scale)
            self._u.MoveWindow(self._edit, pad, height - pad - tall, width - 2 * pad, tall, 1)
        self._u.ShowWindow(self._edit, 5 if self._asks else 0)
        self._put(x, y, width, height)

    def _on_x(self, x: int, y: int, right: int) -> bool:
        return x >= right - int(38 * self._scale) and y <= int(38 * self._scale)

    def _key(self, msg: Any) -> bool:
        if msg.message != 0x0100 or msg.hWnd != self._edit or msg.wParam not in (0x0D, 0x1B):  # Enter, Esc
            return False
        if msg.wParam == 0x1B:
            self._leave()
            return True
        text = ctypes.create_unicode_buffer(500)
        self._u.GetWindowTextW(self._edit, text, 500)
        if text.value.strip():
            self._said.put(("text", text.value.strip()))
            self.hide()
        return True

    def _leave(self) -> None:
        self._said.put(("closed", ""))
        self.hide()

    def _message(self, hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
        if msg == 0x0084:  # WM_NCHITTEST: the whole bubble moves it, only the X is a button
            at = self._w.POINT(ctypes.c_short(lparam & 0xFFFF).value, ctypes.c_short(lparam >> 16 & 0xFFFF).value)
            self._u.ScreenToClient(hwnd, ctypes.byref(at))
            rect = self._w.RECT()
            self._u.GetClientRect(hwnd, ctypes.byref(rect))
            return 1 if self._on_x(at.x, at.y, rect.right) else 2
        if msg == 0x0133:  # WM_CTLCOLOREDIT: the text line is dark too
            self._g.SetTextColor(wparam, 0xFFFFFF)
            self._g.SetBkColor(wparam, 0x4A3F38)
            return self._line_brush
        if msg == 0x0202:  # WM_LBUTTONUP
            self._leave()
            return 0
        if msg == 0x0210 and wparam & 0xFFFF == 0x0201:  # a click into the text line
            self._u.SetForegroundWindow(hwnd)
            self._u.SetFocus(self._edit)
            return 0
        if msg == 0x0232 and self._place_file and not self._beside:  # WM_EXITSIZEMOVE: moved by hand
            rect = self._w.RECT()
            self._u.GetWindowRect(hwnd, ctypes.byref(rect))
            try:
                self._place_file.write_text(json.dumps([rect.left, rect.top]), encoding="utf-8")
            except OSError:
                pass
            return 0
        return super()._message(hwnd, msg, wparam, lparam)

    def _draw(self, dc: Any, rect: Any, *, measure: bool) -> int:
        if not measure:
            font = self._font(15, 400)
            old = self._g.SelectObject(dc, font)
            self._g.SetTextColor(dc, 0xD0C8C0)
            self._g.SetBkMode(dc, 1)
            r = self._w.RECT(rect.right - int(38 * self._scale), 0, rect.right, int(38 * self._scale))
            self._u.DrawTextW(dc, "\u2715", -1, ctypes.byref(r), 0x1 | 0x4 | 0x20)  # centred, one line
            self._g.SelectObject(dc, old)
            self._g.DeleteObject(font)
        return super()._draw(dc, rect, measure=measure)


class WinMouth:
    """The voices that come with Windows (SAPI). Without a Cantonese voice, Cantonese stays on the screen only."""

    _NOW = 1 | 2 | 8  # in the background, instead of what is being said, with the voice's language in the text

    def __init__(self) -> None:
        self._orders: queue.Queue[str | None] = queue.Queue()
        self._speaking = threading.Event()
        self._thread = threading.Thread(target=self._run, name="voice-mouth", daemon=True)
        self._thread.start()

    def busy(self) -> bool:
        return self._speaking.is_set() and self._thread.is_alive()

    def say(self, text: str, zh: bool) -> None:
        self._speaking.set()
        self._orders.put(f'<voice required="Language={"C04" if zh else "409"}">{escape(text)}</voice>')

    def hush(self) -> None:
        self._orders.put("")

    def close(self) -> None:
        self._orders.put(None)
        self._thread.join(2)

    def _run(self) -> None:
        ole = ctypes.WinDLL("ole32")
        ole.CoCreateInstance.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_char_p, ctypes.c_void_p]
        ole.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        ole.CoInitializeEx(None, 0)
        voice = ctypes.c_void_p()
        try:
            cls = uuid.UUID("96749377-3391-11d2-9ee3-00c04f797396").bytes_le  # SpVoice
            iid = uuid.UUID("6c44df74-72b9-4992-a1ec-ef996e0422d4").bytes_le  # ISpVoice
            if ole.CoCreateInstance(cls, None, 23, iid, ctypes.byref(voice)) or not voice:
                return
            table = ctypes.cast(ctypes.cast(voice, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
            speak = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p)(table[20])
            release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])
            finished = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint)(table[32])  # WaitUntilDone
            while True:
                try:
                    order = self._orders.get(timeout=0.05 if self._speaking.is_set() else None)
                except queue.Empty:
                    if finished(voice, 0) == 0:
                        self._speaking.clear()
                    continue
                if order is None:
                    break
                # no such voice, or no sound device: the box says the same
                if speak(voice, order, self._NOW, None) < 0 or not order:
                    self._speaking.clear()
            speak(voice, "", self._NOW, None)
            release(voice)
        finally:
            ole.CoUninitialize()


def make_parts(
    ear: Any,
    place_file: Path | None = None,
    *,
    tts_url: str = "",
    tts_model: str = "",
) -> Parts:
    from secretary.collectors import pointer
    from secretary.voice.cursor import WinCursor
    from secretary.voice.local_tts import LocalHttpMouth, is_loopback_tts_url

    cursor = WinCursor()
    pointer.listen(cursor.to)
    win_mouth = WinMouth()
    mouth: Any = (
        LocalHttpMouth(tts_url, model=tts_model, fallback=win_mouth)
        if is_loopback_tts_url(tts_url)
        else win_mouth
    )
    return Parts(WinKeys(), WinMic(), ear, WinBox(), mouth, WinBubble(place_file, cursor), cursor)
