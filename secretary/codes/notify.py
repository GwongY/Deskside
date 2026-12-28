"""Windows toast notifications for verification codes (windows-toasts, Apache-2.0).

Privacy rules:
- Shown only when the app window is hidden or not in front.
- NEVER puts the verification code in the notification text (notifications persist in
  Windows Notification Center and can show on a locked screen).
- Shows "New code from <sender>" with a "Copy code" button (omitted when high_warning=True).
- Removes the notification when the code expires, is dismissed, or on lock/shutdown.
"""
from __future__ import annotations

from typing import Any, Callable, Protocol

from secretary.codes.store import CodeEntry
from secretary.win_notify import WindowsToaster, is_app_window_foreground  # noqa: F401 - re-exported


class CodeNotifier(Protocol):
    def show(self, entry: CodeEntry) -> None: ...
    def remove(self, entry_id: str) -> None: ...
    def clear_all(self) -> None: ...


class WindowsCodeNotifier(WindowsToaster):
    """Shows interactive Windows toast notifications via `windows-toasts`."""

    GROUP = "campus_secretary_codes"

    def __init__(
        self,
        *,
        on_copy: Callable[[str], bool],
        is_foreground_fn: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(app_name="Campus Secretary", group=self.GROUP)
        self._on_copy = on_copy
        self._is_foreground = is_foreground_fn or is_app_window_foreground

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
