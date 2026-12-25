"""Windows privacy-aware clipboard writer with 60-second conditional auto-clear.

On Windows (`ctypes`):
- Writes CF_UNICODETEXT.
- Sets `ExcludeClipboardContentFromMonitorProcessing`, `CanIncludeInClipboardHistory` = 0,
  and `CanUploadToCloudClipboard` = 0 so the verification code stays out of Windows
  Clipboard History and Cloud Clipboard sync.
- Schedules a timer (`clear_after_s`, default 60s) that clears the clipboard ONLY if it
  still holds that exact code.
"""
from __future__ import annotations

import ctypes
import struct
import sys
import threading
from typing import Protocol

CLEAR_AFTER_SECONDS = 60.0

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002

_PRIVACY_FORMATS = (
    ("ExcludeClipboardContentFromMonitorProcessing", 1),
    ("CanIncludeInClipboardHistory", 0),
    ("CanUploadToCloudClipboard", 0),
)


class ClipboardBackend(Protocol):
    def write_secret(self, text: str) -> bool: ...
    def read_text(self) -> str | None: ...
    def clear(self) -> bool: ...


class WindowsClipboardBackend:
    """Win32 clipboard via ctypes with Clipboard History / Cloud Sync / Monitor exclusions."""

    def _alloc_global(self, data: bytes) -> int:
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_int

        h_mem = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not h_mem:
            raise MemoryError("GlobalAlloc failed")
        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            kernel32.GlobalFree(h_mem)
            raise MemoryError("GlobalLock failed")
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(h_mem)
        return int(h_mem)

    def write_secret(self, text: str) -> bool:
        if sys.platform != "win32":
            return False
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.EmptyClipboard.restype = ctypes.c_int
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
        user32.RegisterClipboardFormatW.restype = ctypes.c_uint
        user32.CloseClipboard.restype = ctypes.c_int
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]

        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            encoded = (text + "\0").encode("utf-16-le")
            h_text = self._alloc_global(encoded)
            if not user32.SetClipboardData(_CF_UNICODETEXT, h_text):
                kernel32.GlobalFree(h_text)
                return False
            for fmt_name, dword_val in _PRIVACY_FORMATS:
                fmt_id = user32.RegisterClipboardFormatW(fmt_name)
                if fmt_id:
                    h_flag = self._alloc_global(struct.pack("<I", dword_val))
                    if not user32.SetClipboardData(fmt_id, h_flag):
                        kernel32.GlobalFree(h_flag)
            return True
        finally:
            user32.CloseClipboard()

    def read_text(self) -> str | None:
        if sys.platform != "win32":
            return None
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.GetClipboardData.argtypes = [ctypes.c_uint]
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.restype = ctypes.c_int
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

        if not user32.OpenClipboard(None):
            return None
        try:
            handle = user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return None
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    def clear(self) -> bool:
        if sys.platform != "win32":
            return False
        user32 = ctypes.windll.user32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.EmptyClipboard.restype = ctypes.c_int
        user32.CloseClipboard.restype = ctypes.c_int
        if not user32.OpenClipboard(None):
            return False
        try:
            return bool(user32.EmptyClipboard())
        finally:
            user32.CloseClipboard()


class CodeClipboard:
    """Writes a code to the clipboard and clears it after `clear_after_s` only if unchanged."""

    def __init__(
        self,
        backend: ClipboardBackend | None = None,
        *,
        clear_after_s: float = CLEAR_AFTER_SECONDS,
    ) -> None:
        self._backend: ClipboardBackend = backend or WindowsClipboardBackend()
        self._clear_after_s = clear_after_s
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._last_code: str | None = None

    def copy(self, code: str) -> bool:
        ok = self._backend.write_secret(code)
        if not ok:
            return False
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._last_code = code
            timer = threading.Timer(self._clear_after_s, self._clear_if_unchanged, args=(code,))
            timer.daemon = True
            self._timer = timer
            timer.start()
        return True

    def _clear_if_unchanged(self, expected_code: str) -> None:
        try:
            current = self._backend.read_text()
            if current == expected_code:
                self._backend.clear()
        except Exception:  # noqa: BLE001
            pass

    def clear_now_if_matching(self) -> None:
        """Called on lock or shutdown: cancel pending timer and clear if our code is still there."""
        with self._lock:
            timer = self._timer
            self._timer = None
            code = self._last_code
            self._last_code = None
        if timer is not None:
            timer.cancel()
        if code is not None:
            self._clear_if_unchanged(code)
