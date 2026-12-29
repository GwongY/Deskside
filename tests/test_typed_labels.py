"""The heading code puts before the owner's words is never typed into a box. The small model once typed
"Owner request: book a table" into a Name field."""
from __future__ import annotations

import pytest

from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.agent_loop.gate import GateContext, evaluate_call
from secretary.agent_loop.schemas import TypeArgs
from secretary.collectors.desktop.policy import DesktopControl, DesktopObservation
from secretary.config import Settings


def _type(text: str, ask: str = "book a table", front_ok: bool = True):
    obs = DesktopObservation(window_id="w", app_id="tablebook", process_name="tablebook.exe", title="Tablebook", folder_path="", text="",
                             front_ok=front_ok, controls=(DesktopControl(n=1, control_type="edit", label="Name", tier="T0"),))
    ctx = GateContext(db_path=None, settings=Settings(_env_file=None, desktop_allowed_apps="tablebook"), owner_request=ask,
                      session=ComputerUseSession(last_desktop_obs=obs))
    return evaluate_call("type", TypeArgs(n=1, text=text, target="desktop", snapshot_hash=obs.snapshot_hash), ctx)


@pytest.mark.parametrize("text", ["Owner request: book a table", "  owner request: book a table\n2025-06-15",
                                  "The owner's newest message, and the one to answer now: book a table"])
@pytest.mark.parametrize("front_ok", [True, False])
def test_our_own_heading_is_never_typed(text, front_ok):
    verdict = _type(text, front_ok=front_ok)
    assert verdict.decision == "block" and verdict.stale_snapshot, verdict  # the planner tries again, no card for the owner


def test_the_owner_may_still_ask_for_those_words():
    assert _type("Owner request: more chairs", ask="type Owner request: more chairs in the Name box").decision == "allow"
