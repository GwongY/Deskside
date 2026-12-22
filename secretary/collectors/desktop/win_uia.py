"""Our own Windows UI Automation + MSAA backend (pure stdlib ctypes, zero external dependencies).

Design decision (Bosco, 22 Dec 2026): write our own UI Automation layer rather than adopting
Cua Driver as a library. Handles:
- Window enumeration via user32 `EnumWindows` + `QueryFullProcessImageNameW`.
- UI Automation COM (`UIAutomationCore.dll` `CUIAutomation`) tree walking & background patterns.
- Automatic MSAA fallback (`oleacc.dll` `AccessibleObjectFromWindow` / `IAccessible`) for legacy apps
  when UIA yields no controls or fails, including `STATE_SYSTEM_PROTECTED` password detection.
- Background window PNG capture via `PrintWindow(..., PW_RENDERFULLCONTENT=2)` + pure-Python PNG encoder.
- Never silently moves the real mouse or steals focus; raises `BackgroundInputRefusedError` if an app
  refuses background input.
- Safe to import on Linux/macOS (only raises `DesktopUnavailableError` on instantiation outside Windows).
"""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path
from typing import Any

from secretary.collectors.desktop.policy import (
    BackgroundInputRefusedError,
    DesktopUnavailableError,
    Rect,
)
from secretary.collectors.desktop.surface import RawDesktopNode, RawDesktopTree, WindowInfo

STATE_SYSTEM_PROTECTED = 0x20000000
STATE_SYSTEM_UNAVAILABLE = 0x00000001
OBJID_CLIENT = 0xFFFFFFFC
PW_RENDERFULLCONTENT = 0x00000002
WM_MOUSEWHEEL = 0x020A
WHEEL_DELTA = 120
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_MAX_NODES = 100
_MAX_DEPTH = 6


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
        self._ole32.CoInitialize(None)
        self._uia_obj = self._create_uia()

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
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        found: list[WindowInfo] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _lparam):
            if not self._user32.IsWindowVisible(hwnd):
                return True
            info = self._window_info(int(hwnd))
            if info.title:
                found.append(info)
            return True

        self._user32.EnumWindows(_cb, 0)
        return found

    def _read_bstr(self, ptr: Any) -> str:
        ctypes = self._ctypes
        if not ptr or not getattr(ptr, "value", None):
            return ""
        try:
            return ctypes.wstring_at(ptr.value) or ""
        finally:
            self._oleaut32.SysFreeString(ptr)

    def _walk_uia_nodes(self, hwnd: int) -> tuple[list[RawDesktopNode], str]:
        if self._uia_obj is None:
            return [], ""
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        elem_ptr = ctypes.c_void_p()
        hr = self._vtbl_fn(
            self._uia_obj, _VTBL_UIA_ELEM_FROM_HANDLE, ctypes.c_long, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)
        )(self._uia_obj, hwnd, ctypes.byref(elem_ptr))
        if hr != 0 or not elem_ptr.value:
            return [], ""

        walker = ctypes.c_void_p()
        hr_w = self._vtbl_fn(
            self._uia_obj, _VTBL_UIA_CONTROL_VIEW_WALKER, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p)
        )(self._uia_obj, ctypes.byref(walker))
        if hr_w != 0 or not walker.value:
            self._release(elem_ptr)
            return [], ""

        nodes: list[RawDesktopNode] = []
        texts: list[str] = []

        def _visit(el: Any, depth: int) -> None:
            if len(nodes) >= _MAX_NODES or depth > _MAX_DEPTH or not el.value:
                return
            name_bstr = ctypes.c_void_p()
            aid_bstr = ctypes.c_void_p()
            ctype_id = ctypes.c_int(0)
            is_pw = ctypes.c_int(0)
            is_en = ctypes.c_int(1)
            rc = wintypes.RECT()
            try:
                self._vtbl_fn(el, _VTBL_ELEM_NAME, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(name_bstr))
                self._vtbl_fn(el, _VTBL_ELEM_AUTOMATION_ID, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(aid_bstr))
                self._vtbl_fn(el, _VTBL_ELEM_CONTROL_TYPE, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(ctype_id))
                self._vtbl_fn(el, _VTBL_ELEM_IS_PASSWORD, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(is_pw))
                self._vtbl_fn(el, _VTBL_ELEM_IS_ENABLED, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(is_en))
                self._vtbl_fn(el, _VTBL_ELEM_BOUNDING_RECT, ctypes.c_long, ctypes.POINTER(wintypes.RECT))(el, ctypes.byref(rc))
            except Exception:  # noqa: BLE001
                return
            label = self._read_bstr(name_bstr).strip()[:120]
            aid = self._read_bstr(aid_bstr).strip()[:80]
            role = _UIA_TYPES.get(ctype_id.value, "pane")
            if depth > 0 and (label or role in ("edit", "button", "listitem")):
                nodes.append(RawDesktopNode(
                    control_type=role,
                    label=label,
                    automation_id=aid,
                    rect=Rect(int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)),
                    is_password=bool(is_pw.value),
                    is_enabled=bool(is_en.value),
                    supports_background=True,
                    source="uia",
                ))
                if role in ("text", "document", "listitem") and label:
                    texts.append(label)
            child = ctypes.c_void_p()
            hr_c = self._vtbl_fn(
                walker, _VTBL_WALKER_FIRST_CHILD, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(walker, el, ctypes.byref(child))
            while hr_c == 0 and child.value and len(nodes) < _MAX_NODES:
                _visit(child, depth + 1)
                nxt = ctypes.c_void_p()
                hr_c = self._vtbl_fn(
                    walker, _VTBL_WALKER_NEXT_SIBLING, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
                )(walker, child, ctypes.byref(nxt))
                self._release(child)
                child = nxt

        try:
            _visit(elem_ptr, 0)
        finally:
            self._release(walker)
            self._release(elem_ptr)
        return nodes, "\n".join(texts[:80])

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
        hwnd = self._hwnd_from_id(window_id)
        info = self._window_info(hwnd)
        nodes, text = self._walk_uia_nodes(hwnd)
        backend = "uia"
        if not nodes:
            msaa_nodes, msaa_text = self._walk_msaa_nodes(hwnd)
            if msaa_nodes:
                nodes, text, backend = msaa_nodes, msaa_text, "msaa"
        return RawDesktopTree(window=info, text=text, nodes=tuple(nodes), backend=backend)

    def capture_window_png(self, window_id: str) -> bytes:
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        hwnd = self._hwnd_from_id(window_id)
        rect = self._window_rect(hwnd)
        if rect is None or rect.width <= 0 or rect.height <= 0:
            raise DesktopUnavailableError("Cannot capture a window with empty dimensions.")
        w, h = rect.width, rect.height
        hwnd_dc = self._user32.GetWindowDC(hwnd)
        mem_dc = self._gdi32.CreateCompatibleDC(hwnd_dc)
        bmp = self._gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
        old = self._gdi32.SelectObject(mem_dc, bmp)
        try:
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
            return _rgba_to_png(w, h, buf.raw)
        finally:
            self._gdi32.SelectObject(mem_dc, old)
            self._gdi32.DeleteObject(bmp)
            self._gdi32.DeleteDC(mem_dc)
            self._user32.ReleaseDC(hwnd, hwnd_dc)

    def element_at_point(self, window_id: str, x: int, y: int) -> RawDesktopNode | None:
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
        """Walk the UIA control view in the same order as `_walk_uia_nodes` and return a retained element pointer."""
        if self._uia_obj is None:
            return None
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        root = ctypes.c_void_p()
        hr = self._vtbl_fn(
            self._uia_obj, _VTBL_UIA_ELEM_FROM_HANDLE, ctypes.c_long, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)
        )(self._uia_obj, hwnd, ctypes.byref(root))
        if hr != 0 or not root.value:
            return None

        walker = ctypes.c_void_p()
        hr_w = self._vtbl_fn(
            self._uia_obj, _VTBL_UIA_CONTROL_VIEW_WALKER, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p)
        )(self._uia_obj, ctypes.byref(walker))
        if hr_w != 0 or not walker.value:
            self._release(root)
            return None

        want_aid = (automation_id or "").strip()[:80]
        want_lbl = (label or "").strip()[:120]
        seen = 0
        matched = ctypes.c_void_p()

        def _visit(el: Any, depth: int) -> None:
            nonlocal seen, matched
            if matched.value or seen >= _MAX_NODES or depth > _MAX_DEPTH or not el.value:
                return
            name_bstr = ctypes.c_void_p()
            aid_bstr = ctypes.c_void_p()
            ctype_id = ctypes.c_int(0)
            try:
                self._vtbl_fn(el, _VTBL_ELEM_NAME, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(name_bstr))
                self._vtbl_fn(el, _VTBL_ELEM_AUTOMATION_ID, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(aid_bstr))
                self._vtbl_fn(el, _VTBL_ELEM_CONTROL_TYPE, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(el, ctypes.byref(ctype_id))
            except Exception:  # noqa: BLE001
                return
            cur_lbl = self._read_bstr(name_bstr).strip()[:120]
            cur_aid = self._read_bstr(aid_bstr).strip()[:80]
            role = _UIA_TYPES.get(ctype_id.value, "pane")
            if depth > 0 and (cur_lbl or role in ("edit", "button", "listitem")):
                idx = seen
                seen += 1
                hit = False
                if match_label_only and want_lbl and cur_lbl == want_lbl:
                    hit = True
                elif not match_label_only and idx == node_index:
                    if (not want_aid or cur_aid == want_aid) and (not want_lbl or cur_lbl == want_lbl):
                        hit = True
                if hit:
                    self._add_ref(el)
                    matched = ctypes.c_void_p(el.value)
                    return
            child = ctypes.c_void_p()
            hr_c = self._vtbl_fn(
                walker, _VTBL_WALKER_FIRST_CHILD, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(walker, el, ctypes.byref(child))
            while hr_c == 0 and child.value and not matched.value and seen < _MAX_NODES:
                _visit(child, depth + 1)
                nxt = ctypes.c_void_p()
                hr_c = self._vtbl_fn(
                    walker, _VTBL_WALKER_NEXT_SIBLING, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
                )(walker, child, ctypes.byref(nxt))
                self._release(child)
                child = nxt
            if child.value:
                self._release(child)

        try:
            _visit(root, 0)
        finally:
            self._release(walker)
            self._release(root)
        return matched if matched.value else None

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

    def invoke_background(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        """Invoke a UIA control in the background via IUIAutomationInvokePattern::Invoke."""
        hwnd = self._hwnd_from_id(window_id)
        el = self._find_uia_element(hwnd, node_index, automation_id, label)
        if el is None:
            return False
        pat = None
        try:
            pat = self._get_pattern(el, _UIA_INVOKE_PATTERN, _IID_INVOKE_PATTERN)
            if pat is None:
                return False
            hr = self._vtbl_fn(pat, 3, self._ctypes.c_long)(pat)
            return hr == 0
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
            pat = self._get_pattern(el, _UIA_VALUE_PATTERN, _IID_VALUE_PATTERN)
            if pat is None:
                return False
            sys_alloc = self._oleaut32.SysAllocString
            sys_alloc.restype = ctypes.c_void_p
            sys_alloc.argtypes = [ctypes.c_wchar_p]
            bstr = sys_alloc(str(text or ""))
            if not bstr:
                return False
            hr = self._vtbl_fn(pat, 3, ctypes.c_long, ctypes.c_void_p)(pat, bstr)
            return hr == 0
        except Exception:  # noqa: BLE001
            return False
        finally:
            if bstr:
                self._oleaut32.SysFreeString(ctypes.c_void_p(bstr))
            self._release(pat)
            self._release(el)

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

    def send_key_background(self, window_id: str, key: str) -> bool:
        return False

    def invoke_foreground(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        raise BackgroundInputRefusedError("Foreground desktop invoke requires a live Windows session with the app open.")

    def set_value_foreground(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        raise BackgroundInputRefusedError("Foreground desktop typing requires a live Windows session with the app open.")

    def send_key_foreground(self, window_id: str, key: str) -> bool:
        raise BackgroundInputRefusedError("Foreground desktop key press requires a live Windows session with the app open.")

    def foreground_window_id(self) -> str | None:
        hwnd = self._user32.GetForegroundWindow()
        return f"hwnd:{int(hwnd)}" if hwnd else None

    def cursor_position(self) -> tuple[int, int]:
        ctypes = self._ctypes
        from ctypes import wintypes  # noqa: PLC0415

        pt = wintypes.POINT()
        self._user32.GetCursorPos(ctypes.byref(pt))
        return (int(pt.x), int(pt.y))
