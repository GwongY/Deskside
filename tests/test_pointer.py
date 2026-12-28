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


def test_the_tail_swings_to_the_side_it_comes_from_and_back():
    import math

    for vx, vy in ((3000, 0), (0, 3000), (-3000, 0), (0, -3000)):
        lean = cursor.Lean()
        for _ in range(60):
            lean.step(1 / 120, vx, vy)
        tail = (math.cos(cursor._TAIL + lean.angle), math.sin(cursor._TAIL + lean.angle))
        assert tail[0] * vx + tail[1] * vy < -0.95 * 3000  # straight behind the movement
        most = abs(lean.angle)
        for _ in range(90):
            lean.step(1 / 120, 0, 0)
            assert abs(lean.angle) <= most * 1.1
        assert lean.still and lean.angle == 0


def test_a_slow_move_hardly_leans_and_a_slow_frame_does_no_harm():
    slow, late = cursor.Lean(), cursor.Lean()
    for _ in range(60):
        slow.step(1 / 60, 80, 0)
    assert abs(slow.angle) < 0.2
    for _ in range(20):
        assert abs(late.step(3.0, 5000, 0)) < 4
    assert cursor.way(0) == 0 and cursor.way(0.5) == 0.5 and cursor.way(2) == 1


def test_the_parts_together_are_the_whole_cursor():
    whole, arrow, name = (cursor.picture(1.0, 0, p)[2] for p in (("ring", "arrow", "name"), ("arrow",), ("name",)))
    tip = ((cursor._HOT + 6) * cursor._WIDE + cursor._HOT + 4) * 4
    pill = ((cursor._HOT + 28) * cursor._WIDE + cursor._HOT + 30) * 4
    assert arrow[tip + 3] == whole[tip + 3] == 255 and name[tip + 3] == 0
    assert name[pill + 3] == whole[pill + 3] == 255 and arrow[pill + 3] == 0
