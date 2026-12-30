"""Our own Windows UI Automation + MSAA backend (pure stdlib ctypes, zero external dependencies).

Design decision (Bosco, 22 Dec 2026): write our own UI Automation layer rather than adopting
Cua Driver as a library. Handles:
- Window enumeration via user32 `EnumWindows` + `QueryFullProcessImageNameW`.
- UI Automation COM (`UIAutomationCore.dll` `CUIAutomation`) tree walking & background patterns.
- Automatic MSAA fallback (`oleacc.dll` `AccessibleObjectFromWindow` / `IAccessible`) for legacy apps
  when UIA yields no controls or fails, including `STATE_SYSTEM_PROTECTED` password detection.
- Background window PNG capture via `PrintWindow(..., PW_RENDERFULLCONTENT=2)` + pure-Python PNG encoder.
- The background functions never move the real mouse or take the focus; the `*_foreground` ones do (`real_input.py`),
  and only `SafeDesktopSurface` decides when they may be used.
- A window that tells Windows nothing about its buttons is read from its picture (`screen_read.py`).
- Safe to import on Linux/macOS (only raises `DesktopUnavailableError` on instantiation outside Windows).
"""
from __future__ import annotations

import os
import struct
import sys
import threading
import time
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from secretary.collectors.desktop.policy import (
    CAPTION_BUTTONS,
    BackgroundInputRefusedError,
    DesktopError,
    DesktopUnavailableError,
    Rect,
    normalize_shortcut,
)
from secretary.collectors.desktop.stay_awake import StayAwake
from secretary.collectors.desktop.surface import PICTURE, RawDesktopNode, RawDesktopTree, WindowInfo

STATE_SYSTEM_PROTECTED = 0x20000000
STATE_SYSTEM_UNAVAILABLE = 0x00000001
OBJID_CLIENT = 0xFFFFFFFC
PW_RENDERFULLCONTENT = 0x00000002
WM_MOUSEWHEEL = 0x020A
WHEEL_DELTA = 120
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_MAX_NODES = 600
_MAX_DEPTH = 60  # apps made with web or modern Windows parts nest their buttons deep
_LONG_TEXT = 60  # a longer piece of a picture is something to read, not a button


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _rgba_to_png(width: int, height: int, bgra_bytes: bytes) -> bytes:
    """Encode raw top-down BGRA pixel bytes into a valid PNG (pure stdlib, cross-platform)."""
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise ValueError("image dimensions must be positive")
    expected = w * h * 4
    if len(bgra_bytes) < expected:
        raise ValueError("pixel buffer shorter than width * height * 4")
    raw_rows = bytearray()
    stride = w * 4
    for y in range(h):
        raw_rows.append(0)  # filter type 0 (None)
        row = bgra_bytes[y * stride : (y + 1) * stride]
        for x in range(0, stride, 4):
            b, g, r, a = row[x], row[x + 1], row[x + 2], row[x + 3]
            raw_rows.extend((r, g, b, a))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)  # 8-bit RGBA
    idat = zlib.compress(bytes(raw_rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


# Verified against Windows SDK UIAutomationClient.idl
_VTBL_UIA_ELEM_FROM_HANDLE = 6
_VTBL_UIA_ELEM_FROM_POINT = 7
_VTBL_UIA_CONTROL_VIEW_WALKER = 14
_VTBL_WALKER_FIRST_CHILD = 4
_VTBL_WALKER_NEXT_SIBLING = 6
_VTBL_ELEM_GET_PATTERN_AS = 14
_VTBL_ELEM_CONTROL_TYPE = 21
_VTBL_ELEM_NAME = 23
_VTBL_ELEM_IS_ENABLED = 28
_VTBL_ELEM_AUTOMATION_ID = 29
_VTBL_ELEM_IS_PASSWORD = 35
_VTBL_ELEM_BOUNDING_RECT = 43

_IID_INVOKE_PATTERN = "{fb377fbe-8ea6-46d5-9c73-6499642d3059}"
_IID_VALUE_PATTERN = "{a94cd8b1-0844-4cd6-9d2d-640537ab39e9}"
_IID_SELECTION_ITEM_PATTERN = "{a8efa66a-0fda-421a-9194-38021f3578ea}"

# UIA control type id -> short human role
_UIA_TYPES: dict[int, str] = {
    50000: "button",
    50001: "calendar",
    50002: "checkbox",
    50003: "combobox",
    50004: "edit",
    50005: "hyperlink",
    50006: "image",
    50007: "listitem",
    50008: "list",
    50009: "menu",
    50010: "menubar",
    50011: "menuitem",
    50013: "radiobutton",
    50014: "scrollbar",
    50018: "tab",
    50019: "tabitem",
    50020: "text",
    50023: "tree",
    50024: "treeitem",
    50028: "datagrid",
    50029: "dataitem",
    50030: "document",
    50033: "pane",
    50034: "header",
}

_UIA_INVOKE_PATTERN = 10000
_UIA_SELECTION_ITEM_PATTERN = 10010
_UIA_VALUE_PATTERN = 10002
_UIA_TOGGLE_PATTERN = 10015
_UIA_EXPAND_PATTERN = 10005
_UIA_LEGACY_PATTERN = 10018
_IID_TOGGLE_PATTERN = "{94cf8058-9b8d-4ab9-8bfd-4cd0a33c8c70}"
_IID_EXPAND_PATTERN = "{619be086-1f4e-4ee4-bafa-210128738730}"
_IID_LEGACY_PATTERN = "{828055ad-355b-4435-86d5-3b51c14a9b1b}"
_UIA_SCROLL_PATTERN = 10004
_UIA_TEXT_PATTERN = 10014


class Win32DesktopBackend:
    """Native Windows UI Automation + MSAA backend using stdlib `ctypes` only."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise DesktopUnavailableError("Windows UI Automation is only available on Windows.")
        import ctypes  # noqa: PLC0415

        self._ctypes = ctypes
        self._user32 = ctypes.windll.user32
        self._kernel32 = ctypes.windll.kernel32
        self._gdi32 = ctypes.windll.gdi32
        self._ole32 = ctypes.windll.ole32
        self._oleaut32 = ctypes.windll.oleaut32
        self._oleacc = ctypes.windll.oleacc
        self._thread = 0
        self._held: dict[int, list[tuple[Any, RawDesktopNode]]] = {}  # the elements of the last look at each window
        self._batches: dict[bool, Any] = {}
        self._uia_obj: Any = None
        self._reader: Any = None
        self._last_read: tuple[Any, Any] | None = None  # the newest picture and the words read from it
        self._real: Any = None
        self._typed_at: dict[int, tuple[int, int]] = {}
        self._typed_into: dict[int, Any] = {}  # the box a text was sent to: its window, or for a web app what finds it again
        self._awake = StayAwake(self._user32, hold=self._shown_quietly)
        self.uses_the_mouse = False  # the owner allowed it for this task: the window comes to the front as it is
        self.quiet_start = False  # start an app without giving it the keyboard
        self._woken: set[int] = set()  # web apps that were asked for their buttons before
        self._seen_nodes: tuple[RawDesktopNode, ...] = ()
        self._roots: list[tuple[int, int, int]] = []  # the window and its open menus, with their first and last number
        self._told_active: set[int] = set()  # windows that think they are in use since a click was sent to them
        self._on_this_thread()

    def _on_this_thread(self) -> None:
        """Windows sets these up for each thread, and a chat task may go on in another one. Real pixels are asked for, so a
        place in a window's picture is the place on the screen even with a scaled or second display."""
        if self._thread == threading.get_ident():
            return
        self._thread = threading.get_ident()
        self._ole32.CoInitialize(None)
        self._held, self._batches = {}, {}  # what another thread was given is of no use here
        try:
            self._user32.SetThreadDpiAwarenessContext(self._ctypes.c_void_p(-4))
        except AttributeError:  # before Windows 10 1607
            pass
        self._uia_obj, self._reader = self._create_uia(), None

    # ---- COM helpers (only executed on win32)

    @staticmethod
    def _guid(text: str):
        import ctypes  # noqa: PLC0415

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_ulong),
                ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        clean = text.strip("{}").split("-")
        g = _GUID()
        g.Data1 = int(clean[0], 16)
        g.Data2 = int(clean[1], 16)
        g.Data3 = int(clean[2], 16)
        tail = bytes.fromhex("".join(clean[3:]))
        for i in range(8):
            g.Data4[i] = tail[i]
        return g

    def _create_uia(self) -> Any:
        ctypes = self._ctypes
        clsid_cuia = self._guid("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")  # CUIAutomation
        iid_iuia = self._guid("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")  # IUIAutomation
        ptr = ctypes.c_void_p()
        hr = self._ole32.CoCreateInstance(
            ctypes.byref(clsid_cuia), None, 1, ctypes.byref(iid_iuia), ctypes.byref(ptr)
        )
        if hr != 0 or not ptr.value:
            return None
        return ptr

    def _vtbl_fn(self, com_ptr: Any, index: int, restype: Any, *argtypes: Any):
        ctypes = self._ctypes
        vtbl = ctypes.cast(com_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        return proto(vtbl[index])

    def _release(self, com_ptr: Any) -> None:
        if com_ptr and getattr(com_ptr, "value", None):
            try:
                self._vtbl_fn(com_ptr, 2, self._ctypes.c_ulong)(com_ptr)
            except Exception:  # noqa: BLE001
                pass

    def _hwnd_from_id(self, window_id: str) -> int:
        raw = (window_id or "").strip()
        if raw.startswith("hwnd:"):
            return int(raw[5:])
        return int(raw)

    def _window_title(self, hwnd: int) -> str:
        ctypes = self._ctypes
        length = self._user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        self._user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value

    def _window_rect(self, hwnd: int) -> Rect | None:
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        rc = wintypes.RECT()
        if not self._user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return None
        return Rect(int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))

    def _process_name(self, hwnd: int) -> str:
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        pid = wintypes.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return Path(buf.value).name.lower()
            return ""
        finally:
            self._kernel32.CloseHandle(handle)

    def _window_info(self, hwnd: int) -> WindowInfo:
        title = self._window_title(hwnd)
        proc = self._process_name(hwnd)
        folder = ""
        if proc == "explorer.exe" and Path(title).is_absolute():
            folder = title
        return WindowInfo(
            window_id=f"hwnd:{hwnd}",
            process_name=proc,
            title=title,
            folder_path=folder,
            rect=self._window_rect(hwnd),
        )

    # ---- DesktopBackend protocol methods

    def list_windows(self) -> list[WindowInfo]:
        self._on_this_thread()
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        found: list[WindowInfo] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _lparam):
            if not self._user32.IsWindowVisible(hwnd) or self._is_cloaked(hwnd):
                return True
            info = self._window_info(int(hwnd))
            if info.title:
                found.append(info)
            return True

        self._user32.EnumWindows(_cb, 0)
        return found

    def _is_cloaked(self, hwnd: int) -> bool:
        """Store apps keep an invisible window that Windows still calls visible."""
        ctypes = self._ctypes
        flag = ctypes.c_int(0)
        try:
            ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), 14, ctypes.byref(flag), 4)
        except OSError:
            return False
        return bool(flag.value)

    def _read_bstr(self, ptr: Any) -> str:
        ctypes = self._ctypes
        if not ptr or not getattr(ptr, "value", None):
            return ""
        try:
            return ctypes.wstring_at(ptr.value) or ""
        finally:
            self._oleaut32.SysFreeString(ptr)

    def _batch(self, whole: bool) -> Any:
        """What Windows is to hand over in one answer: every field for an element and its children, or for all below it."""
        if whole not in self._batches:
            ctypes = self._ctypes
            req = ctypes.c_void_p()
            if self._vtbl_fn(self._uia_obj, 20, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(self._uia_obj, ctypes.byref(req)) != 0:
                return None
            for prop in (30001, 30003, 30005, 30010, 30011, 30019, 30020, 30024):
                self._vtbl_fn(req, 3, ctypes.c_long, ctypes.c_int)(req, prop)
            self._vtbl_fn(req, 7, ctypes.c_long, ctypes.c_int)(req, 7 if whole else 3)
            self._batches[whole] = req
        return self._batches[whole]

    def _entries(self, hwnd: int) -> list[tuple[Any, RawDesktopNode]]:
        """Every named control of a window in reading order, each with its element, which the caller releases.

        One question for each element, and one for a whole web page, instead of eight for each: a look at a web app takes a
        fraction of the time. A web page inside a Windows app lists its own window again below itself: seen once is enough."""
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        void_p, int_p = ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_int)
        found: list[tuple[Any, RawDesktopNode]] = []
        if self._uia_obj is None or self._batch(False) is None or self._batch(True) is None:
            return found
        root = ctypes.c_void_p()
        hr = self._vtbl_fn(self._uia_obj, 10, ctypes.c_long, wintypes.HWND, ctypes.c_void_p, void_p)(
            self._uia_obj, hwnd, self._batch(False), ctypes.byref(root))
        if hr != 0 or not root.value:
            return found
        windows: set[int] = set()

        def number(el: Any, index: int) -> int:
            out = ctypes.c_int(0)
            self._vtbl_fn(el, index, ctypes.c_long, int_p)(el, ctypes.byref(out))
            return out.value

        def words(el: Any, index: int) -> str:
            out = ctypes.c_void_p()
            self._vtbl_fn(el, index, ctypes.c_long, void_p)(el, ctypes.byref(out))
            return self._read_bstr(out).strip()

        def _visit(el: Any, depth: int, known: bool) -> None:
            """`known`: everything below is here already."""
            own = ctypes.c_void_p()
            self._vtbl_fn(el, 68, ctypes.c_long, void_p)(el, ctypes.byref(own))
            if own.value and own.value in windows:
                return
            windows.add(own.value or 0)
            kind = number(el, 53)
            role, label = _UIA_TYPES.get(kind, "pane"), words(el, 55)[:120]
            if role == "document" and depth > 0 and words(el, 72) != "Chrome" and self._written_on(el):
                role = "edit"  # Notepad and other editors: the page itself is the text box
            if depth > 0 and (label or role in ("edit", "button", "listitem")):
                rc, password = wintypes.RECT(), bool(number(el, 67))
                self._vtbl_fn(el, 75, ctypes.c_long, ctypes.POINTER(wintypes.RECT))(el, ctypes.byref(rc))
                node = RawDesktopNode(role, label, automation_id=words(el, 61)[:80], rect=Rect(rc.left, rc.top, rc.right, rc.bottom),
                                      is_password=password, is_enabled=bool(number(el, 60)), supports_background=True, source="uia",
                                      value=self._read_value(el) if role == "edit" and not password else "")
                self._add_ref(el)
                found.append((ctypes.c_void_p(el.value), node))
            if depth >= _MAX_DEPTH:
                return
            holder, below = el, ctypes.c_void_p()
            page = not known and role == "document" and words(el, 72) == "Chrome"
            if not known and depth > 0:
                holder = ctypes.c_void_p()
                if self._vtbl_fn(el, 9, ctypes.c_long, ctypes.c_void_p, void_p)(el, self._batch(page), ctypes.byref(holder)) != 0:
                    return
            try:
                if not holder.value or self._vtbl_fn(holder, 19, ctypes.c_long, void_p)(holder, ctypes.byref(below)) != 0 or not below.value:
                    return
                for i in range(number(below, 3)):
                    if len(found) >= _MAX_NODES:
                        return
                    child = ctypes.c_void_p()
                    if self._vtbl_fn(below, 4, ctypes.c_long, ctypes.c_int, void_p)(below, i, ctypes.byref(child)) == 0 and child.value:
                        try:
                            _visit(child, depth + 1, known or page)
                        finally:
                            self._release(child)
            finally:
                self._release(below)
                if holder is not el:
                    self._release(holder)

        try:
            _visit(root, 0, False)
        except OSError:  # the window went away while it was read
            pass
        finally:
            self._release(root)
        return found

    def _forget(self, hwnd: int) -> None:
        for el, _node in self._held.pop(hwnd, []):
            self._release(el)

    def _walk_uia_nodes(self, hwnd: int) -> tuple[list[RawDesktopNode], str]:
        self._forget(hwnd)
        self._held[hwnd] = self._entries(hwnd)
        nodes = [n for _el, n in self._held[hwnd]]
        texts = [n.label for n in nodes if n.control_type in ("text", "document", "listitem") and n.label]
        return nodes, "\n".join(dict.fromkeys(texts[:300]))

    def _walk_msaa_nodes(self, hwnd: int) -> tuple[list[RawDesktopNode], str]:
        """Fallback to oleacc.dll MSAA (`IAccessible`) for legacy apps that expose no UIA tree."""
        ctypes = self._ctypes
        iid_iacc = self._guid("{618736E0-3C3D-11CF-810C-00AA00389B71}")
        iacc = ctypes.c_void_p()
        hr = self._oleacc.AccessibleObjectFromWindow(
            hwnd, OBJID_CLIENT, ctypes.byref(iid_iacc), ctypes.byref(iacc)
        )
        if hr != 0 or not iacc.value:
            return [], ""

        class _VARIANT(ctypes.Structure):
            _fields_ = [
                ("vt", ctypes.c_ushort),
                ("wReserved1", ctypes.c_ushort),
                ("wReserved2", ctypes.c_ushort),
                ("wReserved3", ctypes.c_ushort),
                ("val", ctypes.c_longlong),
                ("pad", ctypes.c_longlong),
            ]

        nodes: list[RawDesktopNode] = []
        texts: list[str] = []
        try:
            count = ctypes.c_long(0)
            self._vtbl_fn(iacc, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_long))(iacc, ctypes.byref(count))
            n = min(max(0, count.value), _MAX_NODES)
            if n <= 0:
                return [], ""
            arr = (_VARIANT * n)()
            obtained = ctypes.c_long(0)
            hr_ch = self._oleacc.AccessibleChildren(iacc, 0, n, arr, ctypes.byref(obtained))
            if hr_ch != 0:
                return [], ""
            for i in range(min(obtained.value, _MAX_NODES)):
                child_var = _VARIANT()
                child_var.vt = 3  # VT_I4
                child_var.val = i + 1
                name_ptr = ctypes.c_void_p()
                state_var = _VARIANT()
                try:
                    self._vtbl_fn(iacc, 10, ctypes.c_long, _VARIANT, ctypes.POINTER(ctypes.c_void_p))(
                        iacc, child_var, ctypes.byref(name_ptr)
                    )
                    self._vtbl_fn(iacc, 14, ctypes.c_long, _VARIANT, ctypes.POINTER(_VARIANT))(
                        iacc, child_var, ctypes.byref(state_var)
                    )
                except Exception:  # noqa: BLE001
                    continue
                label = self._read_bstr(name_ptr).strip()[:120]
                state_flags = int(state_var.val)
                is_pw = bool(state_flags & STATE_SYSTEM_PROTECTED)
                is_en = not bool(state_flags & STATE_SYSTEM_UNAVAILABLE)
                if label or is_pw:
                    nodes.append(RawDesktopNode(
                        control_type="edit" if is_pw else "listitem",
                        label=label,
                        is_password=is_pw,
                        is_enabled=is_en,
                        supports_background=True,
                        source="msaa",
                    ))
                    if label:
                        texts.append(label)
        finally:
            self._release(iacc)
        return nodes, "\n".join(texts[:80])

    def observe_window(self, window_id: str) -> RawDesktopTree:
        self._on_this_thread()
        hwnd = self._hwnd_from_id(window_id)
        web = self._shows_a_page(hwnd)
        if web and not self.uses_the_mouse:
            self._awake.keep(hwnd)
        elif self._user32.IsIconic(hwnd):
            self._user32.ShowWindow(hwnd, 4)  # shown again without taking the keyboard
            time.sleep(0.4)
        info = self._window_info(hwnd)
        nodes, text = self._walk_with_menus(hwnd)
        if web and hwnd not in self._woken:
            self._woken.add(hwnd)  # a web app lists its buttons only after the first question, a moment later
            for _ in range(8):
                inside = sum(n.control_type == "document" for n in nodes)
                if inside and len(nodes) > 25:
                    break
                time.sleep(0.15)
                again, text = self._walk_with_menus(hwnd)
                done, nodes = inside and len(again) == len(nodes), again
                if done:
                    break
        backend = "uia"
        if not nodes:
            msaa_nodes, msaa_text = self._walk_msaa_nodes(hwnd)
            if msaa_nodes:
                nodes, text, backend = msaa_nodes, msaa_text, "msaa"
        named = [n for n in nodes if n.label and n.control_type != "pane" and n.label.casefold() not in CAPTION_BUTTONS]
        if len(named) < 3:  # the app draws its window itself and tells Windows nothing about it
            seen, long_text = self._read_picture(hwnd)
            if seen or long_text:
                nodes, text, backend = named + seen, "\n".join([text, long_text]).strip(), PICTURE
        return RawDesktopTree(window=info, text=text, nodes=tuple(nodes), backend=backend)

    def _menus_of(self, hwnd: int) -> list[int]:
        """Open menus and drop-down lists of this window. Windows makes each one a window of its own, without a title."""
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        pid, found = wintypes.DWORD(0), []
        thread = self._user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        owner = self._user32.GetAncestor
        owner.restype, owner.argtypes = ctypes.c_void_p, [ctypes.c_void_p, wintypes.UINT]

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(h, _lparam):
            h = int(h)
            if h == hwnd or not self._user32.IsWindowVisible(ctypes.c_void_p(h)):
                return True
            if self._user32.GetWindowThreadProcessId(ctypes.c_void_p(h), None) != thread or self._is_cloaked(h):
                return True
            rect, style = self._window_rect(h), self._user32.GetWindowLongW(ctypes.c_void_p(h), -16) & 0xFFFFFFFF
            is_popup = style & 0x80000000 or self._class_of(h) == "ComboLBox"
            if is_popup and rect and rect.width > 20 and rect.height > 15 and self._class_of(h) != "SysShadow" and (
                    not self._window_title(h) and owner(h, 3) in (h, hwnd)):
                found.append(h)
            return len(found) < 4

        self._user32.EnumWindows(_cb, 0)
        return found

    def _walk_with_menus(self, hwnd: int) -> tuple[list[RawDesktopNode], str]:
        nodes, text = self._walk_uia_nodes(hwnd)
        self._roots = [(hwnd, 0, len(nodes))]
        # An app that put its page aside (the screen is off, nobody looked for a while) leaves the page out of its own list.
        # The page still answers when it is asked itself.
        aside = [] if any(n.control_type == "document" for n in nodes) else self._pages_in(hwnd)
        for menu in [*aside, *self._menus_of(hwnd)]:
            more, words = self._walk_uia_nodes(menu)
            if more:
                self._roots.append((menu, len(nodes), len(nodes) + len(more)))
                nodes, text = [*nodes, *more], "\n".join(t for t in (text, words) if t)
        return nodes, text

    def _read_picture(self, hwnd: int) -> tuple[list[RawDesktopNode], str]:
        rect = self._window_rect(hwnd)
        if rect is None:
            return [], ""
        if self._reader is None:
            from secretary.collectors.desktop.screen_read import ScreenReader  # noqa: PLC0415

            self._reader = ScreenReader()
        if not self._reader.available:
            return [], ""
        # An open menu is a window of its own, so an app in front is read from the screen, where its menu shows too.
        front = self._input().in_front(hwnd)
        picture = self._capture(hwnd, from_screen=front)
        if self._last_read is None or self._last_read[0] != picture:  # the same picture says the same: half a second saved
            self._last_read = (picture, self._reader.read(*picture))
        pieces = self._last_read[1]
        by_x, by_y = rect.width / picture[0], rect.height / picture[1]
        nodes, long_text = [], []
        for p in pieces:
            if len(p.text) > _LONG_TEXT:
                long_text.append(p.text)
                continue
            box = Rect(rect.left + int(p.left * by_x), rect.top + int(p.top * by_y),
                       rect.left + int(p.right * by_x), rect.top + int(p.bottom * by_y))
            if front and not self._input().shows_at(hwnd, *box.center):
                continue  # drawn by another app that lies on top
            nodes.append(RawDesktopNode("text", p.text[:120], rect=box, supports_background=False, source=PICTURE))
        return nodes, "\n".join(long_text)

    def capture_window_png(self, window_id: str) -> bytes:
        self._on_this_thread()
        return _rgba_to_png(*self._capture(self._hwnd_from_id(window_id)))

    def _capture(self, hwnd: int, *, from_screen: bool = False, small: tuple[int, int] | None = None) -> tuple[int, int, bytes]:
        """The window's picture as width, height and top-down BGRA; `small` shrinks it (from the screen only)."""
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        rect = self._window_rect(hwnd)
        if rect is None or rect.width <= 0 or rect.height <= 0:
            raise DesktopUnavailableError("Cannot capture a window with empty dimensions.")
        w, h = small or (rect.width, rect.height)
        if not from_screen:  # an older app on a scaled screen draws itself smaller than it is shown
            w, h = self._drawn_size(hwnd) or (w, h)
        source = None if from_screen else hwnd
        hwnd_dc = self._user32.GetDC(None) if from_screen else self._user32.GetWindowDC(hwnd)
        mem_dc = self._gdi32.CreateCompatibleDC(hwnd_dc)
        bmp = self._gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
        old = self._gdi32.SelectObject(mem_dc, bmp)
        try:
            if from_screen:
                self._gdi32.StretchBlt(mem_dc, 0, 0, w, h, hwnd_dc, rect.left, rect.top, rect.width, rect.height, 0x00CC0020)
            else:
                self._user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)

            class _BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [
                    ("biSize", wintypes.DWORD),
                    ("biWidth", ctypes.c_long),
                    ("biHeight", ctypes.c_long),
                    ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD),
                    ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD),
                    ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long),
                    ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD),
                ]

            bih = _BITMAPINFOHEADER()
            bih.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bih.biWidth = w
            bih.biHeight = -h  # top-down
            bih.biPlanes = 1
            bih.biBitCount = 32
            bih.biCompression = 0  # BI_RGB
            buf = ctypes.create_string_buffer(w * h * 4)
            self._gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bih), 0)
            return w, h, buf.raw
        finally:
            self._gdi32.SelectObject(mem_dc, old)
            self._gdi32.DeleteObject(bmp)
            self._gdi32.DeleteDC(mem_dc)
            self._user32.ReleaseDC(source, hwnd_dc)

    def _drawn_size(self, hwnd: int) -> tuple[int, int] | None:
        from ctypes import wintypes  # noqa: PLC0415

        with self._measured_as(hwnd, wintypes.POINT(0, 0)):
            own = self._window_rect(hwnd)
        return (own.width, own.height) if own and own.width > 0 and own.height > 0 else None

    def settle(self, window_id: str) -> None:
        """Wait until the window stops changing (a menu opening), 1.5 s at most. A blinking caret does not count."""
        self._on_this_thread()
        hwnd = self._hwnd_from_id(window_id)
        last: bytes | None = None
        for _ in range(17):
            time.sleep(0.09)
            now = self._capture(hwnd, from_screen=True, small=(160, 90))[2]
            if last is not None and sum(abs(a - b) > 24 for a, b in zip(now, last, strict=True)) < 150:
                return
            last = now

    def element_at_point(self, window_id: str, x: int, y: int) -> RawDesktopNode | None:
        self._on_this_thread()
        if self._uia_obj is None:
            return None
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        pt = wintypes.POINT(int(x), int(y))
        el = ctypes.c_void_p()
        hr = self._vtbl_fn(
            self._uia_obj, _VTBL_UIA_ELEM_FROM_POINT, ctypes.c_long, wintypes.POINT, ctypes.POINTER(ctypes.c_void_p)
        )(self._uia_obj, pt, ctypes.byref(el))
        if hr != 0 or not el.value:
            return None
        try:
            name_bstr = ctypes.c_void_p()
            aid_bstr = ctypes.c_void_p()
            ctype_id = ctypes.c_int(0)
            is_pw = ctypes.c_int(0)
            self._vtbl_fn(el, _VTBL_ELEM_NAME, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(name_bstr))
            self._vtbl_fn(el, _VTBL_ELEM_AUTOMATION_ID, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(aid_bstr))
            self._vtbl_fn(el, _VTBL_ELEM_CONTROL_TYPE, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(ctype_id))
            self._vtbl_fn(el, _VTBL_ELEM_IS_PASSWORD, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(is_pw))
            return RawDesktopNode(
                control_type=_UIA_TYPES.get(ctype_id.value, "pane"),
                label=self._read_bstr(name_bstr).strip()[:120],
                automation_id=self._read_bstr(aid_bstr).strip()[:80],
                is_password=bool(is_pw.value),
                source="uia",
            )
        finally:
            self._release(el)

    def _add_ref(self, com_ptr: Any) -> None:
        if com_ptr and getattr(com_ptr, "value", None):
            try:
                self._vtbl_fn(com_ptr, 1, self._ctypes.c_ulong)(com_ptr)
            except Exception:  # noqa: BLE001
                pass

    def _find_uia_element(
        self, hwnd: int, node_index: int, automation_id: str, label: str, *, match_label_only: bool = False
    ) -> Any:
        if self._roots and self._roots[0][0] == hwnd:
            for menu, first, end in self._roots[1:]:
                if first <= node_index < end:
                    return self._find_in(menu, node_index - first, automation_id, label, match_label_only=match_label_only)
        return self._find_in(hwnd, node_index, automation_id, label, match_label_only=match_label_only)

    def _find_in(
        self, hwnd: int, node_index: int, automation_id: str, label: str, *, match_label_only: bool = False
    ) -> Any:
        """The element of a control, for the caller to release: the one kept from the last look if it still has the same name."""
        ctypes = self._ctypes
        want_aid, want = (automation_id or "").strip()[:80], (label or "").strip()[:120]

        def same(name: str, aid: str) -> bool:
            return (not want_aid or aid == want_aid) and (not want or name == want)

        kept = self._held.get(hwnd, [])
        if not match_label_only and 0 <= node_index < len(kept):
            el, now = kept[node_index][0], []
            for index in (_VTBL_ELEM_NAME, _VTBL_ELEM_AUTOMATION_ID):
                out = ctypes.c_void_p()
                if self._vtbl_fn(el, index, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(out)) != 0:
                    break  # it is gone from the window
                now.append(self._read_bstr(out).strip())
            if len(now) == 2 and same(now[0][:120], now[1][:80]):
                self._add_ref(el)
                return ctypes.c_void_p(el.value)
        entries, match = self._entries(hwnd), None
        for i, (el, node) in enumerate(entries):
            hit = bool(want) and node.label == want if match_label_only else i == node_index and same(node.label, node.automation_id)
            if hit and match is None:
                match = el
            else:
                self._release(el)
        return match

    def _get_pattern(self, el: Any, pattern_id: int, iid_str: str) -> Any:
        ctypes = self._ctypes
        iid = self._guid(iid_str)
        pat = ctypes.c_void_p()
        hr = self._vtbl_fn(
            el, _VTBL_ELEM_GET_PATTERN_AS, ctypes.c_long, ctypes.c_int, ctypes.POINTER(type(iid)), ctypes.POINTER(ctypes.c_void_p)
        )(el, pattern_id, ctypes.byref(iid), ctypes.byref(pat))
        if hr != 0 or not pat.value:
            return None
        return pat

    def _read_value(self, el: Any, room: int = 300, *, exact: bool = False) -> str:
        """What stands in a text box (IUIAutomationValuePattern::get_CurrentValue). Never called for a password box."""
        ctypes = self._ctypes
        pat = None
        try:
            pat = self._get_pattern(el, _UIA_VALUE_PATTERN, _IID_VALUE_PATTERN)
            if pat is None:
                return ""
            text = ctypes.c_void_p()
            hr = self._vtbl_fn(pat, 4, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(pat, ctypes.byref(text))
            value = self._read_bstr(text) if hr == 0 else ""
            return value if exact else value.strip()[:room]
        except Exception:  # noqa: BLE001
            return ""
        finally:
            self._release(pat)

    def invoke_background(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        """Press a UIA control in the background: Invoke, else toggle, select, open, or do what a click on it does."""
        hwnd = self._hwnd_from_id(window_id)
        el = self._find_uia_element(hwnd, node_index, automation_id, label)
        if el is None:
            return False
        ctypes, pat = self._ctypes, None
        try:
            hwnd = self._hwnd_from_id(window_id)
            # The first one does the same press as the others, but they bring the window to the front.
            ways = [(_UIA_LEGACY_PATTERN, _IID_LEGACY_PATTERN, 4), (_UIA_INVOKE_PATTERN, _IID_INVOKE_PATTERN, 3),
                    (_UIA_TOGGLE_PATTERN, _IID_TOGGLE_PATTERN, 3), (_UIA_SELECTION_ITEM_PATTERN, _IID_SELECTION_ITEM_PATTERN, 3),
                    (_UIA_EXPAND_PATTERN, _IID_EXPAND_PATTERN, 3)]
            for pattern, iid, method in ways:
                pat = self._get_pattern(el, pattern, iid)
                if pat is None:
                    continue
                if pattern == _UIA_LEGACY_PATTERN:
                    does = ctypes.c_void_p()
                    self._vtbl_fn(pat, 15, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(pat, ctypes.byref(does))
                    if not self._read_bstr(does).strip():
                        self._release(pat)
                        pat = None
                        continue
                    if self._vtbl_fn(pat, method, ctypes.c_long)(pat) == 0:
                        return True
                else:
                    with self._quietly(hwnd):
                        if self._vtbl_fn(pat, method, ctypes.c_long)(pat) == 0:
                            return True
                self._release(pat)
                pat = None
            return False
        except Exception:  # noqa: BLE001
            return False
        finally:
            self._release(pat)
            self._release(el)

    def set_value_background(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        """Set text in a UIA control in the background via IUIAutomationValuePattern::SetValue."""
        hwnd = self._hwnd_from_id(window_id)
        el = self._find_uia_element(hwnd, node_index, automation_id, label)
        if el is None:
            return False
        ctypes = self._ctypes
        pat = None
        bstr = None
        try:
            web = self._class_of(hwnd).startswith("Chrome_")
            sys_alloc = self._oleaut32.SysAllocString
            sys_alloc.restype = ctypes.c_void_p
            sys_alloc.argtypes = [ctypes.c_wchar_p]
            bstr = sys_alloc(str(text or ""))
            if not bstr:
                return False
            stands = False
            # The first one does not bring the window to the front. Some apps say yes and do nothing: what stands in the box decides.
            for pattern, iid, method in ((_UIA_LEGACY_PATTERN, _IID_LEGACY_PATTERN, 5), (_UIA_VALUE_PATTERN, _IID_VALUE_PATTERN, 3)):
                pat = self._get_pattern(el, pattern, iid)
                if pat is None:
                    continue
                with self._quietly(hwnd):
                    stands = self._vtbl_fn(pat, method, ctypes.c_long, ctypes.c_void_p)(pat, bstr) == 0 and self._shows(el, text)
                if stands:
                    break
                self._release(pat)
                pat = None
            if not stands:
                return False
            if web:
                with self._front_kept(hwnd):
                    if not self._tell_the_page(hwnd, el, text):
                        return False
                self._typed_into[hwnd] = (hwnd, node_index, automation_id, label)
            return True
        except Exception:  # noqa: BLE001
            return False
        finally:
            if bstr:
                self._oleaut32.SysFreeString(ctypes.c_void_p(bstr))
            self._release(pat)
            self._release(el)

    @contextmanager
    def _quietly(self, hwnd: int) -> Iterator[None]:
        """While this lasts the window cannot make itself the active one: what the owner has in front stays there."""
        ctypes = self._ctypes
        get, put = self._user32.GetWindowLongPtrW, self._user32.SetWindowLongPtrW
        get.restype, get.argtypes = ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_int]
        put.restype, put.argtypes = ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        style = get(hwnd, -20)
        if style & 0x08000000 or self._user32.GetForegroundWindow() == hwnd:
            yield
            return
        put(hwnd, -20, style | 0x08000000)
        try:
            yield
            time.sleep(0.12)
        finally:
            put(hwnd, -20, get(hwnd, -20) & ~0x08000000)

    def _written_on(self, el: Any) -> bool:
        """A document one can write in: its value may be set."""
        pat = self._get_pattern(el, _UIA_VALUE_PATTERN, _IID_VALUE_PATTERN)
        if pat is None:
            return False
        fixed = self._ctypes.c_int(1)
        self._vtbl_fn(pat, 5, self._ctypes.c_long, self._ctypes.POINTER(self._ctypes.c_int))(pat, self._ctypes.byref(fixed))
        self._release(pat)
        return not fixed.value

    def add_text_background(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        """Put a text below what stands in the box, which stays word for word. An ordinary Windows box gets it with undo."""
        ctypes = self._ctypes
        hwnd = self._hwnd_from_id(window_id)
        el = self._find_uia_element(hwnd, node_index, automation_id, label)
        if el is None:
            return False
        try:
            if not self._written_on(el):
                return False
            before = self._read_value(el, exact=True)
            new = text.replace("\r\n", "\n").replace("\n", "\r\n")
            own = ctypes.c_void_p()
            self._vtbl_fn(el, 36, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(own))
            cls = self._class_of(own.value).casefold() if own.value else ""
            above = before[:-1] if "rich" in cls and before.endswith("\r") else before  # such a box always reports one more line end
            joined = ("" if not above.strip() or above.endswith(("\n", "\r")) else "\r\n\r\n") + new
            if cls == "edit" or "richedit" in cls or ".edit." in cls:
                send, got, words = self._user32.SendMessageTimeoutW, ctypes.c_size_t(0), ctypes.create_unicode_buffer(joined)
                args = (ctypes.c_uint(2), ctypes.c_uint(5000), ctypes.byref(got))
                box = ctypes.c_void_p(own.value)
                if (send(box, 0x00B1, ctypes.c_size_t(0x7FFFFFF0), ctypes.c_ssize_t(0x7FFFFFF0), *args)
                        and send(box, 0x00C2, ctypes.c_size_t(1), words, *args)):
                    now = self._read_value(el, exact=True)
                    if "".join(text.split())[:200] in "".join(now.split()):
                        return True
                    if now != before:
                        return False
        finally:
            self._release(el)
        return bool(self.set_value_background(window_id, node_index, automation_id, label, before + joined))

    def _shows(self, el: Any, text: str) -> bool:
        wanted = "".join(str(text or "").split())[:200]
        for _ in range(8):
            now = "".join(self._read_value(el, 2000).split())
            if now.startswith(wanted) if wanted else not now:
                return True
            time.sleep(0.06)
        return False

    def _focus_inside(self, el: Any) -> bool:
        """Put the caret in this box inside its own window; the window in front stays in front. True when it is there."""
        ctypes = self._ctypes
        pat = self._get_pattern(el, _UIA_LEGACY_PATTERN, _IID_LEGACY_PATTERN)
        if pat is None:
            return False
        try:
            self._vtbl_fn(pat, 3, ctypes.c_long, ctypes.c_long)(pat, 1)
            for _ in range(8):
                state = ctypes.c_ulong(0)
                self._vtbl_fn(pat, 11, ctypes.c_long, ctypes.POINTER(ctypes.c_ulong))(pat, ctypes.byref(state))
                if state.value & 0x4:
                    return True
                time.sleep(0.04)
            return False
        finally:
            self._release(pat)

    def _tell_the_page(self, hwnd: int, el: Any, text: str) -> bool:
        """A web app does not notice a text that Windows put in its box, so its Send button stays grey. One space typed and
        taken away again, as messages to that window, makes it look."""
        if not text:
            return True
        post = self._user32.PostMessageW
        for _ in range(3):
            if not self._focus_inside(el):
                continue
            before = self._read_value(el, exact=True)
            post(hwnd, 0x0102, 0x20, 1)
            for _ in range(8):
                time.sleep(0.05)
                if self._read_value(el, exact=True) != before:  # the space came in, so only that is taken away again
                    post(hwnd, 0x0100, 0x08, 0x000E0001)
                    post(hwnd, 0x0101, 0x08, 0xC00E0001)
                    time.sleep(0.12)
                    return self._shows(el, text)
        return False

    def select_background(self, window_id: str, node_index: int, automation_id: str, label: str, option: str) -> bool:
        """Select a UIA item in the background via IUIAutomationSelectionItemPattern::Select."""
        hwnd = self._hwnd_from_id(window_id)
        el = None
        if (option or "").strip():
            el = self._find_uia_element(hwnd, node_index, "", option, match_label_only=True)
        if el is None:
            el = self._find_uia_element(hwnd, node_index, automation_id, label)
        if el is None:
            return False
        pat = None
        try:
            pat = self._get_pattern(el, _UIA_SELECTION_ITEM_PATTERN, _IID_SELECTION_ITEM_PATTERN)
            if pat is None:
                return False
            hr = self._vtbl_fn(pat, 3, self._ctypes.c_long)(pat)
            return hr == 0
        except Exception:  # noqa: BLE001
            return False
        finally:
            self._release(pat)
            self._release(el)

    def scroll_background(self, window_id: str, direction: str) -> bool:
        hwnd = self._hwnd_from_id(window_id)
        delta = WHEEL_DELTA if direction == "up" else -WHEEL_DELTA
        wparam = (delta & 0xFFFF) << 16
        return bool(self._user32.PostMessageW(hwnd, WM_MOUSEWHEEL, wparam, 0))

    def let_go(self) -> None:
        """The task stops or waits: windows that were moved out of the way go back to their place."""
        for hwnd in list(self._told_active):  # else a chat app goes on thinking that the owner is reading it
            self._told_active.discard(hwnd)
            if self._user32.IsWindow(hwnd) and self._user32.GetForegroundWindow() != hwnd:
                for message in (0x0006, 0x0008):  # not active, no keyboard
                    self._user32.PostMessageW(hwnd, message, 0, 0)
        self._awake.let_go()
        if self._real is not None:
            self._real.give_back()

    # Windows messages to one window: the owner's mouse and keyboard are not touched. Tried on our own windows (27 Dec): web apps
    # (Chromium) take them for every kind of button, also where the accessibility press says "done" and nothing opens.
    # WinForms and older windows mostly take them; WPF does not; Tk only partly.

    def _class_of(self, hwnd: int) -> str:
        name = self._ctypes.create_unicode_buffer(200)
        self._user32.GetClassNameW(hwnd, name, 200)
        return name.value

    def _takes_messages(self, hwnd: int) -> bool:
        return not self._class_of(hwnd).startswith(("HwndWrapper", "gdk", "SAL", "Windows.UI", "WinUI", "Mozilla", "Flutter"))

    def _child_at(self, hwnd: int, x: int, y: int) -> tuple[int, int]:
        """The innermost window at this place of the screen, and the place inside it as a message wants it."""
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        find = self._user32.ChildWindowFromPointEx
        find.restype, find.argtypes = ctypes.c_void_p, [ctypes.c_void_p, wintypes.POINT, wintypes.UINT]
        here, spot = int(hwnd), wintypes.POINT(int(x), int(y))
        with self._measured_as(hwnd, spot):
            for _ in range(12):
                pt = wintypes.POINT(spot.x, spot.y)
                self._user32.ScreenToClient(ctypes.c_void_p(here), ctypes.byref(pt))
                inner = None if self._class_of(here).startswith("Chrome_") else find(here, pt, 1 | 2)  # not hidden or disabled ones
                if not inner or int(inner) == here:
                    break
                here = int(inner)
        return here, ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)

    @contextmanager
    def _measured_as(self, hwnd: int, spot: Any) -> Iterator[None]:
        """An older app on a scaled screen counts in its own, larger pixels: a place sent to it must be in those."""
        ctypes, u = self._ctypes, self._user32
        try:
            of, use = u.GetWindowDpiAwarenessContext, u.SetThreadDpiAwarenessContext
            convert = u.PhysicalToLogicalPointForPerMonitorDPI
        except AttributeError:  # before Windows 10 1607
            yield
            return
        of.restype, of.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        use.restype, use.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        convert(ctypes.c_void_p(hwnd), ctypes.byref(spot))
        before = use(of(hwnd))
        try:
            yield
        finally:
            use(before)

    def _changed_by(self, hwnd: int, act: Any) -> bool:
        """Do it and see whether the window looks different: an app that ignores messages says nothing."""
        before = self._capture(hwnd)[2]
        with self._quietly(hwnd):
            act()
            for _ in range(6):
                time.sleep(0.08)
                if self._capture(hwnd)[2] != before:
                    return True
        return False

    @contextmanager
    def _front_kept(self, hwnd: int) -> Iterator[None]:
        """A web app asks for the front when it is clicked. For this moment Windows says no, and its taskbar button stays calm."""
        front = int(self._user32.GetForegroundWindow() or 0)
        if front == hwnd:
            yield
            return
        with self.front_stays():
            yield
        self._told_active.add(hwnd)
        self._user32.FlashWindow(hwnd, 0)

    @contextmanager
    def _shown_quietly(self, hwnd: int) -> Iterator[None]:
        """A minimised window is shown again. A web app that was never shown before takes the front all the same, once: then
        the window the owner was in gets it back within some hundredths of a second."""
        before = self._user32.GetForegroundWindow()
        with self.front_stays(), self._quietly(hwnd):
            yield
            for _ in range(15):
                time.sleep(0.02)
                if before and before != hwnd and self._user32.GetForegroundWindow() == hwnd:
                    self._user32.SwitchToThisWindow(self._ctypes.c_void_p(before), 1)

    def _spot_to_press(self, hwnd: int, node_index: int, automation_id: str, label: str) -> tuple[int, int, int]:
        """The window (the app's own or its open menu) and the place where a click is meant. Refused where something else of the
        app lies over the control, or where the control is not in view."""
        x, y = self._place_of(hwnd, node_index, automation_id, label)
        root = next((menu for menu, first, end in self._roots[1:] if first <= node_index < end), hwnd)
        rect = self._window_rect(root)
        if rect is None or not (rect.left < x < rect.right and rect.top < y < rect.bottom):
            raise BackgroundInputRefusedError(f"'{label}' is not in view.")
        nodes = self._seen_nodes
        me = next((i for i, n in enumerate(nodes) if n.label == label and n.rect and n.rect.center == (x, y)), None)
        if me is not None and root == hwnd:
            mine = nodes[me].rect
            for n in nodes[me + 1:]:
                r = n.rect
                if n.control_type in ("button", "menuitem", "listitem", "hyperlink", "edit") and n.label != label and r and (
                        r.left <= x < r.right and r.top <= y < r.bottom) and (r.width >= mine.width or r.height >= mine.height):
                    raise BackgroundInputRefusedError(f"'{n.label or n.control_type}' lies over '{label}'.")
        return root, x, y

    def post_click(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        self._on_this_thread()
        hwnd = self._hwnd_from_id(window_id)
        if not self._takes_messages(hwnd):
            return False
        root, x, y = self._spot_to_press(hwnd, node_index, automation_id, label)
        target, at = self._child_at(root, x, y)
        if not self._takes_messages(target):
            return False
        with self._front_kept(hwnd):
            seen = self._changed_by(hwnd, lambda: self._press_at(target, at))
        return seen or self._class_of(target).startswith("Chrome_")  # a page takes it even when nothing looks different

    def _level(self, process: int) -> int:
        """How much Windows trusts a program: 0x2000 is an ordinary one, 0x3000 one started as administrator, 0 not known."""
        ctypes, adv = self._ctypes, self._ctypes.windll.advapi32
        from ctypes import wintypes  # noqa: PLC0415

        ptr = ctypes.c_void_p
        adv.GetSidSubAuthority.restype, adv.GetSidSubAuthority.argtypes = ctypes.POINTER(wintypes.DWORD), [ptr, wintypes.DWORD]
        adv.GetSidSubAuthorityCount.restype, adv.GetSidSubAuthorityCount.argtypes = ctypes.POINTER(ctypes.c_ubyte), [ptr]
        adv.OpenProcessToken.argtypes = [ptr, wintypes.DWORD, ctypes.POINTER(ptr)]
        self._kernel32.OpenProcess.restype = ptr
        handle, token = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, process), ptr()
        try:
            if not handle or not adv.OpenProcessToken(handle, 8, ctypes.byref(token)):
                return 0
            size, room = wintypes.DWORD(), ctypes.create_string_buffer(256)
            if not adv.GetTokenInformation(token, 25, room, 256, ctypes.byref(size)):
                return 0
            sid = ctypes.cast(room, ctypes.POINTER(ptr))[0]
            return int(adv.GetSidSubAuthority(sid, adv.GetSidSubAuthorityCount(sid)[0] - 1)[0])
        finally:
            for h in (token, ptr(handle)):
                if h.value:
                    self._kernel32.CloseHandle(h)

    def why_not(self, window_id: str) -> str:
        """A block that is there on purpose, which no way of clicking gets past and none should."""
        self._on_this_thread()
        ctypes = self._ctypes
        pid = ctypes.c_ulong(0)
        self._user32.GetWindowThreadProcessId(self._hwnd_from_id(window_id), ctypes.byref(pid))
        if self._level(pid.value) > max(0x2000, self._level(self._kernel32.GetCurrentProcessId())):
            return "This app was started as administrator, and Windows lets no ordinary program click in it. Open it the normal way first."
        opened = self._user32.OpenInputDesktop
        opened.restype = ctypes.c_void_p
        desk = opened(0, False, 0x0001)
        if desk:
            self._user32.CloseDesktop(ctypes.c_void_p(desk))
            return ""
        return "The PC is locked, and this app takes no clicks while it is. Unlock the PC and ask again."

    def look_of(self, window_id: str) -> Any:
        """The window's picture, to see later whether a press did anything."""
        self._on_this_thread()
        try:
            return self._capture(self._hwnd_from_id(window_id))
        except DesktopError:
            return None

    def _shows_a_page(self, hwnd: int) -> bool:
        """A web app, or a Windows app with a web page inside (Muse, new Outlook, Teams): both stop when nobody can see them."""
        return self._class_of(hwnd).startswith("Chrome_") or bool(self._pages_in(hwnd))

    def _pages_in(self, hwnd: int) -> list[int]:
        """The first window of a web page inside this window."""
        if self._class_of(hwnd).startswith("Chrome_"):
            return []
        found: list[int] = []

        @self._ctypes.WINFUNCTYPE(self._ctypes.c_int, self._ctypes.c_void_p, self._ctypes.c_void_p)
        def look(child: int, _more: int) -> int:
            if self._class_of(child).startswith("Chrome_"):
                found.append(int(child))
            return 0 if found else 1

        self._user32.EnumChildWindows(self._ctypes.c_void_p(hwnd), look, None)
        return found

    def is_web(self, window_id: str) -> bool:
        """Built with Chromium or hosting a web page (Gemini, Muse, Slack, Teams, new Outlook): there a sent click does what a hand does, and it is one click."""
        return self._shows_a_page(self._hwnd_from_id(window_id))

    def _press_at(self, target: int, at: int) -> None:
        ctypes, u = self._ctypes, self._user32
        if self._class_of(target).startswith("Chrome_"):
            u.PostMessageW(target, 0x0200, 0, at)
            time.sleep(0.03)  # a page shows what is under the pointer first
            u.PostMessageW(target, 0x0201, 1, at)
            time.sleep(0.03)
            u.PostMessageW(target, 0x0202, 0, at)
            return
        # Others ask Windows whether the button is really down. The answer is kept for each app, so only this app hears yes.
        # Sent as one, because Windows tells the app a moment later that the pointer is not there.
        me, other = self._kernel32.GetCurrentThreadId(), u.GetWindowThreadProcessId(target, None)
        keys, joined = (ctypes.c_ubyte * 256)(), bool(u.AttachThreadInput(me, other, 1))

        def tell(message: int, down: int) -> None:
            if joined:
                u.GetKeyboardState(keys)
                keys[1] = 0x80 if down else 0
                u.SetKeyboardState(keys)
            u.SendMessageTimeoutW(target, message, down, at, 2, 500, None)

        try:
            tell(0x0200, 0)
            tell(0x0201, 1)
        finally:
            tell(0x0202, 0)
            if joined:
                u.AttachThreadInput(me, other, 0)

    def post_text(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        """One line only: a new line typed into a chat app would send it."""
        self._on_this_thread()
        hwnd = self._hwnd_from_id(window_id)
        if "\n" in text or len(text) > 500 or not self._takes_messages(hwnd):
            return False
        root, x, y = self._spot_to_press(hwnd, node_index, automation_id, label)
        target, at = self._child_at(root, x, y)
        if not self._takes_messages(target):
            return False
        units = text.encode("utf-16-le")
        codes = [int.from_bytes(units[i:i + 2], "little") for i in range(0, len(units), 2)]
        post = self._user32.PostMessageW

        def act() -> None:
            self._press_at(target, at)
            time.sleep(0.08)
            for code in codes:
                post(target, 0x0102, code, 1)

        self._typed_into[hwnd] = target
        with self._front_kept(hwnd):
            return self._changed_by(hwnd, act)

    def send_key_background(self, window_id: str, key: str) -> bool:
        hwnd = self._hwnd_from_id(window_id)
        target = self._typed_into.get(hwnd)  # only the box this task typed into: no other place is known to be meant
        code = {"enter": 0x0D, "escape": 0x1B, "tab": 0x09}.get(normalize_shortcut(key))
        if code == 0x1B and self.is_web(window_id):
            target = hwnd  # closes the open menu, wherever the caret is
        if target is None or code is None:
            return False
        if isinstance(target, tuple):  # a web app: only while the caret is in the box that was typed into
            target, *box = target
            el = self._find_uia_element(hwnd, *box)
            try:
                if el is None or not self._focus_inside(el):
                    return False
            finally:
                self._release(el)
        elif not self._takes_messages(target):
            return False
        with self._front_kept(hwnd):
            if target == hwnd:  # a page that thinks nobody uses its window drops the key
                for message in (0x0006, 0x0007):
                    self._user32.SendMessageTimeoutW(hwnd, message, message == 0x0006, 0, 2, 300, None)
                time.sleep(0.05)
            return self._changed_by(hwnd, lambda: [self._user32.PostMessageW(target, 0x0100, code, 1),
                                                   self._user32.PostMessageW(target, 0x0101, code, 0xC0000001)])

    # ---- the real mouse and keyboard (the surface decides when they may be used)

    def _input(self) -> Any:
        if self._real is None:
            from secretary.collectors.desktop.real_input import RealInput  # noqa: PLC0415

            self._real = RealInput()
        return self._real

    def _place_of(self, hwnd: int, node_index: int, automation_id: str, label: str) -> tuple[int, int]:
        """Where the control is now. It is looked up again, so a button that moved is never clicked at its old place."""
        nodes = self._seen_nodes = self.observe_window(f"hwnd:{hwnd}").nodes
        same = [n for n in nodes if n.label == label and n.automation_id == automation_id and n.rect is not None and n.rect.width]
        if not same:
            raise BackgroundInputRefusedError(f"'{label}' is no longer shown.")
        if len(same) > 1 and 0 <= node_index < len(nodes) and nodes[node_index] in same:
            return nodes[node_index].rect.center  # type: ignore[union-attr]
        if len(same) > 1:
            raise BackgroundInputRefusedError(f"'{label}' is shown more than once and the window has changed.")
        return same[0].rect.center  # type: ignore[union-attr]

    def invoke_foreground(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        hwnd = self._hwnd_from_id(window_id)
        self._input().click(hwnd, lambda: self._place_of(hwnd, node_index, automation_id, label))
        return True

    def set_value_foreground(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        hwnd = self._hwnd_from_id(window_id)

        def place() -> tuple[int, int]:
            self._typed_at[hwnd] = at = self._place_of(hwnd, node_index, automation_id, label)
            return at

        self._input().paste(hwnd, place, text)
        return True

    def send_key_foreground(self, window_id: str, key: str) -> bool:
        self._on_this_thread()
        hwnd = self._hwnd_from_id(window_id)
        if normalize_shortcut(key) in ("enter", "ctrl+enter") and hwnd in self._typed_at:
            self._input().click(hwnd, lambda: self._typed_at[hwnd])  # after a card the keyboard is somewhere else
        self._input().press(hwnd, key)
        return True

    def scroll_foreground(self, window_id: str, direction: str) -> bool:
        self._on_this_thread()
        hwnd = self._hwnd_from_id(window_id)
        rect = self._window_rect(hwnd)
        if rect is None:
            return False
        self._input().scroll(hwnd, *rect.center, direction)
        return True

    def open_app(self, name: str) -> str:
        from secretary.collectors.desktop.start_apps import open_app  # noqa: PLC0415

        if self.quiet_start:
            return open_app(name, start=lambda what: os.startfile(what, "open", "", None, 4))  # type: ignore[attr-defined]
        return open_app(name)

    @contextmanager
    def front_stays(self) -> Iterator[None]:
        """While an app starts, no program can put itself in front. Windows lets only the program with the last input ask for
        this, so a key that means nothing (VK_NONAME) is pressed first. A click or Alt of the owner ends the lock at once."""
        u = self._user32
        u.keybd_event(0xFC, 0, 0, 0)
        u.keybd_event(0xFC, 0, 2, 0)
        locked = bool(u.LockSetForegroundWindow(1))
        try:
            yield
        finally:
            if locked:
                u.LockSetForegroundWindow(2)

    def owner_idle_s(self) -> float:
        """Seconds since the owner touched the mouse or keyboard. Which key it was is never known."""
        ctypes = self._ctypes

        class _Last(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint), ("tick", ctypes.c_uint)]

        info = _Last(ctypes.sizeof(_Last), 0)
        self._user32.GetLastInputInfo(ctypes.byref(info))
        return ((int(ctypes.windll.kernel32.GetTickCount()) - int(info.tick)) & 0xFFFFFFFF) / 1000.0

    def give_back_front(self, window_id: str, before: str, wait_s: float = 0.8) -> bool:
        """Many apps take the front when they start, however they are started. The window the owner was in gets it back at
        once and the new one goes behind the others. True when it had to be done."""
        ctypes, u = self._ctypes, self._user32
        new, old = self._hwnd_from_id(window_id), self._hwnd_from_id(before)
        done, end = False, time.monotonic() + wait_s
        while new != old and time.monotonic() < end:
            if u.GetForegroundWindow() == new:
                u.ShowWindow(ctypes.c_void_p(new), 6)  # Windows then goes back to the window used before
                time.sleep(0.05)
                if u.GetForegroundWindow() != old and u.IsWindow(ctypes.c_void_p(old)):
                    u.SwitchToThisWindow(ctypes.c_void_p(old), 1)
                u.ShowWindow(ctypes.c_void_p(new), 4)  # shown again, not active
                u.SetWindowPos(ctypes.c_void_p(new), ctypes.c_void_p(1), 0, 0, 0, 0, 0x13)
                done = True
            time.sleep(0.03)
        return done

    def owner_approved(self) -> None:
        if self._real is not None:
            self._real.watch.forget()

    def foreground_window_id(self) -> str | None:
        hwnd = self._user32.GetForegroundWindow()
        return f"hwnd:{int(hwnd)}" if hwnd else None

    def cursor_position(self) -> tuple[int, int]:
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        pt = wintypes.POINT()
        self._user32.GetCursorPos(ctypes.byref(pt))
        return (int(pt.x), int(pt.y))
