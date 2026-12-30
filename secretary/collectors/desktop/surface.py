"""Safe desktop accessibility surface enforcing allowlists, background-first input, and snapshot binding.

Ideas borrowed from Cua Driver and Freefall (docs/AGENT_LOOP_DESIGN.md §9.7):
- Background input by default; refuses silently taking focus or moving the real mouse.
- Tracks focus and cursor disturbances before and after every background action.
- Checks what changed after each action.
- Enforces snapshot_hash matching, T3 hard-blocks, T2 approval requirements, and Explorer notes_dir scoping.
"""
from __future__ import annotations

import contextlib
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from secretary.collectors import pointer
from secretary.collectors.desktop.policy import (
    ALLOWED_APP_IDS,
    CAPTION_BUTTONS,
    SENDS_RE,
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
    looks_like_a_box,
    names_app,
    parse_allowed_apps,
    words_about_the_task,
    only_opens,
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
    value: str = ""  # what stands in a text box; empty for a password box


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
    def add_text_background(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool: ...
    def select_background(self, window_id: str, node_index: int, automation_id: str, label: str, option: str) -> bool: ...
    def scroll_background(self, window_id: str, direction: str) -> bool: ...
    def send_key_background(self, window_id: str, key: str) -> bool: ...
    def post_click(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool: ...
    def post_text(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool: ...
    def invoke_foreground(self, window_id: str, node_index: int, automation_id: str, label: str) -> bool: ...
    def set_value_foreground(self, window_id: str, node_index: int, automation_id: str, label: str, text: str) -> bool: ...
    def send_key_foreground(self, window_id: str, key: str) -> bool: ...
    def scroll_foreground(self, window_id: str, direction: str) -> bool: ...
    def open_app(self, name: str) -> str: ...
    def settle(self, window_id: str) -> None: ...
    def owner_approved(self) -> None: ...
    def foreground_window_id(self) -> str | None: ...
    def cursor_position(self) -> tuple[int, int]: ...


NOT_PRESSED = ("text", "pane", "document", "menubar", "scrollbar", "header")
PICTURE = "picture"  # `source_backend` of a window whose words were read from its picture
MAX_NUMBER = 200  # schemas.ClickArgs and the others take no higher one
_MAX_CONTROLS = {PICTURE: 200, "uia": 600}  # a chat app lists every old chat with its own buttons


def _still_shown(seen: DesktopObservation, live: DesktopObservation, control_n: int) -> bool:
    """A window read from its picture never reads exactly the same twice (a caret, one letter). A step still means what it
    meant when its button is at the same place with the same name. A step that needed a card, and a key press, also need
    the rest of the window to be mostly unchanged, because the owner approved what was on the screen."""
    ctrl = next((c for c in seen.controls if c.n == control_n), None)
    if control_n and (ctrl is None or ctrl.rect is None):
        return False
    if ctrl is not None:
        x, y = ctrl.rect.center  # type: ignore[union-attr]
        if not any(c.label == ctrl.label and c.rect and abs(c.rect.center[0] - x) <= 10 and abs(c.rect.center[1] - y) <= 10
                   for c in live.controls):
            return False
        if ctrl.tier == "T0":
            return True
    before = {c.label for c in seen.controls}
    return len(before & {c.label for c in live.controls}) >= 0.8 * len(before)


def verify_control_target(
    seen: DesktopObservation,
    live: DesktopObservation,
    control_n: int,
    *,
    expected_label: str = "",
    active_window_id: str | None = None,
    require_focus: bool = False,
) -> tuple[bool, str]:
    """Verify both window focus and `(index, name)` identity before acting on a control (U1.2).

    Returns `(True, "ok")` when the target control is still present with matching label and focus,
    else `(False, reason)` where reason is `"focus_shifted"`, `"missing_control"`, or `"control_mismatch"`.
    """
    if require_focus and active_window_id is not None and str(active_window_id) != str(seen.window_id):
        return False, "focus_shifted"
    seen_ctrl = next((c for c in seen.controls if c.n == control_n), None)
    live_ctrl = next((c for c in live.controls if c.n == control_n), None)
    if seen_ctrl is None or live_ctrl is None:
        return False, "missing_control"

    def _norm(s: str) -> str:
        return " ".join((s or "").split()).casefold()

    seen_lbl = _norm(seen_ctrl.label)
    live_lbl = _norm(live_ctrl.label)
    if seen_lbl and live_lbl != seen_lbl:
        return False, "control_mismatch"
    if expected_label and live_lbl != _norm(expected_label):
        return False, "control_mismatch"
    if seen.source_backend == PICTURE and not _still_shown(seen, live, control_n):
        return False, "control_mismatch"
    return True, "ok"


def _under_headings(nodes: Iterable[RawDesktopNode]) -> str:
    """A grid of three or more columns and lines, such as a week: what stands under each heading. Read line by line, the names and
    the days come apart. Only cells that stand exactly below each other count."""
    lines: list[list[RawDesktopNode]] = []
    for node in sorted((n for n in nodes if n.source == PICTURE and n.rect), key=lambda n: (n.rect.top, n.rect.left)):  # type: ignore[union-attr]
        if lines and abs(lines[-1][0].rect.top - node.rect.top) <= 8:  # type: ignore[union-attr]
            lines[-1].append(node)
        else:
            lines.append([node])
    best: list[list[RawDesktopNode]] = []
    grid: list[list[RawDesktopNode]] = []
    for line in lines:
        same = bool(grid) and len(line) == len(grid[0]) and all(
            abs(a.rect.left - b.rect.left) <= 12 for a, b in zip(sorted(line, key=lambda n: n.rect.left), grid[0], strict=True))  # type: ignore[union-attr]
        line = sorted(line, key=lambda n: n.rect.left)  # type: ignore[union-attr]
        grid = [*grid, line] if same else [line]
        if len(grid) > len(best):
            best = grid
    if len(best) < 3 or len(best[0]) < 3:
        return ""
    return "\nUnder each heading: " + "; ".join(
        f"{col[0].label}: {', '.join(n.label for n in col[1:])}" for col in zip(*best, strict=True))


def _by_columns(nodes: Iterable[RawDesktopNode]) -> str:
    """The words of a drawn window as a person reads them: the list at the side first, then what is open beside it."""
    nodes = list(nodes)
    columns: list[list[RawDesktopNode]] = []
    last = 0
    for node in sorted((n for n in nodes if n.source == PICTURE and n.rect), key=lambda n: n.rect.left):  # type: ignore[union-attr]
        left = node.rect.left  # type: ignore[union-attr]
        if not columns or left - last > 150:
            columns.append([])
        columns[-1].append(node)
        last = left
    rows: list[str] = []
    table: list[list[RawDesktopNode]] = []  # lines of the columns that belong together, as in a table
    for col in [*columns, None]:
        lines = [[n] for n in sorted(col, key=lambda n: n.rect.top)] if col is not None else []  # type: ignore[union-attr]
        beside = [(line, mate) for line in lines for mate in table if abs(mate[0].rect.top - line[0].rect.top) <= 8]  # type: ignore[union-attr]
        if len(beside) >= 3 and len(beside) >= 0.6 * len(lines):  # same heights as the column before: one table, read by line
            for line, mate in beside:
                mate.extend(line)
            table = sorted([*table, *(ln for ln in lines if not any(ln is b[0] for b in beside))],
                           key=lambda ln: ln[0].rect.top)  # type: ignore[union-attr]
            continue
        if table:
            rows.append(" / ".join(", ".join(n.label for n in ln) for ln in table))
        table = lines
    return "\n".join(f"Part {i} from the left: {r}" for i, r in enumerate(rows, 1)) + _under_headings(nodes) if len(rows) > 1 else "".join(rows) + _under_headings(nodes)


OWNER_PAUSE_S = 3.0  # he stopped typing or clicking for this long
OWNER_WAIT_S = 25.0


SETTLE_S = 0.8  # the longest wait for a page that keeps changing after a press


def _numbers(nodes: Any) -> dict[int, int]:
    """A step takes numbers up to 200. A long chat lists more than that before its text box, so there what can be used comes
    first in the counting: boxes, then buttons and links, then the rest. A short window keeps its own order ({})."""
    if len(nodes) <= MAX_NUMBER:
        return {}
    first = {"edit": 0, "combobox": 0, "text": 3, "pane": 3, "document": 3, "image": 3}
    repeats = Counter(n.label for n in nodes if n.control_type == "button")

    def priority(i: int) -> int:
        node = nodes[i]
        if node.control_type == "button":
            if SENDS_RE.search(node.label):
                return 0
            if repeats[node.label] > 3:
                return 2
        return first.get(node.control_type, 1)

    order = sorted(range(len(nodes)), key=priority)
    return {i + 1: n for n, i in enumerate(order, 1)}


def _out_of_view(nodes: tuple[RawDesktopNode, ...], window: Rect | None) -> frozenset[int]:
    """Which controls are not on the screen: scrolled away, or without a place."""
    if window is None:
        return frozenset()
    return frozenset(i for i, n in enumerate(nodes) if n.rect is None or n.rect.width <= 0 or n.rect.height <= 0
                     or n.rect.bottom <= window.top or n.rect.top >= window.bottom
                     or n.rect.right <= window.left or n.rect.left >= window.right)


class SafeDesktopSurface:
    """Policy-enforcing wrapper around any DesktopBackend (Win32 UIA/MSAA or offline mock)."""

    def __init__(
        self,
        backend: DesktopBackend,
        *,
        allowed_apps: Iterable[str] | str = ALLOWED_APP_IDS,
        notes_dir: Path | str | None = None,
        extra_danger: Iterable[str] = (),
        owner_request: str = "",
    ) -> None:
        self.backend = backend
        self.owner_words = words_about_the_task(owner_request)
        self.task_apps: tuple[str, ...] = ()  # chosen from his allowed apps for his request (agent_loop/app_choice.py)
        self.mouse_ok = False  # the owner said yes to his real mouse and keyboard for this task
        self.typed_texts: list[str] = []  # what this task put into boxes: there a box shows the text, not its grey words
        self.allowed_apps: tuple[str, ...] = (
            parse_allowed_apps(allowed_apps) if isinstance(allowed_apps, str) else tuple(a.lower() for a in allowed_apps)
        )
        self.notes_dir = Path(notes_dir) if notes_dir else None
        self.extra_danger = tuple(extra_danger)
        self.last_obs: DesktopObservation | None = None
        self._now_at = 0  # the number of this step's control, when the window has gone on loading since it was seen
        self.pressed_in_vain: set[tuple[str, str, str, str]] = set()  # presses the app took without any effect
        self.mouse_lent = False  # Settings, "use my cursor": where the background fails, without asking first
        self._mouse_last = False
        self.focus_disturbances = 0
        self.cursor_disturbances = 0

    def _is_typed_text(self, label: str) -> bool:
        shown = " ".join(label.split())
        return len(shown) >= 4 and any(" ".join(t.split()).startswith(shown) for t in self.typed_texts)

    def may_use_front(self, app_id: str) -> bool:
        """Ordinary steps without a card, and the one question about his mouse and keyboard: only in an app the owner added
        to the list and that his request is about: he named it, or it was chosen from his own words. The four built-in apps ask before every step that comes to the front."""
        return (app_id not in ALLOWED_APP_IDS and app_id in self.allowed_apps
                and (names_app(app_id, self.owner_words) or (bool(self.owner_words) and app_id in self.task_apps)))

    def app_for_task(self) -> str:
        """The added app this task is about: the only one the owner named, or none."""
        named = [a for a in self.allowed_apps if self.may_use_front(a)]
        return named[0] if len(named) == 1 else ""

    def _window_of(self, app_id: str) -> WindowInfo | None:
        found = [w for w in self.backend.list_windows()
                 if is_process_allowed(w.process_name, title=w.title, allowed_apps=(app_id,))[1] == app_id]
        # The program with this name goes before a window that only has it in its title.
        found.sort(key=lambda w: is_process_allowed(w.process_name, allowed_apps=(app_id,))[1] != app_id)
        return found[0] if found else None

    def open_app(self, app: str) -> WindowInfo:
        """The window of an app the owner added and named, started from the Start menu when it is not open."""
        app_id = " ".join((app or "").casefold().split())
        if app_id not in self.allowed_apps or app_id in ALLOWED_APP_IDS:
            raise DesktopRefusedError(f"'{app}' is not one of the apps you let me open.")
        if not self.may_use_front(app_id):
            raise DesktopRefusedError(f"Your request is not about {app}, so I did not open it.")
        win = self._window_of(app_id)
        if win is not None:
            return win
        self.backend.quiet_start = True  # type: ignore[attr-defined]
        before = self.backend.foreground_window_id()
        to_look_at = only_opens(app_id, self.owner_words)  # "open Gemini" and no more: he wants to see it
        with contextlib.nullcontext() if to_look_at else getattr(self.backend, "front_stays", contextlib.nullcontext)():
            return self._start(app, app_id, before if not to_look_at else None)

    def _start(self, app: str, app_id: str, before: str | None) -> WindowInfo:
        self.backend.open_app(app_id)
        for n in range(100):  # up to 15 s: the first start of a big app is slow
            time.sleep(0.05 if n < 50 else 0.25)
            win = self._window_of(app_id)
            if win is not None:
                back = getattr(self.backend, "give_back_front", None)
                if back is not None and before:
                    back(win.window_id, before)
                self.backend.settle(win.window_id)
                return win
        raise DesktopError(f"{app} was started, but its window did not appear.")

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
        windows = self.backend.list_windows()
        # A title mentioning another window must never intercept a refresh by handle.
        exact = [win for win in windows if win.window_id.casefold() == target]
        if target.startswith("hwnd:") and not exact:
            raise DesktopRefusedError("The desktop window closed.")
        for win in exact or windows:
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

    def _may_take_the_mouse(self, obs: DesktopObservation, asked: bool, approved: bool) -> bool:
        """Never by itself: everything is done in the background, and the real mouse needs the owner's yes, once a task."""
        yes = (obs.front_ok and (self.mouse_ok or self.mouse_lent)) or (asked and approved)
        if yes and obs.front_ok:
            if self.mouse_lent and not self._mouse_last:
                self.backend.owner_approved()  # between steps in the background he may use his mouse: that is no "stop"
            if not getattr(self.backend, "uses_the_mouse", False):
                self.let_go()
            self.backend.uses_the_mouse = True  # type: ignore[attr-defined]
        return yes

    def _not_blocked_on_purpose(self, obs: DesktopObservation) -> None:
        """Where the real mouse would not help either, the owner hears why instead of being asked for it."""
        why = getattr(self.backend, "why_not", lambda _w: "")(obs.window_id)
        if why:
            raise DesktopRefusedError(why)

    def let_go(self) -> None:
        """The task stops or waits for the owner: every window is where they left it."""
        getattr(self.backend, "let_go", lambda: None)()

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
        if tree.backend == PICTURE:
            clean_text = _by_columns(tree.nodes) or clean_text

        out_of_view: frozenset[int] = frozenset()
        if tree.backend != PICTURE and app_id not in ALLOWED_APP_IDS and detect_injection(clean_text):
            # A chat app lists its whole old conversation, also what is scrolled far away. What reads like an instruction there
            # must not end every task: then only what is on the screen is read. On the screen, it ends the task as before.
            out_of_view = _out_of_view(tree.nodes, win.rect)
            if out_of_view:
                clean_text = "\n".join(dict.fromkeys(
                    n.label for i, n in enumerate(tree.nodes)
                    if i not in out_of_view and n.label and n.control_type in ("text", "document", "listitem")))
        raw_nodes = tree.nodes[:_MAX_CONTROLS.get(tree.backend, 100)]
        numbers = _numbers(raw_nodes)
        box_label_counts = Counter(
            " ".join((n.label or "").split()).casefold()
            for n in raw_nodes
            if (n.control_type in ("edit", "box", "combobox")
                or (n.source == PICTURE and (looks_like_a_box(n.label) or self._is_typed_text(n.label))))
            and (n.label or "").strip()
        )
        controls: list[DesktopControl] = []
        has_pw, boxes = False, ""
        for idx, node in enumerate(raw_nodes, 1):
            if idx - 1 in out_of_view:
                continue  # the others keep their numbers: a press finds its button by them
            kind = node.control_type
            if node.source == PICTURE and (looks_like_a_box(node.label) or self._is_typed_text(node.label)):
                kind = "box"
            label = node.label or ""
            if kind in ("edit", "box", "combobox") and not node.is_password and node.rect is not None:
                norm_lbl = " ".join(label.split()).casefold()
                needs_spatial = (not norm_lbl) or (box_label_counts.get(norm_lbl, 0) > 1) or (node.source == PICTURE)
                if needs_spatial:
                    nearby = self._spatial_box_label(node, raw_nodes)
                    if nearby and nearby.casefold() not in norm_lbl:
                        label = f"{nearby}: {label}" if label.strip() else nearby
            tier, block_reason = classify_desktop_control(
                app_id=app_id,
                control_type=kind,
                label=label,
                automation_id=node.automation_id,
                is_password=node.is_password,
                extra_danger=self.extra_danger,
                owner_words=self.owner_words,
            )
            if node.is_password:
                has_pw = True
            elif node.value and tier == "T0" and app_id not in ALLOWED_APP_IDS:  # never from a box the owner fills in himself
                boxes += f"\n{idx}: {node.value}"
                clean_text += f"\nIn the box '{label or 'without a name'}': {node.value}"
            controls.append(DesktopControl(
                n=numbers.get(idx, idx),
                place=idx if numbers else 0,
                control_type=kind,
                label=label[:120],
                automation_id=(node.automation_id or "")[:80],
                rect=node.rect,
                is_password=node.is_password,
                is_enabled=node.is_enabled,
                tier=tier,
                block_reason=block_reason,
                supports_background=node.supports_background,
                options=tuple(node.options[:40]),
                source=node.source or tree.backend,
                value=node.value if tier == "T0" and app_id not in ALLOWED_APP_IDS and not node.is_password else "",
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
            front_ok=self.may_use_front(app_id),
            boxes=boxes,
        )

    def _spatial_box_label(self, node: RawDesktopNode, nodes: tuple[RawDesktopNode, ...]) -> str:
        """Return the closest short text label directly above or to the left of an unlabeled/generic input box."""
        rect = node.rect
        if rect is None:
            return ""
        best_dist: float | None = None
        best_label = ""
        for cand in nodes:
            if cand is node or cand.rect is None or cand.is_password:
                continue
            if cand.source == PICTURE:
                if looks_like_a_box(cand.label) or self._is_typed_text(cand.label):
                    continue
            elif cand.control_type != "text":
                continue
            text = " ".join((cand.label or "").split()).strip(" :：")
            if not (1 <= len(text) <= 40) or len(text.split()) > 5 or text.isdigit():
                continue
            cr = cand.rect
            dist: float | None = None
            # Directly above: candidate sits above the box and overlaps or aligns horizontally
            v_gap = rect.top - (cr.top + cr.height)
            top_diff = rect.top - cr.top
            if (-6 <= v_gap <= 60 and top_diff > 0):
                h_overlap = min(cr.left + cr.width, rect.left + rect.width) - max(cr.left, rect.left)
                left_diff = abs(cr.left - rect.left)
                if h_overlap > 0 or left_diff <= 50:
                    dist = max(0, v_gap) + 0.25 * left_diff
            # Directly to the left: same row and within 180px left of the box
            if dist is None:
                cy_diff = abs(cr.center[1] - rect.center[1])
                h_gap = rect.left - (cr.left + cr.width)
                if cy_diff <= 22 and -6 <= h_gap <= 180 and cr.left < rect.left:
                    dist = max(0, h_gap) + 0.5 * cy_diff
            if dist is not None and (best_dist is None or dist < best_dist):
                best_dist = dist
                best_label = text
        return best_label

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
            return (c.n, c.control_type, c.automation_id, c.tier, c.is_password, c.is_enabled, c.value, "" if c.control_type == "text" else c.label)

        ctrl = next((c for c in live.controls if c.n == control_n), None)
        return ctrl is not None and ctrl.tier == "T0" and [key(c) for c in seen.controls] == [key(c) for c in live.controls]

    def _where_it_is_now(self, live: DesktopObservation, expected_hash: str, control_n: int) -> int:
        """The number of the same T0 control in a window that went on loading (a chat adding old messages), 0 when that is not
        sure: its name, kind and id must stand there exactly once, before and now. Anything needing a card keeps the exact check."""
        seen = self.last_obs
        if not control_n or seen is None or seen.snapshot_hash != expected_hash or (
                (seen.window_id, seen.title, seen.folder_path) != (live.window_id, live.title, live.folder_path)):
            return 0

        def key(c: DesktopControl) -> tuple:
            return (c.control_type, c.automation_id, c.tier, c.is_password, c.is_enabled, c.value, c.label)

        ctrl = next((c for c in seen.controls if c.n == control_n), None)
        if ctrl is None or ctrl.tier != "T0" or not ctrl.label or sum(key(c) == key(ctrl) for c in seen.controls) != 1:
            return 0
        now = [c.n for c in live.controls if key(c) == key(ctrl)]
        return now[0] if len(now) == 1 else 0

    def _wait_for_the_owner(self, window_id: str) -> None:
        """The owner is typing or clicking in this very window: the step waits until he pauses or goes elsewhere."""
        idle = getattr(self.backend, "owner_idle_s", None)
        if idle is None or self.mouse_ok:  # with his mouse lent out, `OwnerWatch` stops the task instead
            return
        end = time.monotonic() + OWNER_WAIT_S
        while self.backend.foreground_window_id() == window_id and idle() < OWNER_PAUSE_S:
            if time.monotonic() > end:
                raise DesktopError("The owner is using this window himself right now, so nothing was done in it. "
                                   "Say so and finish; he can ask again later.")
            time.sleep(0.2)

    def _require_fresh(self, window_id: str, expected_hash: str, *, control_n: int = 0) -> DesktopObservation:
        self._wait_for_the_owner(window_id)
        self._now_at = control_n
        tree = self.backend.observe_window(window_id)
        live = self._build_observation(tree)
        seen = self.last_obs
        if (live.source_backend == PICTURE and seen is not None and seen.snapshot_hash == expected_hash
                and seen.window_id == live.window_id and _still_shown(seen, live, control_n)):
            return seen  # the numbers of this step belong to what was shown before
        if live.snapshot_hash != expected_hash and not self._same_harmless_control(live, expected_hash, control_n):
            if there := self._where_it_is_now(live, expected_hash, control_n):
                self._now_at = there
                return live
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
        self._mouse_last = used_foreground
        if used_foreground:
            self.backend.settle(window_id)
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
        if not used_foreground and before_obs.front_ok:
            for _ in range(7):  # the app draws the result a moment later
                if after_obs.snapshot_hash != before_obs.snapshot_hash:
                    break
                time.sleep(0.05)
                after_obs = self._build_observation(self.backend.observe_window(window_id))
            end = time.monotonic() + SETTLE_S
            while after_obs.source_backend != PICTURE and after_obs.snapshot_hash != before_obs.snapshot_hash and time.monotonic() < end:
                time.sleep(0.05)  # and often in parts: a half-drawn page has none of its buttons yet
                shown, after_obs = after_obs, self._build_observation(self.backend.observe_window(window_id))
                if shown.snapshot_hash == after_obs.snapshot_hash and len(shown.controls) == len(after_obs.controls):
                    break
        self.last_obs = after_obs
        changed = after_obs.snapshot_hash != before_obs.snapshot_hash
        summary = (
            f"Changed ({before_obs.title[:40]} -> {after_obs.title[:40]})"
            if changed
            else "No visible control/text change."
        )
        if after_obs.source_backend == PICTURE:
            before = {c.label for c in before_obs.controls}
            new = [c.label for c in after_obs.controls if c.label not in before][:8]
            changed = bool(new) or len(after_obs.controls) != len(before_obs.controls)
            summary = f"New on the screen: {' | '.join(new)}" if new else "Nothing new is shown."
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

    def control_at(self, obs: DesktopObservation, x: int, y: int) -> DesktopControl | None:
        """The listed button at a place of the window's picture (0..1000 each way): the smallest one whose own place holds it. It
        never asks Windows what lies on top there, because the owner may have another window in front."""
        win = self.resolve_window(obs.window_id).rect
        if win is None:
            return None
        px, py = win.left + win.width * x / 1000, win.top + win.height * y / 1000

        def holding(slack: int) -> list[DesktopControl]:
            return [c for c in obs.controls if c.rect is not None and c.rect.width > 0 and c.is_enabled and c.control_type not in NOT_PRESSED
                    and c.label.strip().casefold() not in CAPTION_BUTTONS
                    and c.rect.left - slack <= px < c.rect.right + slack and c.rect.top - slack <= py < c.rect.bottom + slack]

        found = holding(0) or holding(6)
        return min(found, key=lambda c: c.rect.width * c.rect.height) if found else None  # type: ignore[union-attr]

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
        ctrl = self._require_control(obs, self._now_at)
        self._assert_tier(ctrl, approved=approved)
        pointer.at_control(obs.window_id, ctrl)

        before_fg = self.backend.foreground_window_id()
        before_cursor = self.backend.cursor_position()
        idx = ctrl.index
        used_fg = False
        if approved:
            self.backend.owner_approved()

        def by_name() -> bool:
            return ctrl.supports_background and self.backend.invoke_background(obs.window_id, idx, ctrl.automation_id, ctrl.label)

        def by_click() -> bool:
            return self.backend.post_click(obs.window_id, idx, ctrl.automation_id, ctrl.label)

        this = (obs.window_id, ctrl.label, ctrl.automation_id, obs.snapshot_hash)
        shows = ctrl.tier == "T0" and ctrl.control_type not in ("checkbox", "radiobutton")
        web = False
        ways = [by_name]
        if obs.front_ok and approved and (allow_foreground or self.mouse_ok):
            ways = []  # the yes was for the owner's own cursor: one press, the one that works
        elif obs.front_ok and not self.mouse_ok:
            # Web apps often answer "pressed" to a press by name while their window is not the active one, and open nothing. What
            # needs a card is pressed by name first: the name cannot move away under the click.
            web = getattr(self.backend, "is_web", lambda _w: False)(obs.window_id)
            click_first = (web and ctrl.tier == "T0") or this in self.pressed_in_vain
            ways = [by_click, by_name] if click_first else [by_name, by_click]
        look = getattr(self.backend, "look_of", lambda _w: None)
        looked, ok_bg, last = look(obs.window_id) if len(ways) > 1 or (ways and self.mouse_ok) else None, False, None
        for i, way in enumerate(ways):
            try:
                ok_bg = way()
            except BackgroundInputRefusedError:  # not in view, or something lies over it
                if last is None and i == len(ways) - 1:
                    raise
                ok_bg = False
            if not ok_bg:
                continue
            last = self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=False)
            if last.changed:
                return last
            # The app said yes and nothing is different. Showing something may be tried the other way at once; what needs a card
            # may have worked unseen, so it is tried the other way only after a new card.
            self.pressed_in_vain.add(this)
            if way is by_click and web:  # Chromium received the click even when an occluded window did not repaint
                return last
            if not shows or looked is None or look(obs.window_id) != looked:
                return last
        if last is not None and not (self.mouse_ok and shows):
            return last
        if not ok_bg or last is not None:
            self._not_blocked_on_purpose(obs)
            if not self._may_take_the_mouse(obs, allow_foreground, approved):
                raise BackgroundInputRefusedError(
                    f"{obs.title or obs.app_id} refused background input for '{ctrl.label}'. "
                    "Ask before bringing it to the front."
                )
            used_fg = True
            self.pressed_in_vain.discard(this)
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
        add: bool = False,
    ) -> DesktopActionResult:
        """Set text in a desktop input box without ever pressing Enter. `add`: below what stands there, which stays."""
        obs = self._require_fresh(window_id, expected_hash, control_n=control_n)
        ctrl = self._require_control(obs, self._now_at)
        self._assert_tier(ctrl, approved=approved)
        pointer.at_control(obs.window_id, ctrl)

        before_fg = self.backend.foreground_window_id()
        before_cursor = self.backend.cursor_position()
        idx = ctrl.index
        val = (text or "")[:20_000]
        used_fg = False
        if approved:
            self.backend.owner_approved()

        put = self.backend.add_text_background if add else self.backend.set_value_background
        ok_bg = ctrl.supports_background and put(obs.window_id, idx, ctrl.automation_id, ctrl.label, val)
        if ok_bg and obs.front_ok and not self.mouse_ok and val.strip() and obs.source_backend != PICTURE and not ctrl.is_password:
            res = self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=False)
            if self._fill_landed(obs, self.last_obs, ctrl, val, res.changed):
                return res
            # Silent drop: ValuePattern reported ok, but the box value did not update. Try post_text before returning.
            if (add or not (ctrl.value or "").strip()) and self.backend.post_text(
                obs.window_id, idx, ctrl.automation_id, ctrl.label, val
            ):
                return self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=False)
            return res
        if not ok_bg and obs.front_ok and not self.mouse_ok:
            ok_bg = self.backend.post_text(obs.window_id, idx, ctrl.automation_id, ctrl.label, val)
        if not ok_bg:
            self._not_blocked_on_purpose(obs)
            if not self._may_take_the_mouse(obs, allow_foreground, approved):
                raise BackgroundInputRefusedError(
                    f"{obs.title or obs.app_id} refused background typing for '{ctrl.label}'. "
                    "Ask before bringing it to the front."
                )
            used_fg = True
            self.backend.set_value_foreground(obs.window_id, idx, ctrl.automation_id, ctrl.label, val)
        return self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=used_fg)

    @staticmethod
    def _fill_landed(
        before_obs: DesktopObservation,
        after_obs: DesktopObservation | None,
        ctrl: DesktopControl,
        val: str,
        changed: bool,
    ) -> bool:
        """Zero-LLM read-back: True unless the target box visibly kept its old value and never received `val`."""
        if after_obs is None:
            return True
        needle = " ".join(val.split())[:80].casefold()
        if not needle:
            return True
        if needle in " ".join((after_obs.text or "").split()).casefold():
            return True
        matches = [
            c for c in after_obs.controls
            if c.control_type == ctrl.control_type
            and (
                (ctrl.automation_id and c.automation_id == ctrl.automation_id)
                or (not ctrl.automation_id and ctrl.label and c.label == ctrl.label)
            )
        ]
        if len(matches) != 1:
            matches = [c for c in after_obs.controls if c.index == ctrl.index and c.control_type == ctrl.control_type]
        if len(matches) == 1:
            after_val = " ".join((matches[0].value or "").split()).casefold()
            before_val = " ".join((ctrl.value or "").split()).casefold()
            if needle in after_val:
                return True
            if after_val != before_val:
                return True
            return False
        return changed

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
        pointer.at_control(obs.window_id, ctrl)

        before_fg = self.backend.foreground_window_id()
        before_cursor = self.backend.cursor_position()
        ok_bg = ctrl.supports_background and self.backend.select_background(
            obs.window_id, ctrl.index, ctrl.automation_id, ctrl.label, option
        )
        if not ok_bg:
            raise BackgroundInputRefusedError(
                f"{obs.title or obs.app_id} refused background selection for '{ctrl.label}'."
            )
        return self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=False)

    def scroll(self, window_id: str, direction: str) -> DesktopActionResult:
        self._wait_for_the_owner(window_id)
        obs = self.observe(window_id)
        before_fg = self.backend.foreground_window_id()
        before_cursor = self.backend.cursor_position()
        d = "up" if direction == "up" else "down"
        if obs.front_ok and self.mouse_ok:
            self.backend.scroll_foreground(obs.window_id, d)
            return self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=True)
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
        if approved:
            self.backend.owner_approved()
        ok_bg = False
        send = [c for c in obs.controls if c.control_type == "button" and c.is_enabled and SENDS_RE.search(c.label)]
        if obs.front_ok and approved and len(send) == 1 and key.strip().casefold() in ("enter", "return", "ctrl+enter"):
            # The same thing, and a button can be pressed without the keyboard.
            ok_bg = self.backend.invoke_background(obs.window_id, send[0].index, send[0].automation_id, send[0].label)
        ok_bg = ok_bg or self.backend.send_key_background(obs.window_id, key)
        if not ok_bg:
            self._not_blocked_on_purpose(obs)
            if not self._may_take_the_mouse(obs, allow_foreground, approved):
                raise BackgroundInputRefusedError(
                    f"{obs.title or obs.app_id} refused background key '{key}'. Ask before bringing it to the front."
                )
            used_fg = True
            self.backend.send_key_foreground(obs.window_id, key)
        return self._measure_after(obs.window_id, obs, before_fg, before_cursor, used_foreground=used_fg)
