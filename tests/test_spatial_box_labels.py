"""Tests for spatial label pairing of unlabeled, duplicate, or picture-mode desktop boxes."""
from __future__ import annotations

from secretary.collectors.desktop.policy import Rect
from secretary.collectors.desktop.surface import RawDesktopNode, RawDesktopTree, SafeDesktopSurface, WindowInfo


class _StaticBackend:
    def __init__(self, tree: RawDesktopTree) -> None:
        self._tree = tree

    def list_windows(self) -> list[WindowInfo]:
        return [self._tree.window]

    def observe_window(self, window_id: str) -> RawDesktopTree:
        return self._tree

    def capture_window_png(self, window_id: str) -> bytes:
        return b""

    def element_at_point(self, window_id: str, x: int, y: int) -> RawDesktopNode | None:
        return None

    def invoke_background(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        return True

    def set_value_background(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        return True

    def add_text_background(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        return True

    def select_background(self, window_id: str, node_index: int, automation_id: str, label: str, option: str) -> bool:
        return True

    def scroll_background(self, window_id: str, direction: str) -> bool:
        return False

    def send_key_background(self, window_id: str, key: str) -> bool:
        return False

    def post_click(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        return False

    def post_text(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        return False

    def invoke_foreground(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        return False

    def set_value_foreground(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        return False

    def send_key_foreground(self, window_id: str, key: str) -> bool:
        return False

    def scroll_foreground(self, window_id: str, direction: str) -> bool:
        return False

    def open_app(self, name: str) -> str:
        return self._tree.window.window_id

    def settle(self, window_id: str) -> None:
        pass

    def owner_approved(self) -> None:
        pass

    def foreground_window_id(self) -> str | None:
        return "other"

    def cursor_position(self) -> tuple[int, int]:
        return (0, 0)


def _observe(nodes: tuple[RawDesktopNode, ...], *, backend: str = "uia") -> SafeDesktopSurface:
    win = WindowInfo(window_id="w1", process_name="flashdeck.exe", title="Flash Deck", rect=Rect(0, 0, 900, 600))
    tree = RawDesktopTree(window=win, text="Flash Deck", nodes=nodes, backend=backend)
    return SafeDesktopSurface(backend=_StaticBackend(tree), allowed_apps=("flash deck",), owner_request="add card in flash deck")


def test_unlabeled_uia_boxes_get_nearest_above_or_left_text_label() -> None:
    surface = _observe((
        RawDesktopNode(control_type="text", label="Front", rect=Rect(200, 100, 80, 20)),
        RawDesktopNode(control_type="edit", label="", rect=Rect(200, 130, 300, 32)),
        RawDesktopNode(control_type="text", label="Category:", rect=Rect(80, 226, 90, 20)),
        RawDesktopNode(control_type="combobox", label="", rect=Rect(200, 220, 200, 32), options=("Bones", "Skull")),
    ))
    obs = surface.observe("w1")
    edit = next(c for c in obs.controls if c.control_type == "edit")
    combo = next(c for c in obs.controls if c.control_type == "combobox")
    assert edit.label == "Front"
    assert combo.label == "Category"


def test_duplicate_uia_box_labels_disambiguated_by_nearby_text() -> None:
    surface = _observe((
        RawDesktopNode(control_type="text", label="Front", rect=Rect(200, 100, 80, 20)),
        RawDesktopNode(control_type="edit", label="Input", rect=Rect(200, 130, 300, 32)),
        RawDesktopNode(control_type="text", label="Back side", rect=Rect(200, 230, 100, 20)),
        RawDesktopNode(control_type="edit", label="Input", rect=Rect(200, 260, 300, 32)),
    ))
    obs = surface.observe("w1")
    edits = [c for c in obs.controls if c.control_type == "edit"]
    assert [e.label for e in edits] == ["Front: Input", "Back side: Input"]


def test_picture_mode_box_pairs_with_label_above_and_unique_uia_label_unchanged() -> None:
    # Picture mode box whose placeholder sits below its field header
    pic_surface = _observe((
        RawDesktopNode(control_type="text", label="Front", rect=Rect(200, 100, 60, 20), source="picture"),
        RawDesktopNode(control_type="box", label="Type the question", rect=Rect(200, 140, 180, 20), source="picture"),
        RawDesktopNode(control_type="text", label="Back side", rect=Rect(200, 240, 80, 20), source="picture"),
        RawDesktopNode(control_type="box", label="Type the answer", rect=Rect(200, 280, 180, 20), source="picture"),
    ), backend="picture")
    pic_obs = pic_surface.observe("w1")
    boxes = [c for c in pic_obs.controls if c.control_type == "box"]
    assert [b.label for b in boxes] == ["Front: Type the question", "Back side: Type the answer"]

    # Unique non-empty UIA label stays untouched
    uia_surface = _observe((
        RawDesktopNode(control_type="text", label="Header", rect=Rect(200, 100, 80, 20)),
        RawDesktopNode(control_type="edit", label="Message", rect=Rect(200, 130, 300, 32)),
    ))
    uia_obs = uia_surface.observe("w1")
    assert next(c for c in uia_obs.controls if c.control_type == "edit").label == "Message"


def test_unlabeled_box_near_password_label_gets_blocked_as_t3() -> None:
    surface = _observe((
        RawDesktopNode(control_type="text", label="Password", rect=Rect(200, 100, 80, 20)),
        RawDesktopNode(control_type="edit", label="", rect=Rect(200, 130, 300, 32)),
    ))
    obs = surface.observe("w1")
    edit = next(c for c in obs.controls if c.control_type == "edit")
    assert edit.label == "Password"
    assert edit.tier == "T3"
