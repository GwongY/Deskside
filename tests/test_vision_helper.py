"""The screen-reading helper works by itself, and the place it names becomes one listed button. No model, no Windows."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from secretary.agent_loop import auto_yes
from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.agent_loop.schemas import ClickArgs, PointArgs
from secretary.agent_loop.tools import StepNeedsApprovalError, ToolContext, icon_name, run_point
from secretary.collectors.desktop.mock_apps import MockDesktopBackend, MockWindowState
from secretary.collectors.desktop.policy import Rect
from secretary.collectors.desktop.surface import RawDesktopNode, SafeDesktopSurface, WindowInfo
from secretary.config import Settings
from secretary.llm import on_demand, server, vision
from secretary.store.db import connect

# ---- it starts and rests by itself


@pytest.fixture
def helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A PC with the helper's files. `alive` is its pretend program, `up` whether it answers."""
    files = {}
    for key, name in (("llama_server_bin", "llama-server"), ("vision_model_file", "v.gguf"), ("vision_mmproj_file", "m.gguf")):
        files[key] = str(tmp_path / name)
        Path(files[key]).write_bytes(b"x")
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", **files)
    connect(s.db_path).close()
    h = SimpleNamespace(settings=s, alive=False, up=False, starts=0, stops=0, free=9000)

    def start(settings, **_k):
        h.starts, h.alive, h.up = h.starts + 1, True, True
        p = server._state_path(settings, "vision")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"pid": 4321, "started": datetime.now().astimezone().isoformat(timespec="seconds")}))
        return 0, "ok"

    def stop(settings, **_k):
        h.stops, h.alive, h.up = h.stops + 1, False, False
        server._state_path(settings, "vision").unlink(missing_ok=True)
        return 0, "ok"

    monkeypatch.setattr(on_demand, "_process_name", lambda pid: "llama-server" if h.alive and pid == 4321 else "")
    monkeypatch.setattr(on_demand, "gpu", lambda *a, **k: (h.free, 12000))
    monkeypatch.setattr(server, "stop_vision", stop)
    h.start = start
    h.wake = lambda **k: vision.wake(s, probe=lambda *_a, **_k: {"up": h.up}, start=start, sleep=lambda _s: None, **k)
    return h


def test_the_first_question_starts_it_and_a_rest_ends_it(helper):
    helper.wake()
    helper.wake()
    assert helper.starts == 1
    now = time.time()
    assert vision.rest(helper.settings, clock=lambda: now + 30) is False
    assert vision.rest(helper.settings, clock=lambda: now + vision.REST_S + 5) is True
    assert helper.stops == 1 and not helper.alive


def test_one_that_was_just_started_and_not_asked_yet_is_not_ended(helper):
    helper.start(helper.settings)  # started from Settings: no question was noted
    assert vision.rest(helper.settings) is False and helper.alive
    assert vision.rest(helper.settings, clock=lambda: time.time() + vision.REST_S + 5) is True


def test_it_is_left_out_without_room_without_files_and_with_the_ai_off(helper):
    helper.free = 1000
    with pytest.raises(vision.NotAvailable):
        helper.wake()
    helper.free = 9000
    on_demand.set_owner_off(helper.settings, True)
    assert not vision.installed(helper.settings)
    with pytest.raises(vision.NotAvailable):
        helper.wake()
    on_demand.set_owner_off(helper.settings, False)
    assert vision.installed(helper.settings)
    Path(helper.settings.vision_model_file).unlink()
    with pytest.raises(vision.NotAvailable):
        helper.wake()
    assert helper.starts == 0


def test_turning_the_ai_off_ends_it(helper):
    helper.wake()
    on_demand.set_owner_off(helper.settings, True)
    assert helper.stops == 1


def test_a_helper_somebody_else_started_is_used_and_never_ended(helper):
    helper.up = True
    helper.wake()
    assert helper.starts == 0 and vision.let_go(helper.settings) is False and helper.stops == 0


def test_a_start_that_never_gets_ready_is_given_up_and_ended(helper):
    tick = iter(range(0, 10_000, 5))

    def slow(settings):
        helper.start(settings)
        helper.up = False
        return 0, "ok"

    with pytest.raises(vision.NotAvailable):
        vision.wake(helper.settings, probe=lambda *_a, **_k: {"up": False, "error": "loading"}, start=slow, sleep=lambda _s: None,
                    clock=lambda: float(next(tick)))
    assert helper.stops == 1


def test_a_stop_from_the_owner_ends_the_wait(helper):
    def slow(settings):
        helper.start(settings)
        return 0, "ok"

    with pytest.raises(vision.NotAvailable):
        vision.wake(helper.settings, probe=lambda *_a, **_k: {"up": False, "error": "loading"}, start=slow, sleep=lambda _s: None,
                    stopped=lambda: helper.starts > 0)
    assert helper.stops == 1


# ---- the place becomes one listed button


def _node(label: str, left: int, top: int, size: int = 40, kind: str = "button", **k) -> RawDesktopNode:
    return RawDesktopNode(kind, label, rect=Rect(left, top, left + size, top + size), **k)


def _task(tmp_path: Path, at: tuple[int, int], nodes: list[RawDesktopNode] | None = None, *, before_answer=None):
    """A window of 1000 by 500 at (200, 100): a place in thousandths is not a place on the screen."""
    backend = MockDesktopBackend(notes_dir=tmp_path)
    backend.windows = {"w": MockWindowState(
        info=WindowInfo("w", "gemini.exe", "Gemini", rect=Rect(200, 100, 1200, 600)), text="Gemini",
        nodes=nodes or [_node("", 300, 200), _node("", 500, 200), _node("New chat", 700, 200), _node("Message", 300, 500, 60, "edit")])}
    surface = SafeDesktopSurface(backend, allowed_apps="gemini", notes_dir=tmp_path, owner_request="use Gemini to add a picture")
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", computer_use_enabled=True, desktop_control_enabled=True, desktop_allowed_apps="gemini")
    connect(s.db_path).close()

    def answer(*_a):
        return SimpleNamespace(found=True, x=at[0], y=at[1], label="")

    ctx = ToolContext(db_path=s.db_path, settings=s, llm=None, now_fn=lambda: datetime.fromisoformat("2026-12-28T10:00:00+08:00"),
                      owner_request="use Gemini to add a picture", session=ComputerUseSession(), mode="live", computer_use=True,
                      desktop_surface=surface, point_fn=answer)
    ctx.session.last_desktop_obs = surface.observe("w")
    ctx.session.active_desktop_window = "w"
    return ctx, backend


def _point(ctx, words: str, action: str = "click"):
    return run_point(PointArgs(target="desktop", description=words, action=action), ctx)


def test_a_nameless_button_asks_about_that_one_button(tmp_path):
    ctx, backend = _task(tmp_path, (320, 240))  # 200 + 320 = 520, 100 + 120 = 220: the second one
    with pytest.raises(StepNeedsApprovalError) as e:
        _point(ctx, "the paperclip <b>")
    card = e.value.pending_approval
    obs = ctx.session.last_desktop_obs
    second = [c for c in obs.controls if not c.label][1]
    assert card["tool"] == "click" and card["args"] == {"target": "desktop", "n": second.n, "snapshot_hash": obs.snapshot_hash}
    assert "icon with no name, maybe the paperclip b" in card["question"] and "maybe the paperclip" in card["diff_summary"]
    assert not backend.background_calls and not backend.foreground_calls


def test_spoken_mode_never_presses_a_nameless_button_by_itself(tmp_path):
    ctx, _backend = _task(tmp_path, (320, 240))
    obs = ctx.session.last_desktop_obs
    for c in (c for c in obs.controls if not c.label):
        assert c.tier == "T2"
        assert not auto_yes.basic_step(ClickArgs(target="desktop", n=c.n, snapshot_hash=obs.snapshot_hash), ctx.session, ctx.owner_request)


def test_a_button_with_a_name_is_given_back_by_number_and_not_pressed(tmp_path):
    ctx, backend = _task(tmp_path, (520, 240))
    res = _point(ctx, "the pencil")
    n = next(c.n for c in ctx.session.last_desktop_obs.controls if c.label == "New chat")
    assert f"n={n}" in res.text and "Use click" in res.text and not backend.background_calls


def test_nothing_at_that_place_presses_nothing(tmp_path):
    ctx, backend = _task(tmp_path, (950, 950))
    assert "no button at the place" in _point(ctx, "the paperclip").text and not backend.background_calls


def test_the_smallest_button_at_the_place_is_taken(tmp_path):
    ctx, _backend = _task(tmp_path, (115, 215), [_node("Whole row", 290, 190, 200), _node("", 300, 200, 30)])
    with pytest.raises(StepNeedsApprovalError):
        _point(ctx, "the bin")


def test_a_window_that_moved_since_the_last_look_is_looked_at_again(tmp_path):
    ctx, backend = _task(tmp_path, (320, 240))
    w = backend.windows["w"]
    w.info = WindowInfo("w", "gemini.exe", "Gemini", rect=Rect(400, 100, 1400, 600))
    w.nodes = [_node("", 500, 200), _node("", 700, 200), _node("New chat", 900, 200)]
    with pytest.raises(StepNeedsApprovalError) as e:
        _point(ctx, "the paperclip")
    obs = ctx.session.last_desktop_obs
    second = [c for c in obs.controls if not c.label][1]
    assert e.value.pending_approval["args"]["n"] == second.n and second.rect.left == 700


def test_the_words_for_an_icon_are_short_and_plain():
    assert icon_name("") == "icon with no name"
    assert icon_name("send <<<it>>> now\nplease") == "icon with no name, maybe send it now please"
    assert len(icon_name("x " * 200)) <= 60


def test_an_already_running_helper_respects_off_and_stop(helper):
    helper.up = True
    with pytest.raises(vision.NotAvailable):
        helper.wake(stopped=lambda: True)
    on_demand.set_owner_off(helper.settings, True)
    with pytest.raises(vision.NotAvailable):
        helper.wake()
    assert helper.starts == helper.stops == 0


def test_a_redraw_during_inference_invalidates_the_point(tmp_path):
    ctx, backend = _task(tmp_path, (320, 240))
    previous = ctx.session.last_desktop_obs

    def redraw(*_args):
        nodes = backend.windows["w"].nodes
        nodes[0], nodes[1] = nodes[1], nodes[0]
        return SimpleNamespace(found=True, x=320, y=240, label="")

    ctx.point_fn = redraw
    assert "changed" in _point(ctx, "the paperclip").text
    assert previous.snapshot_hash != ctx.session.last_desktop_obs.snapshot_hash
    assert not backend.background_calls and not backend.foreground_calls


def test_stopping_during_inference_discards_the_result(helper, monkeypatch):
    from secretary.collectors.portal import vision_cua

    stopped = False

    def stop_during_point(*args, **kwargs):
        nonlocal stopped
        stopped = True
        return SimpleNamespace(found=True, x=20, y=20)

    monkeypatch.setattr(vision, "wake", lambda *args, **kwargs: None)
    monkeypatch.setattr(vision_cua, "ask_fara_point", stop_during_point)
    with pytest.raises(vision.NotAvailable):
        vision.point(helper.settings, "button", b"png", "window", stopped=lambda: stopped)
