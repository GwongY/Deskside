"""Windows' side of `clicked.py`: which box has the caret, and one paste at it. Stdlib only.

The paste is Ctrl+V with the text on the clipboard for a third of a second. It is marked so that Windows' clipboard history,
its cloud copy and clipboard programs leave it alone, and what the owner had copied, a picture too, is put back.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from contextlib import suppress
from ctypes import wintypes
from typing import Any

from secretary.collectors.desktop.clicked import MAX_BOX_CHARS, Kind, Spot, is_ours
from secretary.collectors.desktop.policy import DesktopError
from secretary.collectors.desktop.real_input import RealInput

_IID_TEXT_PATTERN = "{32eba289-3583-42c9-9c59-3b6d9a1e9b6a}"
_UIA_TEXT_PATTERN = 10014
_EDIT, _COMBOBOX, _DOCUMENT = 50004, 50003, 50030
_EM_REPLACESEL, _WM_GETTEXTLENGTH = 0x00C2, 0x000E
_ES_PASSWORD, _ES_READONLY = 0x20, 0x800
_READ_ONLY_STATE = 0x40
_HELD = (0x10, 0x11, 0x12, 0x5B, 0x5C, 0x01, 0x02)  # Shift, Ctrl, Alt, both Windows keys, both mouse buttons
_NOT_BYTES = frozenset({2, 3, 9, 14, 0x80, 0x81, 0x82, 0x83, 0x8E})  # clipboard kinds that are handles, not memory
_LARGE_PX = 70  # a box this high takes more than two lines
_MAX_CLIPBOARD = 64 * 1024 * 1024
_KEEP_OUT = (("ExcludeClipboardContentFromMonitorProcessing", 1), ("CanIncludeInClipboardHistory", 0),
             ("CanUploadToCloudClipboard", 0))


def _user32() -> Any:
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetForegroundWindow.restype = ctypes.c_void_p
    return u


def front_window() -> int:
    return int(_user32().GetForegroundWindow() or 0)


class Clipboard(RealInput):
    """Keyboard and clipboard for one paste."""

    def everything(self) -> list[tuple[int, bytes]]:
        """All the owner copied that is plain memory (text, pictures, files, rich text)."""
        out: list[tuple[int, bytes]] = []
        room, kind = _MAX_CLIPBOARD, 0
        self._k.GlobalSize.restype, self._k.GlobalSize.argtypes = ctypes.c_size_t, [ctypes.c_void_p]
        self._open_clipboard()
        try:
            while kind := int(self._u.EnumClipboardFormats(kind)):
                if kind in _NOT_BYTES or 0x300 <= kind <= 0x3FF:
                    continue
                handle = self._u.GetClipboardData(kind)
                size = int(self._k.GlobalSize(handle)) if handle else 0
                if not size:
                    continue
                room -= size
                if room < 0:
                    raise DesktopError("What you copied is too large to put aside.")
                raw = self._k.GlobalLock(handle)
                if raw:
                    out.append((kind, ctypes.string_at(raw, size)))
                    self._k.GlobalUnlock(handle)
        finally:
            self._u.CloseClipboard()
        return out

    def fill(self, items: list[tuple[int, bytes]]) -> None:
        self._open_clipboard()
        try:
            self._u.EmptyClipboard()
            for kind, data in items:
                handle = self._k.GlobalAlloc(0x0002, len(data))
                if not handle:
                    continue
                ctypes.memmove(self._k.GlobalLock(handle), data, len(data))
                self._k.GlobalUnlock(handle)
                if not self._u.SetClipboardData(kind, handle):
                    self._k.GlobalFree(handle)
        finally:
            self._u.CloseClipboard()

    def paste_here(self, window: int, text: str) -> bool:
        """False when nothing was pressed."""
        before = self.everything()
        secret = [(int(self._u.RegisterClipboardFormatW(name)), value.to_bytes(4, "little")) for name, value in _KEEP_OUT]
        self.fill([(13, (text.replace("\r\n", "\n").replace("\n", "\r\n") + "\0").encode("utf-16-le")), *secret])
        ours = int(self._u.GetClipboardSequenceNumber())
        try:
            if int(self._u.GetForegroundWindow() or 0) != window or any(self._u.GetAsyncKeyState(k) & 0x8000 for k in _HELD):
                return False
            down, up = self._key(0x11), self._key(0x11, up=True)
            self._send([down, self._key(0x56), self._key(0x56, up=True), up])
            time.sleep(0.4)  # the app reads the clipboard a moment after the keys
            return True
        finally:
            if int(self._u.GetClipboardSequenceNumber()) == ours:  # he copied nothing else meanwhile
                self.fill(before)


class WindowsEyes:
    _kept = threading.local()

    @classmethod
    def for_this_thread(cls) -> WindowsEyes:
        got = getattr(cls._kept, "eyes", None)
        if got is None:
            got = cls._kept.eyes = cls()
        return got

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise DesktopError("This works on Windows only.")
        from secretary.collectors.desktop.win_uia import Win32DesktopBackend

        self._b = Win32DesktopBackend()  # for reading only: its buttons and typing are never used here
        self._u = _user32()
        self._u.SendMessageTimeoutW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, ctypes.c_void_p, wintypes.UINT,
                                                wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        self._u.GetWindow.restype, self._u.GetWindow.argtypes = ctypes.c_void_p, [ctypes.c_void_p, wintypes.UINT]
        self._u.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._input: Clipboard | None = None

    # ---- windows

    def front(self) -> int:
        return int(self._u.GetForegroundWindow() or 0)

    def about(self, window: int) -> Spot:
        return Spot(window=window, process=self._b._process_name(window), title=self._b._window_title(window),
                    window_class=self._b._class_of(window))

    def behind(self, window: int) -> int:
        """The window he had in front before this one: the next real one below it."""
        hidden, now = wintypes.DWORD(0), ctypes.c_void_p(window)
        dwm = ctypes.WinDLL("dwmapi")
        for _ in range(400):
            now = ctypes.c_void_p(self._u.GetWindow(now, 2))
            if not now.value:
                break
            style = self._u.GetWindowLongW(now, -20) & 0xFFFFFFFF
            if not self._u.IsWindowVisible(now) or style & 0x08000080 or not self._u.GetWindowTextLengthW(now):
                continue  # not shown, a small tool window, one that never takes the keyboard, or no title
            dwm.DwmGetWindowAttribute(now, 14, ctypes.byref(hidden), 4)
            if hidden.value or self._b._class_of(now.value) in ("Progman", "WorkerW", "Shell_TrayWnd"):
                continue
            if is_ours(self.about(now.value)):
                continue
            return 0 if self._u.IsIconic(now) else int(now.value)
        return 0

    def bring_forward(self, window: int) -> bool:
        real = self._real()
        for attempt in range(3):
            if self.front() == window:
                return True
            if attempt:  # Windows lets a program change the front only after an input; Alt alone changes nothing
                with suppress(DesktopError):
                    real._send([real._key(0x12), real._key(0x12, up=True)])
            self._u.SetForegroundWindow(ctypes.c_void_p(window))
            time.sleep(0.12)
        return self.front() == window

    def _real(self) -> Clipboard:
        if self._input is None:
            self._input = Clipboard()
        return self._input

    def owner_still_for(self) -> float:
        if any(self._u.GetAsyncKeyState(k) & 0x8000 for k in _HELD):
            return 0.0
        return self._real()._idle_s()

    # ---- the box with the caret

    def _native(self, window: int) -> int:
        """The ordinary Windows text box that has the caret, else 0."""
        class _Gui(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                        *((n, ctypes.c_void_p) for n in ("active", "focus", "capture", "menu", "move", "caret")), ("rect", wintypes.RECT)]

        info = _Gui(size=ctypes.sizeof(_Gui))
        thread = self._u.GetWindowThreadProcessId(ctypes.c_void_p(window), None)
        if not self._u.GetGUIThreadInfo(thread, ctypes.byref(info)) or not info.focus:
            return 0
        return int(info.focus) if self._is_edit(int(info.focus)) else 0

    def _is_edit(self, native: int) -> bool:
        cls = self._b._class_of(native).casefold()
        return cls in ("edit", "richedit") or cls.startswith("richedit") or ".edit." in cls or ".richedit" in cls

    def _style(self, native: int) -> int:
        return self._u.GetWindowLongW(ctypes.c_void_p(native), -16) & 0xFFFFFFFF

    def caret(self, *, words: bool = False) -> Spot | None:
        b = self._b
        b._on_this_thread()
        if b._uia_obj is None:
            return None
        el = ctypes.c_void_p()
        if b._vtbl_fn(b._uia_obj, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(b._uia_obj, ctypes.byref(el)) != 0 or not el.value:
            return None
        try:
            window = self.front()
            number = self._number(el, 21)
            label = self._words(el, 23)[:120]
            box_id = self._id(el)
            if self._number(el, 35):
                return Spot(window=window, kind="secret", label=label, box_id=box_id)
            native = self._native(window)
            if native and self._style(native) & _ES_PASSWORD:
                return Spot(window=window, kind="secret", label=label, box_id=box_id)
            kind = self._kind(el, number, native)
            text = marked = ""
            if words and kind == "box":
                text, marked = self._text(el)
                text = self._own_text(el, text)
            # a browser's address bar has no word of its own in every language, but always the same name inside
            inside = f"{self._words(el, 30)} {self._words(el, 29)}".casefold()
            if "omnibox" in inside or "urlbar" in inside:
                label = "omnibox"
            return Spot(window=window, kind=kind, label=label, box_id=box_id, native=native if kind == "box" else 0, text=text, marked=marked)
        finally:
            b._release(el)

    # ---- the boxes of a web page

    def _page_elements(self, window: int) -> list[Any]:
        """What could be a box of the page; the caller releases each. The browser's own address and search bars lie outside the page."""
        b = self._b
        b._on_this_thread()
        out, found = [], b._entries(window)
        page = next((n.rect for _el, n in found if n.control_type == "document" and n.rect is not None and n.rect.width > 0), None)
        for el, node in found:
            if page is not None and node.is_enabled and not node.is_password and node.control_type in ("edit", "combobox", "document") and node.rect is not None \
                    and node.rect.width > 0 and page.left <= node.rect.center[0] <= page.right and page.top <= node.rect.top:
                out.append((el, node))
            else:
                b._release(el)
        return out

    def boxes(self, window: int) -> list[Spot]:
        found, seen = [], set()
        for el, node in self._page_elements(window):
            try:
                box_id = self._id(el)
                if box_id and box_id not in seen and self._kind(el, self._number(el, 21), 0) == "box":
                    seen.add(box_id)
                    label = self._words(el, 23)[:120]
                    found.append(Spot(window=window, kind="box", label=label, box_id=box_id, text=self._own_text(el, self._text(el)[0]),
                                      large=node.rect.height >= _LARGE_PX))
            finally:
                self._b._release(el)
        return found

    def focus(self, box: Spot) -> bool:
        """The browser moves its caret into the box itself: no click, and the page's buttons are not reached."""
        done = False
        for el, _node in self._page_elements(box.window):
            try:
                if not done and self._id(el) == box.box_id and self.front() == box.window:
                    done = self._b._vtbl_fn(el, 3, ctypes.c_long)(el) == 0
            finally:
                self._b._release(el)
        return done

    def _kind(self, el: Any, number: int, native: int) -> Kind:
        if native:
            return "other" if self._style(native) & _ES_READONLY else "box"
        b = self._b
        value = b._get_pattern(el, 10002, "{a94cd8b1-0844-4cd6-9d2d-640537ab39e9}")
        if value is not None:
            fixed = ctypes.c_int(1)
            ok = b._vtbl_fn(value, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(value, ctypes.byref(fixed)) == 0
            b._release(value)
            if ok:
                if not fixed.value:
                    return "box"
                return "unknown" if number == _DOCUMENT else "other"  # a page that has not told its boxes yet looks like this
        if number in (_EDIT, _COMBOBOX):
            return "box"
        if number == _DOCUMENT and not self._state(el) & _READ_ONLY_STATE:  # Word: a page to write on, without a value
            pat = b._get_pattern(el, _UIA_TEXT_PATTERN, _IID_TEXT_PATTERN)
            b._release(pat)
            return "box" if pat is not None else "unknown"
        return "unknown" if number in (50033, 50032) else "other"

    def _number(self, el: Any, index: int) -> int:
        out = ctypes.c_int(0)
        self._b._vtbl_fn(el, index, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(out))
        return int(out.value)

    def _words(self, el: Any, index: int) -> str:
        out = ctypes.c_void_p()
        self._b._vtbl_fn(el, index, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(out))
        return self._b._read_bstr(out).strip()

    def _state(self, el: Any) -> int:
        pat = self._b._get_pattern(el, 10018, "{828055ad-355b-4435-86d5-3b51c14a9b1b}")
        if pat is None:
            return _READ_ONLY_STATE
        out = ctypes.c_ulong(_READ_ONLY_STATE)
        self._b._vtbl_fn(pat, 11, ctypes.c_long, ctypes.POINTER(ctypes.c_ulong))(pat, ctypes.byref(out))
        self._b._release(pat)
        return int(out.value)

    def _id(self, el: Any) -> tuple[int, ...]:
        arr = ctypes.c_void_p()
        if self._b._vtbl_fn(el, 4, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(arr)) != 0 or not arr.value:
            return ()
        ole = ctypes.WinDLL("oleaut32")
        try:
            low, high, one = ctypes.c_long(0), ctypes.c_long(-1), ctypes.c_long(0)
            ole.SafeArrayGetLBound(arr, 1, ctypes.byref(low))
            ole.SafeArrayGetUBound(arr, 1, ctypes.byref(high))
            out = []
            for i in range(low.value, high.value + 1):
                ole.SafeArrayGetElement(arr, ctypes.byref(ctypes.c_long(i)), ctypes.byref(one))
                out.append(one.value)
            return tuple(out)
        finally:
            ole.SafeArrayDestroy(arr)

    def _own_text(self, el: Any, text: str) -> str:
        """An empty box on a web page gives its name, its grey hint or a sign for "nothing" as its text: that is no text."""
        text = text.replace("\ufffc", "")
        hint = len(text) <= 200 and "\n" not in text.strip() and not self._b._read_value(el).strip()
        return "" if hint else text

    def _text(self, el: Any) -> tuple[str, str]:
        """(what stands in the box, what is marked in it), never of a password box."""
        b, whole, marked = self._b, "", ""
        pat = b._get_pattern(el, _UIA_TEXT_PATTERN, _IID_TEXT_PATTERN)
        if pat is None:
            return b._read_value(el, MAX_BOX_CHARS), ""
        void_p = ctypes.POINTER(ctypes.c_void_p)
        with suppress(OSError):
            rng = ctypes.c_void_p()
            if b._vtbl_fn(pat, 7, ctypes.c_long, void_p)(pat, ctypes.byref(rng)) == 0:
                whole = self._range(rng)
            some, first, count = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_int(0)
            if b._vtbl_fn(pat, 5, ctypes.c_long, void_p)(pat, ctypes.byref(some)) == 0 and some.value:
                b._vtbl_fn(some, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(some, ctypes.byref(count))
                if count.value and b._vtbl_fn(some, 4, ctypes.c_long, ctypes.c_int, void_p)(some, 0, ctypes.byref(first)) == 0:
                    marked = self._range(first)
                b._release(some)
        b._release(pat)
        return whole, marked

    def _range(self, rng: Any) -> str:
        if not rng.value:
            return ""
        out = ctypes.c_void_p()
        self._b._vtbl_fn(rng, 12, ctypes.c_long, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(rng, MAX_BOX_CHARS, ctypes.byref(out))
        self._b._release(rng)
        return self._b._read_bstr(out)

    # ---- writing

    def put_in_native(self, native: int, text: str) -> bool | None:
        """An ordinary Windows text box takes a text at its caret by one message, with undo, and its window stays where it is."""
        if not self._u.IsWindow(ctypes.c_void_p(native)) or not self._is_edit(native) or self._style(native) & (_ES_PASSWORD | _ES_READONLY):
            return False
        words = ctypes.create_unicode_buffer(text.replace("\r\n", "\n").replace("\n", "\r\n"))
        got = ctypes.c_size_t(0)

        def length() -> int | None:
            ok = self._u.SendMessageTimeoutW(native, _WM_GETTEXTLENGTH, 0, None, 2, 1500, ctypes.byref(got))
            return int(got.value) if ok else None

        before = length()
        if before is None:
            return False
        sent = self._u.SendMessageTimeoutW(native, _EM_REPLACESEL, 1, ctypes.cast(words, ctypes.c_void_p), 2, 5000, ctypes.byref(got))
        if sent and length() == before and text:
            return None  # it took nothing: the ordinary paste is tried, at the same caret
        return bool(sent)

    def paste(self, window: int, text: str) -> bool:
        try:
            return self._real().paste_here(window, text)
        except DesktopError:
            return False
