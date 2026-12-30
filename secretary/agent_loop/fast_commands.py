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


_BROWSER_APPS: frozenset[str] = frozenset({
    "chrome", "chrome.exe", "msedge", "msedge.exe", "edge",
    "firefox", "firefox.exe", "brave", "brave.exe",
    "arc", "arc.exe", "opera", "opera.exe", "vivaldi", "vivaldi.exe",
})
_BROWSER_ONLY_TOOLS: frozenset[str] = frozenset({"back", "switch_tab"})
_STOP_RE = re.compile(r"^(?:stop|cancel|abort|停止|取消|停)$", re.IGNORECASE)


def is_instant_stop_command(text: str) -> bool:
    """True when `text` is a short, unambiguous stop/cancel command."""
    cleaned = " ".join((text or "").strip().rstrip(".!。！").split())
    return bool(cleaned and _STOP_RE.match(cleaned))


def parse_simple_computer_command(text: str, *, focused_app: str | None = None) -> PlannerCall | None:
    """Return a PlannerCall for an unambiguous simple navigation command, else None.

    When `focused_app` is provided, browser-only shortcuts (`back`, `switch_tab`) match only if
    the focused window is a recognized browser; otherwise they return None so the planner handles them.
    """
    cleaned = " ".join((text or "").strip().rstrip(".!。！").split())
    if not cleaned:
        return None
    for pattern, call in _SIMPLE_COMMANDS:
        if pattern.match(cleaned):
            if focused_app is not None and call.tool in _BROWSER_ONLY_TOOLS:
                app_norm = focused_app.strip().casefold()
                if app_norm not in _BROWSER_APPS:
                    return None
            return PlannerCall(tool=call.tool, args=dict(call.args), reason=call.reason)
    return None
