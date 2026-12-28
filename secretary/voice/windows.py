"""The Windows side of hold-to-talk: the key, the microphone, the small box and the voice. Standard library only
(the voice uses pywin32 when it is there). Nothing here takes the front window, the mouse or the keyboard."""
from __future__ import annotations

import array
import ctypes
import io
import queue
import threading
import time
import wave
from typing import Any

from secretary.voice.service import NoMicrophone, Parts

RATE = 16000


class WinKeys:
    """Looks at the key's state. It installs no keyboard hook and keeps no record of what is typed."""

    _MINE = {0xA3: {0x11, 0xA3}, 0xA5: {0x12, 0xA5, 0x11, 0xA2}}  # what Windows reports together with the key

    def __init__(self) -> None:
        self._state = ctypes.WinDLL("user32").GetAsyncKeyState
        self._state.restype, self._state.argtypes = ctypes.c_short, [ctypes.c_int]

    def down(self, vk: int) -> bool:
        return bool(self._state(vk) & 0x8000)

    def other_down(self, vk: int) -> bool:
        mine = self._MINE.get(vk, {vk})
        return any(self._state(k) & 0x8000 for k in range(0x08, 0xE0) if k not in mine)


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
        self._buffer = ctypes.create_string_buffer(RATE * 2 * self._SECONDS)
        self._header = _Header(ctypes.addressof(self._buffer), len(self._buffer))
        size = ctypes.sizeof(_Header)
        if (self._mm.waveInPrepareHeader(handle, ctypes.byref(self._header), size)
                or self._mm.waveInAddBuffer(handle, ctypes.byref(self._header), size) or self._mm.waveInStart(handle)):
            self._mm.waveInReset(handle)
            self._mm.waveInUnprepareHeader(handle, ctypes.byref(self._header), size)
            self._mm.waveInClose(handle)
            raise NoMicrophone
        self._handle = handle

    def stop(self) -> tuple[bytes, float, int]:
        handle, self._handle = self._handle, None
        if handle is None:
            return b"", 0.0, 0
        self._mm.waveInReset(handle)  # hands back the part that is filled
        raw = self._buffer.raw[:self._header.recorded // 2 * 2]
        self._mm.waveInUnprepareHeader(handle, ctypes.byref(self._header), ctypes.sizeof(_Header))
        self._mm.waveInClose(handle)
        ctypes.memset(self._buffer, 0, len(self._buffer))
        return wav_of(raw)


def wav_of(raw: bytes) -> tuple[bytes, float, int]:
    samples = array.array("h", raw)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(raw)
    return out.getvalue(), len(samples) / RATE, max((abs(s) for s in samples), default=0)


_WNDPROC = ctypes.CFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)


class WinBox:
    """A small dark box near the bottom of the screen, above all windows. Clicks go through it and it never gets the
    keyboard. It has its own thread, because a window belongs to the thread that made it."""

    _CLASS = "CampusSecretaryVoiceBox"
    _STYLE_EX = 0x08000000 | 0x00000008 | 0x00000080 | 0x00000020 | 0x00080000  # no activate, on top, tool, click-through

    def __init__(self) -> None:
        self._orders: queue.Queue[tuple[str, str, float] | None] = queue.Queue()
        self._text = ("", "")
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name="voice-box", daemon=True)
        self._thread.start()

    def show(self, title: str, body: str = "", seconds: float = 0) -> None:
        self._orders.put((title, body, seconds))

    def hide(self) -> None:
        self._orders.put(("", "", 0))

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
            (u, "PeekMessageW", i, [p, p, n, n, n]), (u, "DispatchMessageW", ctypes.c_ssize_t, [p]),
            (u, "GetForegroundWindow", p, []), (u, "MonitorFromWindow", p, [p, n]), (u, "GetMonitorInfoW", i, [p, p]),
            (u, "UnregisterClassW", i, [ctypes.c_wchar_p, p]),
            (g, "CreateSolidBrush", p, [n]), (g, "CreateRoundRectRgn", p, [i] * 6), (g, "SelectObject", p, [p, p]),
            (g, "DeleteObject", i, [p]), (g, "SetTextColor", n, [p, n]), (g, "SetBkMode", i, [p, i]),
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
        u.SetLayeredWindowAttributes(self._hwnd, 0, 238, 2)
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
                title, body, seconds = order
                until = time.monotonic() + seconds if seconds else 0.0
                if title:
                    self._place(title, body)
                else:
                    self._u.ShowWindow(self._hwnd, 0)
        finally:
            self._u.DestroyWindow(self._hwnd)
            self._u.UnregisterClassW(self._CLASS, self._inst)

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
            r = self._w.RECT(pad, top, rect.right - pad, 4000 if measure else rect.bottom)
            height = self._u.DrawTextW(dc, text, -1, ctypes.byref(r), 0x10 | 0x800 | (0x400 if measure else 0))  # wrap
            if measure:
                height = r.bottom - r.top
            self._g.SelectObject(dc, old)
            self._g.DeleteObject(font)
            top += height + gap
        return top - gap + pad

    def _place(self, title: str, body: str) -> None:
        self._text = (title, body)

        class _Monitor(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint), ("all", self._w.RECT), ("work", self._w.RECT), ("flags", ctypes.c_uint)]

        info = _Monitor(ctypes.sizeof(_Monitor))
        monitor = self._u.MonitorFromWindow(self._u.GetForegroundWindow(), 1)  # the screen the owner is working on
        self._u.GetMonitorInfoW(monitor, ctypes.byref(info))
        work = info.work
        dpi_x, dpi_y = ctypes.c_uint(96), ctypes.c_uint(96)
        try:
            sh = ctypes.WinDLL("shcore")
            sh.GetDpiForMonitor.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
            sh.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        except (OSError, AttributeError):
            pass
        self._scale = max(1.0, dpi_x.value / 96)
        width = min(int(520 * self._scale), work.right - work.left - 40)
        dc = self._u.GetDC(self._hwnd)
        height = self._draw(dc, self._w.RECT(0, 0, width, 4000), measure=True)
        self._u.ReleaseDC(self._hwnd, dc)
        x = work.left + (work.right - work.left - width) // 2
        y = work.bottom - height - int(28 * self._scale)
        round_ = int(22 * self._scale)
        self._u.SetWindowRgn(self._hwnd, self._g.CreateRoundRectRgn(0, 0, width + 1, height + 1, round_, round_), 1)
        self._u.SetWindowPos(self._hwnd, ctypes.c_void_p(-1), x, y, width, height, 0x0010 | 0x0040)  # no activate, show
        self._u.InvalidateRect(self._hwnd, None, 1)
        self._u.UpdateWindow(self._hwnd)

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


class WinMouth:
    """The voices that come with Windows. Without a Cantonese voice, Cantonese stays on the screen only."""

    _PLACES = (r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices", r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech\Voices")

    def __init__(self) -> None:
        self._orders: queue.Queue[tuple[str, bool] | str | None] = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="voice-mouth", daemon=True)
        self._thread.start()

    def say(self, text: str, zh: bool) -> None:
        self._orders.put((text, zh))

    def hush(self) -> None:
        self._orders.put("hush")

    def close(self) -> None:
        self._orders.put(None)
        self._thread.join(2)

    def _voices(self, client: Any) -> dict[bool, Any]:
        found: dict[bool, Any] = {}
        for place in self._PLACES:
            for zh, language in ((True, "C04"), (False, "409")):
                if zh in found:
                    continue
                try:
                    category = client.Dispatch("SAPI.SpObjectTokenCategory")
                    category.SetId(place, False)
                    tokens = category.EnumerateTokens(f"Language={language}")
                    if tokens.Count:
                        found[zh] = tokens.Item(0)
                except Exception:  # noqa: BLE001 - a place that is not there
                    continue
        return found

    def _run(self) -> None:
        try:
            import pythoncom
            import win32com.client as client
        except ImportError:
            return
        pythoncom.CoInitialize()
        try:
            voice = client.Dispatch("SAPI.SpVoice")
            voices = self._voices(client)
            while (order := self._orders.get()) is not None:
                if order == "hush":
                    voice.Speak("", 3)  # stop what is being said
                elif isinstance(order, tuple) and order[1] in voices:
                    voice.Voice = voices[order[1]]
                    voice.Speak(order[0], 3 | 16)  # plain text, in the background, instead of what is being said
        except Exception:  # noqa: BLE001 - no sound device: the box says the same
            return
        finally:
            voice = voices = None
            pythoncom.CoUninitialize()


def make_parts(ear: Any) -> Parts:
    return Parts(WinKeys(), WinMic(), ear, WinBox(), WinMouth())
