"""Safe desktop accessibility surface enforcing allowlists, background-first input, and snapshot binding.

Ideas borrowed from Cua Driver and Freefall (docs/AGENT_LOOP_DESIGN.md §9.7):
- Background input by default; refuses silently taking focus or moving the real mouse.
- Tracks focus and cursor disturbances before and after every background action.
- Checks what changed after each action.
- Enforces snapshot_hash matching, T3 hard-blocks, T2 approval requirements, and Explorer notes_dir scoping.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from secretary.collectors.desktop.policy import (
    ALLOWED_APP_IDS,
    BackgroundInputRefusedError,
    DesktopControl,
    DesktopError,
    DesktopObservation,
    DesktopRefusedError,
    Rect,
    classify_desktop_control,
    classify_shortcut,
    is_explorer_path_allowed,
    is_process_allowed,
    parse_allowed_apps,
)
from secretary.safety.untrusted import detect_injection, strip_hidden_content


class StaleDesktopSnapshotError(DesktopError):
    """Raised when a desktop window changed since the observation was taken."""


@dataclass(frozen=True)
class WindowInfo:
    window_id: str
    process_name: str
    title: str
    folder_path: str = ""
    rect: Rect | None = None


@dataclass(frozen=True)
class RawDesktopNode:
    control_type: str
    label: str
    automation_id: str = ""
    rect: Rect | None = None
    is_password: bool = False
    is_enabled: bool = True
    supports_background: bool = True
    options: tuple[str, ...] = ()
    source: str = "uia"


@dataclass(frozen=True)
class RawDesktopTree:
    window: WindowInfo
    text: str
    nodes: tuple[RawDesktopNode, ...]
    backend: str = "uia"


@dataclass(frozen=True)
class DesktopActionResult:
    changed: bool
    change_summary: str
    new_snapshot_hash: str
    used_foreground: bool = False
    focus_disturbed: bool = False
    cursor_moved: bool = False


class DesktopBackend(Protocol):
    def list_windows(self) -> list[WindowInfo]: ...
    def observe_window(self, window_id: str) -> RawDesktopTree: ...
    def capture_window_png(self, window_id: str) -> bytes: ...
    def element_at_point(self, window_id: str, x: int, y: int) -> RawDesktopNode | None: ...
    def invoke_background(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool: ...
    def set_value_background(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool: ...
    def select_background(self, window_id: str, node_index: int, automation_id: str, label: str, option: str) -> bool: ...
    def scroll_background(self, window_id: str, direction: str) -> bool: ...
    def send_key_background(self, window_id: str, key: str) -> bool: ...
    def invoke_foreground(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool: ...
    def set_value_foreground(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool: ...
    def send_key_foreground(self, window_id: str, key: str) -> bool: ...
    def foreground_window_id(self) -> str | None: ...
    def cursor_position(self) -> tuple[int, int]: ...


class SafeDesktopSurface:
    """Policy-enforcing wrapper around any DesktopBackend (Win32 UIA/MSAA or offline mock)."""

    def __init__(
        self,
        backend: DesktopBackend,
        *,
        allowed_apps: Iterable[str] | str = ALLOWED_APP_IDS,
        notes_dir: Path | str | None = None,
        extra_danger: Iterable[str] = (),
    ) -> None:
        self.backend = backend
        self.allowed_apps: tuple[str, ...] = (
            parse_allowed_apps(allowed_apps) if isinstance(allowed_apps, str) else tuple(a.lower() for a in allowed_apps)
        )
        self.notes_dir = Path(notes_dir) if notes_dir else None
        self.extra_danger = tuple(extra_danger)
        self.last_obs: DesktopObservation | None = None
        self.focus_disturbances = 0
        self.cursor_disturbances = 0

    def list_allowed_windows(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for win in self.backend.list_windows():
            ok, app_id, _reason = is_process_allowed(
                win.process_name, title=win.title, allowed_apps=self.allowed_apps
            )
            if not ok or app_id is None:
                continue
            if app_id == "explorer":
                path_ok, _ = is_explorer_path_allowed(win.folder_path, self.notes_dir)
                if not path_ok:
                    continue
            out.append({
                "window_id": win.window_id,
                "app_id": app_id,
                "process_name": win.process_name,
                "title": win.title,
                "folder_path": win.folder_path,
            })
        return out

    def resolve_window(self, app_or_id: str) -> WindowInfo:
        target = (app_or_id or "").strip().lower()
        for win in self.backend.list_windows():
            ok, app_id, reason = is_process_allowed(
                win.process_name, title=win.title, allowed_apps=self.allowed_apps
            )
            if win.window_id.lower() == target or win.process_name.lower() == target:
                if not ok or app_id is None:
                    raise DesktopRefusedError(reason or "That desktop window is blocked.")
                if app_id == "explorer":
                    path_ok, path_reason = is_explorer_path_allowed(win.folder_path, self.notes_dir)
                    if not path_ok:
                        raise DesktopRefusedError(path_reason)
                return win
            if ok and app_id and (app_id == target or target in win.title.lower()):
                if app_id == "explorer":
                    path_ok, path_reason = is_explorer_path_allowed(win.folder_path, self.notes_dir)
                    if not path_ok:
                        raise DesktopRefusedError(path_reason)
                return win
        if target in ("settings", "cmd", "powershell", "regedit", "terminal", "installer", "taskmgr"):
            raise DesktopRefusedError(f"Desktop app '{app_or_id}' is permanently blocked.")
        raise DesktopRefusedError(f"No allowed desktop window found for '{app_or_id}'.")

    def _build_observation(self, tree: RawDesktopTree) -> DesktopObservation:
        win = tree.window
        ok, app_id, reason = is_process_allowed(
            win.process_name, title=win.title, allowed_apps=self.allowed_apps
        )
        if not ok or app_id is None:
            raise DesktopRefusedError(reason or "That desktop window is blocked.")
        if app_id == "explorer":
            path_ok, path_reason = is_explorer_path_allowed(win.folder_path, self.notes_dir)
            if not path_ok:
                raise DesktopRefusedError(path_reason)

        raw_text = tree.text or ""
        if "<" in raw_text and ">" in raw_text:
            clean_text, _frags, _hits = strip_hidden_content(raw_text)
        else:
            clean_text = raw_text

        controls: list[DesktopControl] = []
        has_pw = False
        for idx, node in enumerate(tree.nodes[:100], 1):
            tier, block_reason = classify_desktop_control(
                app_id=app_id,
                control_type=node.control_type,
                label=node.label,
                automation_id=node.automation_id,
                is_password=node.is_password,
                extra_danger=self.extra_danger,
            )
            if node.is_password:
                has_pw = True
            controls.append(DesktopControl(
                n=idx,
                control_type=node.control_type,
                label=(node.label or "")[:120],
                automation_id=(node.automation_id or "")[:80],
                rect=node.rect,
                is_password=node.is_password,
                is_enabled=node.is_enabled,
                tier=tier,
                block_reason=block_reason,
                supports_background=node.supports_background,
                options=tuple(node.options[:40]),
                source=node.source or tree.backend,
            ))
        return DesktopObservation(
            window_id=win.window_id,
            app_id=app_id,
            process_name=win.process_name,
            title=win.title,
            folder_path=win.folder_path,
            text=clean_text,
            controls=tuple(controls),
            has_password=has_pw,
            source_backend=tree.backend,
        )

    def observe(self, app_or_window_id: str) -> DesktopObservation:
        win = self.resolve_window(app_or_window_id)
        tree = self.backend.observe_window(win.window_id)
        obs = self._build_observation(tree)
        self.last_obs = obs
        return obs

    def _same_harmless_control(self, live: DesktopObservation, expected_hash: str, control_n: int) -> bool:
        """Only text changed by itself (a clock, a word count) and control n is still the same T0 control.
        Anything needing approval keeps the exact check, because what is on screen is what was approved."""
        seen = self.last_obs
        if seen is None or seen.snapshot_hash != expected_hash or (
            (seen.window_id, seen.title, seen.folder_path) != (live.window_id, live.title, live.folder_path)
        ):
            return False

        def key(c: DesktopControl) -> tuple:
            return (c.n, c.control_type, c.automation_id, c.tier, c.is_password, "" if c.control_type == "text" else c.label)

        ctrl = next((c for c in live.controls if c.n == control_n), None)
        return ctrl is not None and ctrl.tier == "T0" and [key(c) for c in seen.controls] == [key(c) for c in live.controls]

    def _require_fresh(self, window_id: str, expected_hash: str, *, control_n: int = 0) -> DesktopObservation:
        tree = self.backend.observe_window(window_id)
        live = self._build_observation(tree)
        if live.snapshot_hash != expected_hash and not self._same_harmless_control(live, expected_hash, control_n):
            self.last_obs = live
            raise StaleDesktopSnapshotError("The desktop window changed since you last looked. Call look again.")
        return live

    def _require_control(self, obs: DesktopObservation, control_n: int) -> DesktopControl:
        for c in obs.controls:
            if c.n == control_n:
                return c
        raise StaleDesktopSnapshotError(f"Control [{control_n}] is no longer present in {obs.app_id}. Call look again.")

    def _assert_tier(self, ctrl: DesktopControl, *, approved: bool) -> None:
        if ctrl.tier == "T3":
            raise DesktopRefusedError(ctrl.block_reason or "T3 desktop control is permanently blocked.")
        if ctrl.tier == "T2" and not approved:
            raise DesktopRefusedError("This desktop action requires owner approval first.")

    def _measure_after(
        self,
        window_id: str,
        before_obs: DesktopObservation,
        before_fg: str | None,
        before_cursor: tuple[int, int],
        *,
        used_foreground: bool,
    ) -> DesktopActionResult:
        after_fg = self.backend.foreground_window_id()
        after_cursor = self.backend.cursor_position()
        focus_disturbed = (before_fg is not None and after_fg != before_fg)
        cursor_moved = (after_cursor != before_cursor)
        if not used_foreground:
            if focus_disturbed:
                self.focus_disturbances += 1
            if cursor_moved:
                self.cursor_disturbances += 1
        after_obs = self._build_observation(self.backend.observe_window(window_id))
        self.last_obs = after_obs
        changed = after_obs.snapshot_hash != before_obs.snapshot_hash
        summary = (
            f"Changed ({before_obs.title[:40]} -> {after_obs.title[:40]})"
            if changed
            else "No visible control/text change."
        )
        return DesktopActionResult(
            changed=changed,
            change_summary=summary,
            new_snapshot_hash=after_obs.snapshot_hash,
            used_foreground=used_foreground,
            focus_disturbed=focus_disturbed,
            cursor_moved=cursor_moved,
        )

    def screenshot(self, window_id: str) -> bytes:
        win = self.resolve_window(window_id)
        return self.backend.capture_window_png(win.window_id)

    def element_at_point(self, window_id: str, x: int, y: int) -> DesktopControl | None:
        obs = self.observe(window_id)
        node = self.backend.element_at_point(obs.window_id, int(x), int(y))
        if node is None:
            return None
        tier, block_reason = classify_desktop_control(
            app_id=obs.app_id,
            control_type=node.control_type,
            label=node.label,
            automation_id=node.automation_id,
            is_password=node.is_password,
            extra_danger=self.extra_danger,
        )
        if node.label and detect_injection(node.label):
            tier, block_reason = "T3", "control label reads like an instruction to an AI"
        return DesktopControl(
            n=0,
            control_type=node.control_type,
            label=(node.label or "")[:120],
            automation_id=(node.automation_id or "")[:80],
            rect=node.rect,
            is_password=node.is_password,
            is_enabled=node.is_enabled,
            tier=tier,
            block_reason=block_reason,
            supports_background=node.supports_background,
            options=tuple(node.options[:40]),
            source=node.source or obs.source_backend,
        )

    def click(
        self,
        window_id: str,
        control_n: int,
        *,
        expected_hash: str,
        approved: bool = False,
        allow_foreground: bool = False,
    ) -> DesktopActionResult:
        obs = self._require_fresh(window_id, expected_hash, control_n=control_n)
        ctrl = self._require_control(obs, control_n)
        self._assert_tier(ctrl, approved=approved)

        before_fg = self.backend.foreground_window_id()
        before_cursor = self.backend.cursor_position()
        idx = ctrl.n - 1
        used_fg = False

        ok_bg = ctrl.supports_background and self.backend.invoke_background(
            obs.window_id, idx, ctrl.automation_id, ctrl.label
        )
        if not ok_bg:
            if not (allow_foreground and approved):
                raise BackgroundInputRefusedError(
                    f"{obs.title or obs.app_id} refused background input for '{ctrl.label}'. "
                    "Ask before bringing it to the front."
                )
            used_fg = True
            self.backend.invoke_foreground(obs.window_id, idx, ctrl.automation_id, ctrl.label)
        return self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=used_fg)

    def fill(
        self,
        window_id: str,
        control_n: int,
        text: str,
        *,
        expected_hash: str,
        approved: bool = False,
        allow_foreground: bool = False,
    ) -> DesktopActionResult:
        """Set text in a desktop input box without ever pressing Enter."""
        obs = self._require_fresh(window_id, expected_hash)
        ctrl = self._require_control(obs, control_n)
        self._assert_tier(ctrl, approved=approved)

        before_fg = self.backend.foreground_window_id()
        before_cursor = self.backend.cursor_position()
        idx = ctrl.n - 1
        val = (text or "")[:500]
        used_fg = False

        ok_bg = ctrl.supports_background and self.backend.set_value_background(
            obs.window_id, idx, ctrl.automation_id, ctrl.label, val
        )
        if not ok_bg:
            if not (allow_foreground and approved):
                raise BackgroundInputRefusedError(
                    f"{obs.title or obs.app_id} refused background typing for '{ctrl.label}'. "
                    "Ask before bringing it to the front."
                )
            used_fg = True
            self.backend.set_value_foreground(obs.window_id, idx, ctrl.automation_id, ctrl.label, val)
        return self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=used_fg)

    def choose(
        self,
        window_id: str,
        control_n: int,
        option: str,
        *,
        expected_hash: str,
        approved: bool = False,
    ) -> DesktopActionResult:
        obs = self._require_fresh(window_id, expected_hash)
        ctrl = self._require_control(obs, control_n)
        self._assert_tier(ctrl, approved=approved)
        if ctrl.options and option not in ctrl.options:
            raise DesktopError(f"Option '{option}' is not in the list for '{ctrl.label}'.")

        before_fg = self.backend.foreground_window_id()
        before_cursor = self.backend.cursor_position()
        ok_bg = ctrl.supports_background and self.backend.select_background(
            obs.window_id, ctrl.n - 1, ctrl.automation_id, ctrl.label, option
        )
        if not ok_bg:
            raise BackgroundInputRefusedError(
                f"{obs.title or obs.app_id} refused background selection for '{ctrl.label}'."
            )
        return self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=False)

    def scroll(self, window_id: str, direction: str) -> DesktopActionResult:
        obs = self.observe(window_id)
        before_fg = self.backend.foreground_window_id()
        before_cursor = self.backend.cursor_position()
        d = "up" if direction == "up" else "down"
        ok_bg = self.backend.scroll_background(obs.window_id, d)
        if not ok_bg:
            raise BackgroundInputRefusedError(f"{obs.title or obs.app_id} refused background scrolling.")
        return self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=False)

    def press_key(
        self,
        window_id: str,
        key: str,
        *,
        expected_hash: str,
        approved: bool = False,
        allow_foreground: bool = False,
        in_form: bool = False,
    ) -> DesktopActionResult:
        obs = self._require_fresh(window_id, expected_hash)
        tier, reason = classify_shortcut(key, in_form=in_form, app_id=obs.app_id)
        if tier == "T3":
            raise DesktopRefusedError(reason)
        if tier == "T2" and not approved:
            raise DesktopRefusedError(reason)

        before_fg = self.backend.foreground_window_id()
        before_cursor = self.backend.cursor_position()
        used_fg = False
        ok_bg = self.backend.send_key_background(obs.window_id, key)
        if not ok_bg:
            if not (allow_foreground and approved):
                raise BackgroundInputRefusedError(
                    f"{obs.title or obs.app_id} refused background key '{key}'. Ask before bringing it to the front."
                )
            used_fg = True
            self.backend.send_key_foreground(obs.window_id, key)
        return self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=used_fg)
