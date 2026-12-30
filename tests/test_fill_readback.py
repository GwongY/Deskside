"""Tests for zero-LLM typing read-back and immediate post_text fallback in SafeDesktopSurface.fill()."""
from __future__ import annotations

from secretary.collectors.desktop.policy import Rect
from secretary.collectors.desktop.surface import SafeDesktopSurface, RawDesktopNode, RawDesktopTree, WindowInfo


class _FakeBackend:
    """Minimal desktop backend to test silent ValuePattern drops vs real writes."""

    def __init__(self, *, silent_drop: bool = True, post_text_works: bool = True, initial_value: str = "") -> None:
        self.silent_drop = silent_drop
        self.post_text_works = post_text_works
        self.value = initial_value
        self.calls: list[str] = []
        self._win = WindowInfo(
            window_id="w1",
            process_name="pingo.exe",
            title="Pingo",
            rect=Rect(0, 0, 800, 600),
        )

    def list_windows(self) -> list[WindowInfo]:
        return [self._win]

    def observe_window(self, window_id: str) -> RawDesktopTree:
        return RawDesktopTree(
            window=self._win,
            text=f"Pingo chat\n{self.value}".strip(),
            nodes=(
                RawDesktopNode(
                    control_type="edit",
                    label="Message",
                    automation_id="msg_box",
                    rect=Rect(40, 500, 700, 40),
                    value=self.value,
                ),
            ),
            backend="uia",
        )

    def capture_window_png(self, window_id: str) -> bytes:
        return b""

    def element_at_point(self, window_id: str, x: int, y: int) -> RawDesktopNode | None:
        return None

    def invoke_background(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        return True

    def set_value_background(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        self.calls.append("set_value_background")
        if not self.silent_drop:
            self.value = text
        return True

    def add_text_background(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        self.calls.append("add_text_background")
        if not self.silent_drop:
            self.value = (self.value + "\n" + text).strip()
        return True

    def post_text(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        self.calls.append("post_text")
        if self.post_text_works:
            self.value = (self.value + text) if self.value else text
            return True
        return False

    def select_background(self, window_id: str, node_index: int, automation_id: str, label: str, option: str) -> bool:
        return False

    def scroll_background(self, window_id: str, direction: str) -> bool:
        return False

    def send_key_background(self, window_id: str, key: str) -> bool:
        return False

    def post_click(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        return False

    def invoke_foreground(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        return False

    def set_value_foreground(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        self.calls.append("set_value_foreground")
        self.value = text
        return True

    def send_key_foreground(self, window_id: str, key: str) -> bool:
        return False

    def scroll_foreground(self, window_id: str, direction: str) -> bool:
        return False

    def open_app(self, name: str) -> str:
        return "w1"

    def settle(self, window_id: str) -> None:
        pass

    def owner_approved(self) -> None:
        pass

    def foreground_window_id(self) -> str | None:
        return "other_win"

    def cursor_position(self) -> tuple[int, int]:
        return (100, 100)


def _surface(backend: _FakeBackend) -> SafeDesktopSurface:
    return SafeDesktopSurface(backend=backend, allowed_apps=("pingo",), owner_request="send hi in pingo")


def test_silent_drop_triggers_immediate_post_text_fallback() -> None:
    backend = _FakeBackend(silent_drop=True, post_text_works=True)
    surface = _surface(backend)
    obs = surface.observe("w1")
    res = surface.fill("w1", 1, "see you at 6", expected_hash=obs.snapshot_hash)

    assert backend.calls == ["set_value_background", "post_text"]
    assert backend.value == "see you at 6"
    assert res.changed is True
    assert res.used_foreground is False
    assert surface.focus_disturbances == 0
    assert surface.cursor_disturbances == 0


def test_successful_background_fill_does_not_call_post_text() -> None:
    backend = _FakeBackend(silent_drop=False, post_text_works=True)
    surface = _surface(backend)
    obs = surface.observe("w1")
    res = surface.fill("w1", 1, "see you at 6", expected_hash=obs.snapshot_hash)

    assert backend.calls == ["set_value_background"]
    assert backend.value == "see you at 6"
    assert res.changed is True


def test_non_empty_box_replace_does_not_append_via_post_text() -> None:
    backend = _FakeBackend(silent_drop=True, post_text_works=True, initial_value="existing text")
    surface = _surface(backend)
    obs = surface.observe("w1")
    res = surface.fill("w1", 1, "new text", expected_hash=obs.snapshot_hash, add=False)

    assert backend.calls == ["set_value_background"]
    assert backend.value == "existing text"
    assert res.changed is False


def test_non_empty_box_add_mode_falls_back_to_post_text() -> None:
    backend = _FakeBackend(silent_drop=True, post_text_works=True, initial_value="line 1")
    surface = _surface(backend)
    obs = surface.observe("w1")
    res = surface.fill("w1", 1, " line 2", expected_hash=obs.snapshot_hash, add=True)

    assert backend.calls == ["add_text_background", "post_text"]
    assert "line 2" in backend.value
    assert res.changed is True
