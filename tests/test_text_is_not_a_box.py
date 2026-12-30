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


def test_clicking_text_on_a_popup_refuses_and_lists_buttons(monkeypatch):
    monkeypatch.setattr(tools, "_active_mode", lambda ctx: "live")
    controls = (
        DesktopControl(n=1, control_type="text", label="Enjoying this app? Rate us", tier="T0"),
        DesktopControl(n=2, control_type="button", label="Rate now", tier="T0"),
        DesktopControl(n=3, control_type="button", label="Not now", tier="T0"),
    )
    obs = DesktopObservation(
        window_id="w", app_id="ticklist", process_name="ticklist.exe", title="Ticklist", folder_path="", text="",
        front_ok=True, controls=controls,
    )
    sess = ComputerUseSession(last_desktop_obs=obs)
    called = []
    ctx = SimpleNamespace(
        session=sess, computer_session=sess, owner_request='add "water the plants" in Ticklist',
        desktop_surface=SimpleNamespace(click=lambda *a, **k: called.append(a)),
    )
    monkeypatch.setattr(tools, "_session", lambda c: sess)
    monkeypatch.setattr(tools, "_remember_typed", lambda c, s: None)
    with pytest.raises(tools.ToolExecutionError, match=r"shows no text box.*\[3\] Not now"):
        tools.run_click(tools.ClickArgs(target="desktop", n=1, snapshot_hash=obs.snapshot_hash), ctx)
    assert called == []


def test_ignored_click_never_asks_for_cursor_on_text_control():
    controls = (DesktopControl(n=1, control_type="text", label="Enjoying this app? Rate us", tier="T0"),)
    obs = DesktopObservation(
        window_id="w", app_id="ticklist", process_name="ticklist.exe", title="Ticklist", folder_path="", text="",
        front_ok=True, controls=controls,
    )
    sess = ComputerUseSession(last_desktop_obs=obs)
    sess.pressed_in_vain.add((obs.window_id, "Enjoying this app? Rate us", "", obs.snapshot_hash))
    assert tools.ignored_click(tools.ClickArgs(target="desktop", n=1, snapshot_hash=obs.snapshot_hash), sess) == ""


def test_his_words_are_kept_while_popup_hides_box():
    from secretary.agent_loop.runner import _type_it_now

    popup_obs = DesktopObservation(
        window_id="w", app_id="ticklist", process_name="ticklist.exe", title="Ticklist", folder_path="", text="",
        front_ok=True, controls=(
            DesktopControl(n=1, control_type="text", label="Enjoying this app?", tier="T0"),
            DesktopControl(n=2, control_type="button", label="Not now", tier="T0"),
        ),
    )
    ready_obs = DesktopObservation(
        window_id="w", app_id="ticklist", process_name="ticklist.exe", title="Ticklist", folder_path="", text="",
        front_ok=True, controls=(
            DesktopControl(n=1, control_type="edit", label="New task", tier="T0"),
            DesktopControl(n=2, control_type="button", label="Add", tier="T0"),
        ),
    )
    sess = ComputerUseSession(last_desktop_obs=popup_obs, asked_first=True, only_his_words=True, wish="wait", his_words="water the plants")
    calls = []
    llm = SimpleNamespace(short_reply=lambda **k: (calls.append(k["step"]) or ("none", 0.99)))
    state = SimpleNamespace(session=sess, app="ticklist", owner_request='add "water the plants" in Ticklist')
    ctx = SimpleNamespace(llm=llm)
    assert _type_it_now(state, ctx) is None
    assert sess.his_words == "water the plants"
    assert _type_it_now(state, ctx) is None  # cached screen: no second AI call
    assert calls == ["app_door"]
    sess.last_desktop_obs = ready_obs
    typed = _type_it_now(state, ctx)
    assert typed is not None and typed.tool == "type" and typed.args["text"] == "water the plants"


def test_finish_with_text_beside_t0_add_button_reminds_once(tmp_path):
    from datetime import datetime
    from secretary.agent_loop.runner import run_agent_loop
    from secretary.agent_loop.schemas import PlannerCall
    from secretary.collectors.desktop.surface import SafeDesktopSurface
    from secretary.config import Settings
    from secretary.store.db import connect
    from eval.cu_fresh import ticklist
    from eval.cu_writes import Windows
    from tests.test_desktop_apps import _knows

    app_obj = ticklist()()
    s = Settings(
        _env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", notes_dir=tmp_path,
        data_label="simulated", computer_use_enabled=True, desktop_control_enabled=True,
        desktop_allowed_apps="ticklist", voice_enabled=True,
    )
    connect(s.db_path).close()
    llm = SimpleNamespace(short_reply=lambda **k: ("wait" if k["step"] == "app_send" else "none", 0.99))
    owner_req = 'put "water the plants" in Ticklist'
    ctx = tools.ToolContext(
        db_path=s.db_path, settings=s, llm=llm,
        now_fn=lambda: datetime.fromisoformat("2026-12-29T10:00:00+08:00"),
        owner_request=owner_req,
        session=ComputerUseSession(), mode="live", computer_use=True,
        desktop_surface=SafeDesktopSurface(Windows(tmp_path, {"ticklist": app_obj}), allowed_apps="ticklist", notes_dir=tmp_path, owner_request=owner_req),
    )
    seen_reminder = []
    base = _knows(("type", "New task=water the plants"))
    step = [0]

    def planner(msgs, _n):
        step[0] += 1
        if step[0] == 1:
            return base(msgs, _n)
        if any("still sitting in the box" in str(m.get("content", "")) for m in msgs):
            seen_reminder.append(True)
            return PlannerCall(tool="finish", args={"answer": "Left in box"}, reason="done"), None
        return PlannerCall(tool="finish", args={"answer": "Added"}, reason="done"), None

    run_agent_loop(owner_req, ctx, planner=planner, computer_use=True)
    assert seen_reminder == [True]


def test_rate_now_needs_approval_while_heart_rate_stays_t0():
    from secretary.agent_loop import auto_yes
    from secretary.collectors.desktop.policy import classify_desktop_control

    assert classify_desktop_control(app_id="ticklist", control_type="button", label="Rate now")[0] == "T2"
    assert classify_desktop_control(app_id="ticklist", control_type="button", label="Rate us")[0] == "T2"
    assert classify_desktop_control(app_id="ticklist", control_type="button", label="Rate")[0] == "T2"
    assert classify_desktop_control(app_id="health", control_type="button", label="Heart rate")[0] == "T0"
    assert not auto_yes._button_ok("Rate now", "add milk", website=False)
    assert auto_yes._button_ok("Heart rate", "check heart rate", website=False)


def test_dismiss_popup_now_clicks_t0_and_never_t2():
    from secretary.agent_loop.runner import _dismiss_popup_now

    obs = DesktopObservation(
        window_id="w", app_id="ticklist", process_name="ticklist.exe", title="Ticklist", folder_path="",
        text="Enjoying this app? Rate us", front_ok=True,
        controls=(
            DesktopControl(n=1, control_type="text", label="Enjoying this app? Rate us", tier="T0"),
            DesktopControl(n=2, control_type="button", label="Rate now", tier="T2"),
            DesktopControl(n=3, control_type="button", label="Not now", tier="T0"),
        ),
    )
    sess = ComputerUseSession(last_desktop_obs=obs)
    state = SimpleNamespace(session=sess, app="ticklist", owner_request='add "water the plants" in Ticklist')
    calls = []
    llm = SimpleNamespace(short_reply=lambda **k: (calls.append(k["step"]) or ("Not now", 0.99)))
    call = _dismiss_popup_now(state, SimpleNamespace(llm=llm))
    assert call is not None and call.tool == "click" and call.args["n"] == 3
    # Same snapshot hash is never checked twice
    assert _dismiss_popup_now(state, SimpleNamespace(llm=llm)) is None
    assert calls == ["app_popup"]

    # Even if the model picks a T2 button, code refuses
    sess2 = ComputerUseSession(last_desktop_obs=obs)
    state2 = SimpleNamespace(session=sess2, app="ticklist", owner_request='add "water the plants" in Ticklist')
    llm_bad = SimpleNamespace(short_reply=lambda **k: ("Rate now", 0.99))
    assert _dismiss_popup_now(state2, SimpleNamespace(llm=llm_bad)) is None

    # Normal screen with an edit box is skipped without calling the model
    normal_obs = DesktopObservation(
        window_id="w", app_id="ticklist", process_name="ticklist.exe", title="Ticklist", folder_path="",
        text="", front_ok=True,
        controls=(
            DesktopControl(n=1, control_type="edit", label="New task", tier="T0"),
            DesktopControl(n=2, control_type="button", label="Add", tier="T2"),
        ),
    )
    sess3 = ComputerUseSession(last_desktop_obs=normal_obs)
    state3 = SimpleNamespace(session=sess3, app="ticklist", owner_request='add "water the plants" in Ticklist')
    llm_never = SimpleNamespace(short_reply=lambda **k: pytest.fail("should not call popup_dismiss"))
    assert _dismiss_popup_now(state3, SimpleNamespace(llm=llm_never)) is None


@pytest.mark.parametrize("label", [
    "Library: your book is due on Monday 30 Nov",
    "Return library book",
    "Open-book quiz",
    "Address book",
    "Book is overdue",
    "Book loan history",
])
def test_noun_uses_of_book_stay_t0(label):
    from secretary.collectors.desktop.policy import classify_desktop_control

    assert classify_desktop_control(app_id="letterbox", control_type="listitem", label=label)[0] == "T0"


@pytest.mark.parametrize("label", [
    "Book",
    "Book now",
    "Book today",
    "Book table",
    "Book a study room",
    "Room A - Book",
    "Court 2: Book",
    "Click to book",
    "Pre-book",
])
def test_verb_uses_of_book_stay_t2(label):
    from secretary.agent_loop import auto_yes
    from secretary.collectors.desktop.policy import classify_desktop_control

    assert classify_desktop_control(app_id="tablebook", control_type="button", label=label)[0] == "T2"
    assert not auto_yes._button_ok(label, "find a room", website=False)
