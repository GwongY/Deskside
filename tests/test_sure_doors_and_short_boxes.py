"""Code presses a button to find the place to type only when the model is sure: it once pressed "Rate now" on a pop-up.
A one-line box never gets the owner's whole request sentence."""
from __future__ import annotations

from types import SimpleNamespace

from secretary.agent_loop.app_choice import door_to_the_box
from secretary.chat import write_page
from secretary.collectors.desktop.clicked import Spot


def _door(label: str, sure: float) -> str:
    return door_to_the_box([label, "Not now"], SimpleNamespace(short_reply=lambda **_: (label, sure)))


def test_a_door_needs_a_sure_model():
    assert _door("Rate now", 0.75) == "" and _door("Accept all", 0.81) == ""
    assert _door("New chat", 0.95) == "New chat"


def test_a_one_line_box_never_gets_the_whole_request():
    ask = "a table for four, one of us can't eat nuts"
    fills = write_page.Fills(fills=[write_page.Fill(n=1, text=ask), write_page.Fill(n=2, text="4"), write_page.Fill(n=3, text=ask)])
    llm = SimpleNamespace(complete_json=lambda **k: fills if k["step"] == "write_page_text" else None)
    boxes = [Spot(1, "chrome.exe", kind="box", label=n, box_id=(1, i), large=i == 3)
             for i, n in enumerate(["Name for the booking", "Number of guests", "Anything we should know?"], 1)]
    assert write_page.write(llm, ask, boxes) == {2: "4", 3: ask}
