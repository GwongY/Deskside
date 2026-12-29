"""A button that only opens a blank post or message runs without a card while every text box is empty (Bosco's call: "Create
post" asking was a false alarm). Once something is written, or for the button that publishes, it asks as before."""
from __future__ import annotations

import pytest

from secretary.agent_loop.auto_yes import basic_step
from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.agent_loop.schemas import ClickArgs
from secretary.collectors.desktop.policy import DesktopControl, DesktopObservation


def _press(label: str, *, boxes: str = "", typed: tuple[str, ...] = (), value: str = "") -> bool:
    obs = DesktopObservation(window_id="w", app_id="corner", process_name="corner.exe", title="Corner", folder_path="", text="", front_ok=True,
                             boxes=boxes, controls=(DesktopControl(n=1, control_type="button", label=label, tier="T2"),
                                                    DesktopControl(n=2, control_type="edit", label="Headline", tier="T0", value=value)))
    sess = ComputerUseSession(last_desktop_obs=obs, desktop_typed=list(typed))
    return basic_step(ClickArgs(n=1, target="desktop", snapshot_hash=obs.snapshot_hash), sess, "write a post about noodles, don't publish")


@pytest.mark.parametrize("label", ["Create post", "New post", "+ New message", "Compose mail", "create a post"])
def test_opening_a_blank_one_needs_no_card(label):
    assert _press(label)


@pytest.mark.parametrize("label", ["Post", "Publish", "Publish post", "Post notice", "Send message", "Create and send",
                                   "Create post and share", "New order"])
def test_publishing_and_the_rest_still_ask(label):
    assert not _press(label)


@pytest.mark.parametrize("filled", [{"boxes": "\n2: Lost cat"}, {"typed": ("Lost cat",)}, {"value": "Lost cat"}])
def test_once_something_is_written_it_asks(filled):
    assert not _press("Create post", **filled)
