"""Checks that the computer-use planner prompt addresses the owner, not only a student."""
from __future__ import annotations

import re

from secretary.agent_loop.runner import COMPUTER_USE_PLANNER_SYSTEM


def test_computer_use_planner_prompt_uses_owner_not_student() -> None:
    assert "The answer goes straight to the owner:" in COMPUTER_USE_PLANNER_SYSTEM
    assert "never tell the owner to ignore it." in COMPUTER_USE_PLANNER_SYSTEM
    # Whole-word "student" should not appear (eStudent is a portal name and stays).
    assert re.search(r"\bstudent\b", COMPUTER_USE_PLANNER_SYSTEM, flags=re.IGNORECASE) is None
    assert "eStudent" in COMPUTER_USE_PLANNER_SYSTEM
