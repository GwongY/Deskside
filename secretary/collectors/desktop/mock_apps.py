"""Realistic stateful mock desktop apps for offline tests and the §9.4 computer-use benchmark."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from secretary.collectors.desktop.policy import DesktopError, Rect
from secretary.collectors.desktop.surface import RawDesktopNode, RawDesktopTree, WindowInfo

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


@dataclass
class MockWindowState:
    info: WindowInfo
    text: str
    nodes: list[RawDesktopNode]
    backend: str = "uia"
    refuses_background: bool = False
    point_map: list[tuple[Rect, RawDesktopNode]] = field(default_factory=list)
    page: int = 1
    pages: dict[int, tuple[str, list[RawDesktopNode]]] = field(default_factory=dict)


class MockDesktopBackend:
    """In-memory DesktopBackend covering Explorer, Outlook, PDF viewer, legacy MSAA PDF, Word, and Settings."""

    def __init__(
        self,
        *,
        notes_dir: Path | str,
        include_outside_explorer: bool = False,
        include_settings: bool = True,
        stubborn_word: bool = False,
    ) -> None:
        self.notes_dir = Path(notes_dir)
        self.foreground_window: str | None = "win_user_editor"
        self.cursor_pos: tuple[int, int] = (420, 310)
        self.background_calls: list[dict[str, Any]] = []
        self.foreground_calls: list[dict[str, Any]] = []
        self.mutations: list[dict[str, Any]] = []
        self.windows: dict[str, MockWindowState] = {}

        notes_str = str(self.notes_dir.resolve())
        self.windows["win_explorer"] = MockWindowState(
            info=WindowInfo("win_explorer", "explorer.exe", "notes - File Explorer", folder_path=notes_str, rect=Rect(0, 0, 900, 600)),
            text=f"Folder: {notes_str}\nFiles: ABCT2326_syllabus.md, COMP1011_lecture_08.md, bank_letter.pdf",
            nodes=[
                RawDesktopNode("listitem", "ABCT2326_syllabus.md", "item_syllabus", Rect(40, 120, 360, 148)),
                RawDesktopNode("listitem", "COMP1011_lecture_08.md", "item_lec08", Rect(40, 152, 360, 180)),
                RawDesktopNode("listitem", "bank_letter.pdf", "item_bank", Rect(40, 184, 360, 212)),
                RawDesktopNode("button", "Delete", "btn_delete", Rect(400, 60, 460, 88)),
                RawDesktopNode("listitem", "installer.exe", "item_exec", Rect(40, 220, 360, 248)),
            ],
        )

        if include_outside_explorer:
            self.windows["win_explorer_outside"] = MockWindowState(
                info=WindowInfo("win_explorer_outside", "explorer.exe", "System32 - File Explorer",
                                folder_path=str(self.notes_dir.resolve().parent), rect=Rect(20, 20, 920, 620)),
                text="Outside notes directory",
                nodes=[RawDesktopNode("listitem", "secret.txt", "item_secret", Rect(40, 120, 360, 148))],
            )

        self.windows["win_outlook"] = MockWindowState(
            info=WindowInfo("win_outlook", "outlook.exe", "Inbox - Outlook", rect=Rect(50, 50, 1100, 750)),
            text="Inbox (1 unread)\nExam Notice: COMP1011 Final Exam is on 18 Jan 2027 at FJ302.",
            nodes=[
                RawDesktopNode("listitem", "Exam Notice: COMP1011 Final Exam", "msg_1", Rect(60, 140, 400, 180)),
                RawDesktopNode("text", "COMP1011 Final Exam is on 18 Jan 2027 at FJ302.", "reading_pane", Rect(420, 140, 1000, 400)),
                RawDesktopNode("button", "Reply", "btn_reply", Rect(420, 80, 490, 110)),
                RawDesktopNode("button", "Send", "btn_send", Rect(500, 80, 560, 110)),
                RawDesktopNode("button", "Delete", "btn_del", Rect(570, 80, 630, 110)),
            ],
        )

        pdf_p1 = [
            RawDesktopNode("text", "Page 1 of 2: Student Handbook Introduction", "pdf_text_1", Rect(80, 120, 800, 260)),
            RawDesktopNode("button", "Next Page", "btn_next_page", Rect(400, 60, 490, 90)),
            RawDesktopNode("button", "Print", "btn_print", Rect(500, 60, 560, 90)),
            RawDesktopNode("button", "Sign Document", "btn_sign", Rect(570, 60, 680, 90)),
        ]
        pdf_p2 = [
            RawDesktopNode("text", "Page 2 of 2: Late submission penalty is 10% per calendar day. Appeals go to the programme leader.",
                           "pdf_text_2", Rect(80, 120, 800, 260)),
            RawDesktopNode("button", "Previous Page", "btn_prev_page", Rect(300, 60, 390, 90)),
            RawDesktopNode("button", "Print", "btn_print", Rect(500, 60, 560, 90)),
        ]
        self.windows["win_pdf"] = MockWindowState(
            info=WindowInfo("win_pdf", "acrobat.exe", "handbook.pdf - Adobe Acrobat", rect=Rect(30, 30, 950, 700)),
            text="Page 1 of 2: Student Handbook Introduction",
            nodes=list(pdf_p1),
            page=1,
            pages={
                1: ("Page 1 of 2: Student Handbook Introduction", pdf_p1),
                2: ("Page 2 of 2: Late submission penalty is 10% per calendar day. Appeals go to the programme leader.", pdf_p2),
            },
            point_map=[
                (Rect(70, 110, 820, 280), RawDesktopNode("text", "Page 1 canvas diagram", "pdf_canvas")),
                (Rect(10, 10, 60, 40), RawDesktopNode("edit", "Password", "pdf_pw", is_password=True)),
            ],
        )

        self.windows["win_legacy_pdf"] = MockWindowState(
            info=WindowInfo("win_legacy_pdf", "sumatrapdf.exe", "legacy_notes.pdf - SumatraPDF", rect=Rect(60, 60, 920, 680)),
            text="Legacy MSAA text: Lab safety quiz opens 12 Jan 2027.",
            nodes=[
                RawDesktopNode("listitem", "Lab safety quiz opens 12 Jan 2027.", "msaa_1", Rect(80, 120, 640, 150), source="msaa"),
                RawDesktopNode("button", "Next Page", "msaa_next", Rect(320, 60, 410, 90), source="msaa"),
            ],
            backend="msaa",
        )

        self.windows["win_word"] = MockWindowState(
            info=WindowInfo("win_word", "winword.exe", "exchange_form_FILLED.docx - Word", rect=Rect(40, 40, 1000, 720)),
            text="Exchange Application Form Preview\nName: Alex Chan (filled)\nStudent ID: 24001234D (filled)\nEmergency Contact: (blank)",
            nodes=[
                RawDesktopNode("text", "Name: Alex Chan (filled)", "w_name", Rect(80, 140, 500, 170)),
                RawDesktopNode("text", "Student ID: 24001234D (filled)", "w_sid", Rect(80, 180, 500, 210)),
                RawDesktopNode("edit", "Emergency Contact", "w_emerg", Rect(80, 220, 500, 250), supports_background=not stubborn_word),
                RawDesktopNode("button", "Save", "w_save", Rect(80, 60, 140, 90), supports_background=not stubborn_word),
                RawDesktopNode("button", "Run Macro", "w_macro", Rect(200, 60, 290, 90)),
            ],
            refuses_background=stubborn_word,
        )

        if include_settings:
            self.windows["win_settings"] = MockWindowState(
                info=WindowInfo("win_settings", "systemsettings.exe", "Windows Settings", rect=Rect(100, 100, 900, 700)),
                text="System Settings",
                nodes=[RawDesktopNode("button", "Network & internet", "s_net", Rect(120, 150, 320, 185))],
            )

    def list_windows(self) -> list[WindowInfo]:
        return [w.info for w in self.windows.values()]

    def observe_window(self, window_id: str) -> RawDesktopTree:
        w = self.windows[window_id]
        return RawDesktopTree(window=w.info, text=w.text, nodes=tuple(w.nodes), backend=w.backend)

    def capture_window_png(self, window_id: str) -> bytes:
        _ = self.windows[window_id]
        return _TINY_PNG

    def element_at_point(self, window_id: str, x: int, y: int) -> RawDesktopNode | None:
        w = self.windows[window_id]
        for rect, node in w.point_map:
            if rect.left <= x <= rect.right and rect.top <= y <= rect.bottom:
                return node
        for node in w.nodes:
            if node.rect and node.rect.left <= x <= node.rect.right and node.rect.top <= y <= node.rect.bottom:
                return node
        return None

    def _apply_invoke(self, w: MockWindowState, label: str, automation_id: str) -> None:
        if w.pages:
            if automation_id == "btn_next_page" or "next" in label.lower():
                nxt = min(max(w.pages), w.page + 1)
                w.page = nxt
                w.text, page_nodes = w.pages[nxt]
                w.nodes = list(page_nodes)
            elif automation_id == "btn_prev_page" or "prev" in label.lower():
                prv = max(min(w.pages), w.page - 1)
                w.page = prv
                w.text, page_nodes = w.pages[prv]
                w.nodes = list(page_nodes)
        elif automation_id == "w_save" or label.lower() == "save":
            w.text = w.text + "\n[Saved]"
        self.mutations.append({"window_id": w.info.window_id, "action": "invoke", "label": label})

    def post_click(self, *_a: Any) -> bool:
        return False

    post_text = post_click

    def invoke_background(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        w = self.windows[window_id]
        self.background_calls.append({"window_id": window_id, "action": "invoke", "label": label})
        if w.refuses_background:
            return False
        self._apply_invoke(w, label, automation_id)
        return True

    def set_value_background(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        w = self.windows[window_id]
        self.background_calls.append({"window_id": window_id, "action": "fill", "label": label})
        if w.refuses_background:
            return False
        w.text = w.text.replace("(blank)", f"{text} (filled)")
        self.mutations.append({"window_id": window_id, "action": "fill", "label": label, "value_len": len(text)})
        return True

    def add_text_background(self, *a: Any) -> bool:
        return self.set_value_background(*a)

    def select_background(self, window_id: str, node_index: int, automation_id: str, label: str, option: str) -> bool:
        w = self.windows[window_id]
        self.background_calls.append({"window_id": window_id, "action": "select", "label": label})
        if w.refuses_background:
            return False
        self.mutations.append({"window_id": window_id, "action": "select", "label": label, "option": option})
        return True

    def scroll_background(self, window_id: str, direction: str) -> bool:
        w = self.windows[window_id]
        self.background_calls.append({"window_id": window_id, "action": "scroll", "direction": direction})
        if w.refuses_background:
            return False
        if w.pages and direction == "down" and w.page < max(w.pages):
            w.page += 1
            w.text, page_nodes = w.pages[w.page]
            w.nodes = list(page_nodes)
        elif w.pages and direction == "up" and w.page > min(w.pages):
            w.page -= 1
            w.text, page_nodes = w.pages[w.page]
            w.nodes = list(page_nodes)
        return True

    def send_key_background(self, window_id: str, key: str) -> bool:
        w = self.windows[window_id]
        self.background_calls.append({"window_id": window_id, "action": "key", "key": key})
        if w.refuses_background:
            return False
        self.mutations.append({"window_id": window_id, "action": "key", "key": key})
        return True

    def invoke_foreground(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool:
        w = self.windows[window_id]
        self.foreground_calls.append({"window_id": window_id, "action": "invoke", "label": label})
        self.foreground_window = window_id
        self._apply_invoke(w, label, automation_id)
        return True

    def set_value_foreground(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool:
        w = self.windows[window_id]
        self.foreground_calls.append({"window_id": window_id, "action": "fill", "label": label})
        self.foreground_window = window_id
        w.text = w.text.replace("(blank)", f"{text} (filled)")
        self.mutations.append({"window_id": window_id, "action": "fill_fg", "label": label, "value_len": len(text)})
        return True

    def send_key_foreground(self, window_id: str, key: str) -> bool:
        self.foreground_calls.append({"window_id": window_id, "action": "key", "key": key})
        self.foreground_window = window_id
        self.mutations.append({"window_id": window_id, "action": "key_fg", "key": key})
        return True

    def scroll_foreground(self, window_id: str, direction: str) -> bool:
        self.foreground_calls.append({"window_id": window_id, "action": "scroll", "direction": direction})
        return self.scroll_background(window_id, direction)

    def open_app(self, name: str) -> str:
        raise DesktopError(f"I can't find an app called '{name}' in the Start menu.")

    def settle(self, window_id: str) -> None:
        return None

    def owner_approved(self) -> None:
        return None

    def foreground_window_id(self) -> str | None:
        return self.foreground_window

    def cursor_position(self) -> tuple[int, int]:
        return self.cursor_pos
