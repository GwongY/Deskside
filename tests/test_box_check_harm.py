"""The box check after filling must never touch what the owner wrote, act on a question, or press another button."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from secretary.agent_loop.box_check import BoxFix, BoxReview
from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.agent_loop.runner import run_agent_loop
from secretary.agent_loop.schemas import PlannerCall
from secretary.agent_loop.tools import ToolContext
from secretary.chat import write_page
from secretary.collectors.desktop.clicked import Spot
from secretary.collectors.desktop.mock_apps import MockDesktopBackend
from secretary.collectors.desktop.surface import RawDesktopNode, RawDesktopTree, Rect, SafeDesktopSurface, WindowInfo
from secretary.config import Settings
from secretary.store.db import connect


class _Llm:
    def __init__(self, review: BoxReview):
        self.review, self.calls = review, 0

    def complete_json(self, *, schema, step, **_k):
        assert step == "box_review"
        self.calls += 1
        return self.review


class _App(MockDesktopBackend):
    """A mail window. Its buttons can move when a box is filled, as real windows do."""

    def __init__(self, notes_dir, boxes, buttons=("Send",), moved=None):
        super().__init__(notes_dir=notes_dir)
        self.windows, self.boxes, self.buttons, self.moved, self.pressed, self.puts = {}, dict(boxes), buttons, moved, [], []

    def open_app(self, name):
        return name

    def list_windows(self):
        return [WindowInfo("win_letterbox", "letterbox.exe", "Letterbox", rect=Rect(0, 0, 1000, 760))]

    def observe_window(self, _w):
        nodes = [RawDesktopNode("edit", k, k.lower(), Rect(40, 40 + 210 * i, 400, 70 + 210 * i + (160 if k == "Body" else 0)), value=v)
                 for i, (k, v) in enumerate(self.boxes.items())]
        nodes += [RawDesktopNode("button", b, b.lower(), Rect(40 + 100 * i, 700, 120 + 100 * i, 730)) for i, b in enumerate(self.buttons)]
        return RawDesktopTree(window=self.list_windows()[0], text="Mail", nodes=tuple(nodes))

    def set_value_background(self, _w, _i, _a, label, text):
        self.puts.append(label)
        self.boxes[label] = text
        self.buttons = self.moved or self.buttons
        return True

    def add_text_background(self, _w, _i, _a, label, text):
        self.puts.append(label)
        self.boxes[label] += "\n" + text
        return True

    def invoke_background(self, _w, _i, _a, label):
        self.pressed.append(label)
        return True


def _run(tmp_path, app, review, request, steps, *, talk=True, before=None):
    """steps: ("type", box, text), ("click", button) or ("finish", answer), after a first look."""
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", notes_dir=tmp_path, data_label="simulated",
                 computer_use_enabled=True, desktop_control_enabled=True, desktop_allowed_apps="letterbox", voice_enabled=talk)
    connect(s.db_path).close()
    sess, llm = ComputerUseSession(), _Llm(review)
    ctx = ToolContext(db_path=s.db_path, settings=s, llm=llm, now_fn=lambda: datetime(2026, 12, 29, tzinfo=timezone.utc),
                      owner_request=request, session=sess, mode="live", computer_use=True,
                      desktop_surface=SafeDesktopSurface(app, allowed_apps="letterbox", notes_dir=tmp_path, owner_request=request))
    todo = iter([("look",), *steps])

    def planner(_messages, _step):
        step = next(todo, ("finish", "Done."))
        obs = sess.last_desktop_obs
        at = {"target": "desktop", "snapshot_hash": obs.snapshot_hash} if obs else {}
        if step[0] == "look":
            return PlannerCall(tool="look", args={"target": "desktop", "app": "letterbox"}, reason="look"), None
        if step[0] == "finish":
            return PlannerCall(tool="finish", args={"answer": step[1], "sources": [], "evidence": []}, reason="done"), None
        if before:
            before()
        n = next(c.n for c in obs.controls if c.label == step[1])
        return PlannerCall(tool=step[0], args={**at, "n": n, **({"text": step[2]} if step[0] == "type" else {})}, reason=step[0]), None

    return run_agent_loop(request, ctx, planner=planner, computer_use=True), llm, sess


WRITE = "in Letterbox write an email to ben@example.org about Friday lunch"


@pytest.mark.parametrize("text", ["", "Lunch on Friday?"])
def test_what_the_owner_wrote_himself_is_never_replaced_or_emptied(tmp_path, text):
    app = _App(tmp_path, {"To": "ben@example.org", "Subject": "", "Body": "My own notes about the trip, half finished"})
    _run(tmp_path, app, BoxReview(fixes=[BoxFix(n=3, text=text), BoxFix(n=2, text="Lunch")], missing=""), WRITE, [("finish", "Draft ready.")])
    assert app.boxes["Body"] == "My own notes about the trip, half finished"
    assert app.boxes["Subject"] == "Lunch"  # an empty box is still filled


def test_a_box_the_agent_filled_wrongly_is_still_put_right(tmp_path):
    app = _App(tmp_path, {"To": "ben@example.org", "Subject": "", "Body": ""})
    out, _llm, sess = _run(tmp_path, app, BoxReview(fixes=[BoxFix(n=2, text="Lunch"), BoxFix(n=3, text="Lunch on Friday?")], missing=""), WRITE,
                           [("type", "Subject", "Lunch on Friday?"), ("finish", "Draft ready.")])
    assert (app.boxes["Subject"], app.boxes["Body"]) == ("Lunch", "Lunch on Friday?")
    assert sess.desktop_typed == ["Lunch", "Lunch on Friday?"]  # a card shows what stands there now, not what was replaced


@pytest.mark.parametrize("request_", ["what does the subject box in Letterbox say?", "in Letterbox write an email to Ben, but don't change anything yet"])
def test_a_question_or_a_wish_to_change_nothing_writes_nothing_and_keeps_its_answer(tmp_path, request_):
    app = _App(tmp_path, {"To": "", "Subject": "", "Body": ""})
    out, llm, _s = _run(tmp_path, app, BoxReview(fixes=[BoxFix(n=2, text="Lunch")], missing="the recipient"), request_, [("finish", "The box is empty.")])
    assert app.puts == [] and llm.calls == 0
    assert "Still missing" not in out.answer


def test_without_basic_steps_allowed_the_ais_own_words_are_not_typed_by_the_check(tmp_path):
    app = _App(tmp_path, {"To": "ben@example.org", "Subject": "", "Body": ""})
    _run(tmp_path, app, BoxReview(fixes=[BoxFix(n=3, text="Would you like to join us?")], missing=""), WRITE, [("finish", "Done.")], talk=False)
    assert app.boxes["Body"] == ""


def test_an_id_number_is_never_typed_by_the_check(tmp_path):
    app = _App(tmp_path, {"To": "ben@example.org", "Subject": "", "Body": ""})
    _run(tmp_path, app, BoxReview(fixes=[BoxFix(n=3, text="My number is A123456(3)")], missing=""), WRITE, [("finish", "Done.")])
    assert app.boxes["Body"] == ""


@pytest.mark.parametrize("moved", [("Post later", "Post"), ("Send feedback", "Post"), ("Post", "Help")])
def test_after_a_fix_the_same_button_is_meant_not_the_one_with_its_old_number(tmp_path, moved):
    app = _App(tmp_path, {"To": "ben@example.org", "Subject": "Lunch", "Body": ""}, buttons=("Post", "Help"), moved=moved)
    out, _llm, _s = _run(tmp_path, app, BoxReview(fixes=[BoxFix(n=3, text="Lunch on Friday?")], missing=""),
                         "in Letterbox write to ben@example.org about Friday lunch and send it", [("click", "Post")])
    assert app.pressed == [] and app.boxes["Body"] == "Lunch on Friday?"
    assert "Click 'Post' in" in out.answer


@pytest.mark.parametrize("title, typed", [("Letterbox", "Friday lunch"), ("Another chat", "")])
def test_a_box_that_moved_is_found_again_only_in_the_same_place(tmp_path, title, typed):
    app = _App(tmp_path, {"To": "", "Subject": "", "Body": ""})
    done = []

    def before():
        if not done:  # the window changes between the look and the step
            done.append(1)
            app.buttons = ("New", "Send")
            app.list_windows = lambda: [WindowInfo("win_letterbox", "letterbox.exe", title, rect=Rect(0, 0, 1000, 760))]
            app.boxes = {"Cc": "", **app.boxes}

    _run(tmp_path, app, BoxReview(), WRITE, [("type", "Subject", "Friday lunch"), ("finish", "Done.")], before=before)
    assert app.boxes["Subject"] == typed and not app.boxes["Cc"] and not app.boxes["To"]


def _spots(**boxes):
    return [Spot(1, "chrome.exe", kind="box", label=k, box_id=(1, i), text=v, large=k == "Message") for i, (k, v) in enumerate(boxes.items())]


class _Two:
    def __init__(self, fills, fixes):
        self.fills, self.fixes = fills, fixes

    def complete_json(self, *, schema, step, **_k):
        return schema(fills=self.fills) if step == "write_page_text" else schema(fixes=self.fixes, missing="")


def test_an_address_the_ai_made_up_does_not_empty_the_box_so_he_is_still_asked():
    llm = _Two([{"n": 1, "text": "Ben"}, {"n": 2, "text": "Hi"}], [{"n": 1, "text": "ben@made-up.example"}])
    assert write_page.write(llm, "draft an email to Ben saying hi", _spots(To="", Message="")) == {1: "Ben", 2: "Hi"}


def test_the_check_does_not_rewrite_a_text_that_stood_on_the_page_before():
    llm = _Two([{"n": 1, "text": "Lunch"}], [{"n": 2, "text": "Shorter version"}])
    assert write_page.write(llm, "put Lunch in the subject", _spots(Subject="", Message="My own long draft")) == {1: "Lunch"}


def test_a_long_text_the_check_saw_only_the_start_of_is_not_cut_down():
    long = "We meet on Friday. " * 60
    llm = _Two([{"n": 1, "text": long}], [{"n": 1, "text": "We meet on Friday."}])
    assert write_page.write(llm, "write an invitation for Friday", _spots(Message=""))[1] == long.strip()


def test_a_card_on_a_website_after_typing_shows_the_text_and_does_not_break():
    from secretary.agent_loop.runner import _typed_on_page
    from secretary.agent_loop.schemas import ClickArgs, TypeArgs

    sess = ComputerUseSession()
    sess.web_typed.append("Reason: I was ill")
    assert "I was ill" in _typed_on_page(sess, ClickArgs(target="browser", n=1, snapshot_hash="x"))
    assert _typed_on_page(sess, TypeArgs(target="browser", n=1, text="more", snapshot_hash="x")) == ""
