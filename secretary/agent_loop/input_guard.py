"""User-activity pause and double-Esc stop guard for computer-use tasks (ideas from Freefall, §9.2 & §9.7).

Zero keylogging: on Windows it checks only `GetLastInputInfo` (idle tick count), `GetCursorPos`,
and `GetAsyncKeyState(VK_ESCAPE)` — never any typed character.
"""
from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from typing import Literal

ESC_VK = 0x1B
_MODIFIER_VKS: tuple[int, ...] = (
    0x10, 0xA0, 0xA1,  # Shift, LShift, RShift
    0x11, 0xA2, 0xA3,  # Control, LControl, RControl
    0x12, 0xA4, 0xA5,  # Alt, LAlt, RAlt
    0x5B, 0x5C,        # LWin, RWin
)
_KEYEVENTF_KEYUP = 0x0002
PollResult = Literal["ok", "paused_user_input", "cancelled_esc"]


def release_all_modifiers() -> None:
    """Release held modifier keys (Ctrl, Alt, Shift, Win) so aborting never leaves a key stuck."""
    if sys.platform != "win32":
        return
    import ctypes  # noqa: PLC0415

    user32 = ctypes.windll.user32
    for vk in _MODIFIER_VKS:
        try:
            if user32.GetAsyncKeyState(vk) & 0x8000:
                user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
        except Exception:  # noqa: BLE001 - best-effort cleanup on abort
            continue


class PauseController:
    """Thread-safe pause state for live computer-use runs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paused = False
        self._reason = ""

    def pause(self, reason: str = "owner_paused") -> None:
        with self._lock:
            self._paused = True
            self._reason = (reason or "owner_paused")[:120]

    def resume(self) -> None:
        with self._lock:
            self._paused = False
            self._reason = ""

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason


def _win32_last_input_tick() -> int | None:
    if sys.platform != "win32":
        return None
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    class _LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = _LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return int(info.dwTime)
    return None


def _win32_cursor_pos() -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return None


def _win32_esc_pressed() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes  # noqa: PLC0415

    return bool(ctypes.windll.user32.GetAsyncKeyState(ESC_VK) & 0x8001)


class UserActivityMonitor:
    """Pauses a run when the owner touches mouse/keyboard; cancels on double-Esc within `esc_window_s`."""

    def __init__(
        self,
        cancel_token: object | None = None,
        pause_controller: PauseController | None = None,
        *,
        esc_window_s: float = 1.0,
        activity_probe: Callable[[], bool] | None = None,
        esc_probe: Callable[[], bool] | None = None,
        release_keys: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._cancel = cancel_token
        self._pause = pause_controller or PauseController()
        self._esc_window_s = float(esc_window_s)
        self._activity_probe = activity_probe
        self._esc_probe = esc_probe
        self._release_keys = release_keys if release_keys is not None else release_all_modifiers
        self._clock = clock
        self._last_esc_ts: float | None = None
        self._baseline_tick = _win32_last_input_tick() if activity_probe is None else None
        self._baseline_cursor = _win32_cursor_pos() if activity_probe is None else None

    @property
    def pause_controller(self) -> PauseController:
        return self._pause

    def _detect_esc(self) -> bool:
        if self._esc_probe is not None:
            return bool(self._esc_probe())
        return _win32_esc_pressed()

    def _detect_activity(self) -> bool:
        if self._activity_probe is not None:
            return bool(self._activity_probe())
        if sys.platform != "win32":
            return False
        tick = _win32_last_input_tick()
        cur = _win32_cursor_pos()
        moved = self._baseline_cursor is not None and cur is not None and cur != self._baseline_cursor
        ticked = self._baseline_tick is not None and tick is not None and tick != self._baseline_tick
        if moved or ticked:
            self._baseline_tick = tick
            self._baseline_cursor = cur
            return True
        return False

    def poll(self) -> PollResult:
        """Check for double-Esc cancellation first, then physical user input pause."""
        if self._detect_esc():
            now = self._clock()
            if self._last_esc_ts is not None and (now - self._last_esc_ts) <= self._esc_window_s:
                self._last_esc_ts = None
                self._release_keys()
                if self._cancel is not None and callable(getattr(self._cancel, "cancel", None)):
                    self._cancel.cancel()
                return "cancelled_esc"
            self._last_esc_ts = now

        if self._detect_activity():
            if not self._pause.is_paused():
                self._release_keys()
            self._pause.pause("user_input")
            return "paused_user_input"

        if self._pause.is_paused():
            return "paused_user_input"
        return "ok"
