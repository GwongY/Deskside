"""Tells the drawn cursor (voice/cursor.py) where the AI is about to act. It is only a picture: nobody waits for it, nothing
is read back, and without a listener these calls do nothing."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)
_listener: Callable[[int, int, str, str], None] | None = None


def listen(show: Callable[[int, int, str, str], None] | None) -> None:
    """`show(x, y, window_id, page_title)`: a place on the screen, or in the page of the browser window with that title."""
    global _listener  # noqa: PLW0603 - one screen, one cursor
    _listener = show


def wanted() -> bool:
    return _listener is not None


def at(x: float, y: float, *, window_id: str = "", page_title: str = "") -> None:
    show = _listener
    if show is not None and (window_id or page_title):
        try:
            show(int(x), int(y), window_id, page_title)
        except Exception:  # noqa: BLE001 - a picture must never stop a step
            log.debug("cursor picture failed", exc_info=True)


def at_control(window_id: str, ctrl: Any) -> None:
    """A button or box of a Windows app."""
    rect = getattr(ctrl, "rect", None)
    if _listener is not None and rect is not None and rect.width > 0 and rect.height > 0:
        at(*rect.center, window_id=window_id)


def on_page(page: Any, locate: Callable[[], Any]) -> None:
    """A link, button or box of a web page, when that tab is the one shown."""
    if _listener is None:
        return
    try:
        state, ratio, title = page.evaluate("() => [document.visibilityState, devicePixelRatio, document.title]")
        if state != "visible" or not title:
            return
        box = locate().bounding_box(timeout=150)
    except Exception:  # noqa: BLE001
        return
    if box:
        at((box["x"] + box["width"] / 2) * ratio, (box["y"] + box["height"] / 2) * ratio, page_title=str(title))
