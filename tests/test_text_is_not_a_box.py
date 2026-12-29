"""A pop-up lies over the app, so the window shows no text box. Words typed into its title or a button went nowhere,
and the task still said "added"."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from secretary.agent_loop import tools
from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.collectors.desktop.policy import DesktopControl, DesktopObservation


class Typed(Exception):
    """The window was typed into."""


def _type(kind: str, monkeypatch, **obs_kw):
    monkeypatch.setattr(tools, "_active_mode", lambda ctx: "live")
    controls = (DesktopControl(n=1, control_type=kind, label="Enjoying this app?", tier="T0"),
                DesktopControl(n=2, control_type="button", label="Not now", tier="T0"))
    obs = DesktopObservation(window_id="w", app_id="ticklist", process_name="ticklist.exe", title="Ticklist", folder_path="", text="",
                             front_ok=True, controls=controls, **obs_kw)
    sess = ComputerUseSession(last_desktop_obs=obs)

    def fill(*_a, **_k):
        raise Typed

    ctx = SimpleNamespace(session=sess, computer_session=sess, owner_request="add milk", desktop_surface=SimpleNamespace(fill=fill))
    monkeypatch.setattr(tools, "_session", lambda c: sess)
    monkeypatch.setattr(tools, "_remember_typed", lambda c, s: None)
    monkeypatch.setattr(tools, "_resolve_single_value", lambda text, c: (text, text))
    monkeypatch.setattr(tools, "_first_things_first", lambda *a: None)
    monkeypatch.setattr(tools, "_mouse_was_allowed", lambda *a: None)
    tools.run_type(tools.TypeArgs(target="desktop", n=1, text="milk", snapshot_hash=obs.snapshot_hash), ctx)


@pytest.mark.parametrize("kind", ["text", "button", "checkbox", "image", "hyperlink"])
def test_words_are_not_typed_into_what_is_no_box(kind, monkeypatch):
    with pytest.raises(tools.ToolExecutionError, match="nothing was typed.*shows no text box"):
        _type(kind, monkeypatch)


@pytest.mark.parametrize("kind,kw", [("pane", {}), ("document", {}), ("edit", {}), ("text", {"source_backend": "picture"})])
def test_what_may_take_text_is_still_tried(kind, kw, monkeypatch):
    with pytest.raises(Typed):
        _type(kind, monkeypatch, **kw)
