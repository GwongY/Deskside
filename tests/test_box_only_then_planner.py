"""Words put in a box are not yet added to a list: with a button beside the box and no Send button, the planner takes the next
step instead of code finishing with "not sent". With a Send button, or nothing to press, it stops as before."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.agent_loop.runner import _send_it_now
from secretary.collectors.desktop.policy import DesktopControl, DesktopObservation


def _after_typing(*buttons: str):
    controls = [DesktopControl(n=1, control_type="edit", label="New task", tier="T0")]
    controls += [DesktopControl(n=i + 2, control_type="button", label=b, tier="T0") for i, b in enumerate(buttons)]
    obs = DesktopObservation(window_id="w", app_id="ticklist", process_name="ticklist.exe", title="Ticklist", folder_path="", text="",
                             front_ok=True, controls=tuple(controls))
    sess = ComputerUseSession(last_desktop_obs=obs, desktop_typed=["buy milk"], only_his_words=True, wish="wait")
    state = SimpleNamespace(session=sess, app="ticklist", owner_request='add "buy milk" to my Ticklist',
                            ledger=SimpleNamespace(entries=[SimpleNamespace(tool="type", status="ok")]))
    return _send_it_now(state, SimpleNamespace(llm=None))


def test_a_button_beside_the_box_goes_to_the_planner():
    assert _after_typing("Add", "Delete all") is None


@pytest.mark.parametrize("buttons", [(), ("Send",), ("Attach", "Send")])
def test_nothing_to_press_or_a_send_button_still_stops_there(buttons):
    call = _after_typing(*buttons)
    assert call is not None and call.tool == "finish" and "not sent" in call.args["answer"]


def test_after_the_button_it_does_not_say_sent():
    sess = ComputerUseSession(only_his_words=True, wish="wait", texts_sent=["buy milk"])
    state = SimpleNamespace(session=sess, app="ticklist", owner_request='add "buy milk" to my Ticklist', ledger=SimpleNamespace(entries=[]))
    said = _send_it_now(state, SimpleNamespace(llm=None)).args["answer"]
    assert "buy milk" in said and "Sent" not in said
