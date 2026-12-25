"""Windows toast notifications for verification codes (windows-toasts, Apache-2.0).

Privacy rules:
- Shown only when the app window is hidden or not in front.
- NEVER puts the verification code in the notification text (notifications persist in
  Windows Notification Center and can show on a locked screen).
- Shows "New code from <sender>" with a "Copy code" button (omitted when high_warning=True).
- Removes the notification when the code expires, is dismissed, or on lock/shutdown.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
from typing import Any, Callable, Protocol

from secretary.codes.store import CodeEntry


class CodeNotifier(Protocol):
    def show(self, entry: CodeEntry) -> None: ...
    def remove(self, entry_id: str) -> None: ...
    def clear_all(self) -> None: ...


def is_app_window_foreground() -> bool:
    """Return True if the foreground window on Windows belongs to this process or its parent (Tauri)."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        fg_pid = int(pid.value)
        if not fg_pid:
            return False
        my_pid = os.getpid()
        parent_pid = os.getppid() if hasattr(os, "getppid") else 0
        return fg_pid in (my_pid, parent_pid)
    except Exception:  # noqa: BLE001
        return False


class WindowsCodeNotifier:
    """Shows interactive Windows toast notifications via `windows-toasts`."""

    GROUP = "campus_secretary_codes"

    def __init__(
        self,
        *,
        on_copy: Callable[[str], bool],
        is_foreground_fn: Callable[[], bool] | None = None,
    ) -> None:
        self._on_copy = on_copy
        self._is_foreground = is_foreground_fn or is_app_window_foreground
        self._lock = threading.Lock()
        self._toaster: Any = None
        self._active_toasts: dict[str, Any] = {}

    def _get_toaster(self) -> Any:
        if sys.platform != "win32":
            return None
        if self._toaster is not None:
            return self._toaster
        try:
            from windows_toasts import InteractableWindowsToaster

            self._toaster = InteractableWindowsToaster("Campus Secretary")
            return self._toaster
        except Exception:  # noqa: BLE001 - optional on non-Windows or headless environments
            return None

    def show(self, entry: CodeEntry) -> None:
        if self._is_foreground():
            return
        toaster = self._get_toaster()
        if toaster is None:
            return
        try:
            from windows_toasts import Toast, ToastButton

            sender = entry.sender_name or entry.sender_address or "Unknown sender"
            # Never include entry.code in the notification text.
            title = f"New code from {sender}"
            if entry.high_warning:
                lines = [title, "Warning: suspicious message. Open the app to review."]
                actions = ()
            else:
                lines = [title, "Open the app or press Copy code."]
                actions = (ToastButton("Copy code", arguments=f"copy:{entry.id}"),)

            def _on_activated(args: Any) -> None:
                arg_str = str(getattr(args, "arguments", "") or "")
                if arg_str == f"copy:{entry.id}":
                    try:
                        self._on_copy(entry.id)
                    except Exception:  # noqa: BLE001
                        pass

            toast = Toast(
                text_fields=lines,
                actions=actions,
                tag=entry.id,
                group=self.GROUP,
                expiration_time=entry.expires_at,
                expires_on_reboot=True,
                on_activated=_on_activated,
            )
            with self._lock:
                self._active_toasts[entry.id] = toast
            toaster.show_toast(toast)
        except Exception:  # noqa: BLE001 - toast failure must never break code delivery
            pass

    def remove(self, entry_id: str) -> None:
        with self._lock:
            toast = self._active_toasts.pop(entry_id, None)
        if toast is None:
            return
        toaster = self._get_toaster()
        if toaster is None:
            return
        try:
            toaster.remove_toast(toast)
        except Exception:  # noqa: BLE001
            pass

    def clear_all(self) -> None:
        with self._lock:
            toasts = list(self._active_toasts.values())
            self._active_toasts.clear()
        toaster = self._get_toaster()
        if toaster is None:
            return
        for toast in toasts:
            try:
                toaster.remove_toast(toast)
            except Exception:  # noqa: BLE001
                pass
