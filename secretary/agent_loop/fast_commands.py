"""Simple no-model computer-use commands (idea from Freefall, docs/AGENT_LOOP_DESIGN.md §9.7).

Maps short unambiguous navigation phrases directly to a PlannerCall so no LLM call is needed.
Every returned call still passes through the exact same deterministic safety gate and audit log.
"""
from __future__ import annotations

import re

from secretary.agent_loop.schemas import PlannerCall

_SIMPLE_COMMANDS: tuple[tuple[re.Pattern[str], PlannerCall], ...] = (
    (
        re.compile(r"^(?:scroll\s+down|page\s+down|向下捲|往下捲)$", re.IGNORECASE),
        PlannerCall(tool="scroll", args={"target": "browser", "direction": "down"}, reason="simple_command"),
    ),
    (
        re.compile(r"^(?:scroll\s+up|page\s+up|向上捲|往上捲)$", re.IGNORECASE),
        PlannerCall(tool="scroll", args={"target": "browser", "direction": "up"}, reason="simple_command"),
    ),
    (
        re.compile(r"^(?:go\s+back|back|上一頁|返回)$", re.IGNORECASE),
        PlannerCall(tool="back", args={}, reason="simple_command"),
    ),
    (
        re.compile(r"^(?:next\s+tab|下一個分頁|下一個標籤)$", re.IGNORECASE),
        PlannerCall(tool="switch_tab", args={"direction": "next"}, reason="simple_command"),
    ),
    (
        re.compile(r"^(?:prev(?:ious)?\s+tab|上一個分頁|上一個標籤)$", re.IGNORECASE),
        PlannerCall(tool="switch_tab", args={"direction": "prev"}, reason="simple_command"),
    ),
    (
        re.compile(r"^(?:look(?:\s+at\s+(?:the\s+)?(?:page|screen))?|睇下畫面|睇下頁面)$", re.IGNORECASE),
        PlannerCall(tool="look", args={"target": "browser"}, reason="simple_command"),
    ),
)


def parse_simple_computer_command(text: str) -> PlannerCall | None:
    """Return a PlannerCall for an unambiguous simple navigation command, else None."""
    cleaned = " ".join((text or "").strip().rstrip(".!。！").split())
    if not cleaned:
        return None
    for pattern, call in _SIMPLE_COMMANDS:
        if pattern.match(cleaned):
            return PlannerCall(tool=call.tool, args=dict(call.args), reason=call.reason)
    return None
