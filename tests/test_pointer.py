"""The AI's drawn cursor: it is told places and never holds up or changes a step."""
from __future__ import annotations

from types import SimpleNamespace

from secretary.collectors import pointer
from secretary.collectors.desktop.policy import Rect
from secretary.voice import cursor


def test_it_hears_places_and_a_failure_is_ignored():
    seen, button = [], SimpleNamespace(rect=Rect(10, 20, 30, 60))
    pointer.at_control("hwnd:5", button)
    assert not pointer.wanted()
    try:
        pointer.listen(lambda *a: seen.append(a))
        pointer.at_control("hwnd:5", button)
        pointer.at_control("hwnd:5", SimpleNamespace(rect=None))
        page = SimpleNamespace(evaluate=lambda _js: ["visible", 1.5, "Library"])
        spot = SimpleNamespace(bounding_box=lambda timeout: {"x": 100, "y": 10, "width": 20, "height": 10})
        pointer.on_page(page, lambda: spot)
        page.evaluate = lambda _js: ["hidden", 1.5, "Library"]
        pointer.on_page(page, lambda: 1 / 0)
        assert seen == [(20, 40, "hwnd:5", ""), (165, 22, "", "Library")]
        pointer.listen(lambda *a: 1 / 0)
        pointer.at_control("hwnd:5", button)
    finally:
        pointer.listen(None)


def test_the_picture_is_see_through_around_the_arrow():
    w, h, px = cursor.picture(1.0)
    assert len(px) == w * h * 4 and px[3] == 0  # the corner
    tip = ((cursor._HOT + 6) * w + cursor._HOT + 4) * 4
    assert px[tip + 3] == 255
    assert cursor.picture(1.0, 0.5)[2] != px
