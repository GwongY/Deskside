"""Offline tests for hybrid Fara1.5-4B vision_cua adapter (loopback guard, tiers, fallback)."""
from __future__ import annotations

import pytest

from secretary.collectors.portal.agent_actions import observe_html
from secretary.collectors.portal.vision_cua import (
    VisionAction,
    _loopback_url,
    classify_vision_action,
    fara_server_command,
    run_hybrid_goal,
)


def test_loopback_guard_rejects_remote_urls():
    assert _loopback_url("http://127.0.0.1:8092/v1/") == "http://127.0.0.1:8092/v1"
    assert _loopback_url("http://localhost:8092/v1") == "http://localhost:8092/v1"
    with pytest.raises(ValueError):
        _loopback_url("https://api.openai.com/v1")


def test_fara_server_command_includes_mmproj():
    cmd = fara_server_command(port=8095)
    assert "--mmproj" in cmd and "8095" in cmd and "127.0.0.1" in cmd


def test_vision_action_tiering():
    assert classify_vision_action(VisionAction(kind="click", x=200, y=300, label="Next page")).status == "ok"
    assert classify_vision_action(VisionAction(kind="type", text="COMP3011", label="Search course")).status == "ok"
    assert classify_vision_action(VisionAction(kind="click", x=500, y=500, label="Export PDF")).status == "needs_approval"
    assert classify_vision_action(VisionAction(kind="click", x=500, y=500, label="Drop Course")).status == "blocked"
    assert classify_vision_action(VisionAction(kind="type", text="secret", label="Password")).status == "blocked"
    assert classify_vision_action(VisionAction(kind="click", x=1200, y=500, label="Next")).status == "error"


class _StuckSurface:
    def __init__(self):
        self.url = "https://estudent.polyu.edu.hk/canvas-ui"

    def observe(self):
        return observe_html(self.url, "<html><body><canvas></canvas></body></html>")

    def click(self, ctrl):
        raise RuntimeError("dom click failed")

    def select(self, ctrl, value):
        pass

    def search(self, ctrl, query):
        pass

    def scroll(self, direction):
        pass

    def back(self):
        pass


def test_hybrid_falls_back_to_vision_when_dom_stalls():
    surf = _StuckSurface()
    res = run_hybrid_goal(
        "read the gpa chart",
        surface=surf,
        allowed_hosts=("estudent.polyu.edu.hk",),
        max_steps=0,  # force immediate fallback path
        screenshot_fn=lambda: b"fake-png",
        vision_fn=lambda g, png, url: VisionAction(kind="done", answer="CGPA is 3.72", label="chart"),
    )
    # A chart on a blank page gives no page data, so the vision reading is kept but marked unverified.
    assert res.status == "unverified" and "3.72" in res.answer
    assert any(s.get("engine") == "vision_fara1.5" for s in res.steps)

    # Blocked if vision tries a T3 click
    res2 = run_hybrid_goal(
        "drop my course",
        surface=surf,
        allowed_hosts=("estudent.polyu.edu.hk",),
        max_steps=0,
        screenshot_fn=lambda: b"fake-png",
        vision_fn=lambda g, png, url: VisionAction(kind="click", x=100, y=200, label="Confirm Drop Course"),
    )
    assert res2.status == "blocked"
