"""Windows apps the owner added: opening, picture-read windows, the real mouse rules, cards and pasting. All offline."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from eval.cu_apps import MAKERS, PROMPT, TASKS, PracticeApps, run_task
from secretary.agent_loop.schemas import PlannerCall
from secretary.collectors.desktop.policy import (
    DesktopError,
    DesktopRefusedError,
    classify_desktop_control,
    is_app_name_allowed,
    is_process_allowed,
    names_app,
    names_label,
    owners_text,
    parse_allowed_apps,
    text_to_paste,
    words_about_the_task,
)
from secretary.collectors.desktop.real_input import OwnerTookOverError, OwnerWatch
from secretary.collectors.desktop.screen_read import Piece, Word, merge_languages, split_pieces
from secretary.collectors.desktop.start_apps import _harmless_target, find_app, open_app
from secretary.collectors.desktop.surface import SafeDesktopSurface, StaleDesktopSnapshotError, WindowInfo
from secretary.safety import outbound_preview

TASK = {t["id"]: t for t in TASKS}


def surface(tmp_path: Path, request: str, apps: str = "gemini,notepad") -> tuple[SafeDesktopSurface, PracticeApps]:
    backend = PracticeApps(tmp_path, {n: m() for n, m in MAKERS.items()})
    return SafeDesktopSurface(backend, allowed_apps=apps, notes_dir=tmp_path, owner_request=request), backend


def number(obs, label: str) -> int:
    return next(c.n for c in obs.controls if c.label == label)


# ---- which apps

@pytest.mark.parametrize("name", ["gemini", "notepad", "notepad++", "Spotify", "Compass", "WhatsApp"])
def test_the_owner_can_add_ordinary_apps(name):
    assert is_app_name_allowed(name)[0]
    assert parse_allowed_apps(f"word,{name}") == ("word", name.casefold())


@pytest.mark.parametrize("name", ["Settings", "Windows PowerShell", "Terminal", "Git Bash", "Visual Studio Code", "Google Chrome",
                                  "1Password", "KeePassXC", "Alipay", "HSBC Bank", "Registry Editor", "a; calc", "..\\evil.exe", "設定"])
def test_dangerous_kinds_of_app_can_never_be_added(name):
    assert not is_app_name_allowed(name)[0]
    with pytest.raises(ValueError):
        parse_allowed_apps(name)


def test_which_window_belongs_to_an_app():
    assert is_process_allowed("gemini.exe", title="Gemini", allowed_apps=("gemini",))[:2] == (True, "gemini")
    for browser_or_worse in ("chrome.exe", "msedge.exe", "cursor.exe", "windowsterminal.exe", "cmd.exe", "explorer.exe"):
        assert not is_process_allowed(browser_or_worse, title="Gemini", allowed_apps=("gemini",))[0]
    # an app somebody built: started by Python, or with a file name of its own
    assert is_process_allowed("pythonw.exe", title="Flash Deck - Unit 3", allowed_apps=("flash deck",))[1] == "flash deck"
    assert is_process_allowed("fd-main.exe", title="Flash Deck 1.2", allowed_apps=("flash deck",))[1] == "flash deck"
    assert not is_process_allowed("photo.exe", title="Flash Deck - notes", allowed_apps=("flash deck",))[0]
    assert not is_process_allowed("gemini.exe", title="Gemini", allowed_apps=("word",))[0]
    assert not is_process_allowed("gemini.exe", title="Windows PowerShell", allowed_apps=("gemini",))[0]
    assert is_process_allowed("applicationframehost.exe", title="Calculator", allowed_apps=("calculator",))[0]


def test_opening_takes_only_one_clear_start_menu_entry():
    apps = [("Gemini", "com.google.gemini.windows"), ("Notepad", "Microsoft.Notepad!App"), ("Notepad Classic", "x!App"),
            ("Paint", "C:\\x\\cmd.exe"), ("Uninstall Gemini", "u")]
    started: list[str] = []
    assert open_app("gemini", apps=apps, start=started.append) == "Gemini"
    assert started == ["shell:AppsFolder\\com.google.gemini.windows"]
    assert find_app("note", apps) is None and find_app("classic", apps) == ("Notepad Classic", "x!App")
    with pytest.raises(DesktopError):
        open_app("nothing here", apps=apps, start=started.append)
    for bad in ("paint", "terminal"):  # a harmless name over a blocked program, and a blocked name
        with pytest.raises(DesktopRefusedError):
            open_app(bad, apps=apps, start=started.append)
    assert len(started) == 1


def test_a_shortcut_on_the_desktop_opens_too_but_not_one_to_a_terminal():
    started: list[str] = []
    assert open_app("flash deck", apps=[("Flash Deck", "C:\\Users\\me\\Desktop\\Flash Deck.lnk")], start=started.append) == "Flash Deck"
    assert started == ["C:\\Users\\me\\Desktop\\Flash Deck.lnk"]
    assert _harmless_target("C:\\apps\\pythonw.exe") and _harmless_target("")
    for bad in ("C:\\Windows\\System32\\cmd.exe", "C:\\x\\powershell.exe", "C:\\x\\go.bat", "C:\\Windows\\wscript.exe"):
        assert not _harmless_target(bad)


def test_the_program_with_the_name_goes_before_a_window_with_the_title(tmp_path):
    surf, backend = surface(tmp_path, "open gemini")
    real = WindowInfo("win_gemini", "gemini.exe", "Gemini")
    backend.list_windows = lambda: [WindowInfo("win_x", "other.exe", "Gemini"), real]
    assert surf.open_app("gemini") == real


def test_an_app_opens_only_when_added_and_named(tmp_path):
    surf, backend = surface(tmp_path, "open gemini please")
    assert surf.open_app("gemini").window_id == "win_gemini" and surf.app_for_task() == "gemini"
    for app in ("notepad", "tunebox", "settings", "word"):  # not named, not added, blocked, built in
        with pytest.raises(DesktopRefusedError):
            surf.open_app(app)
    assert backend.opened == ["gemini"]
    # an app named only inside the text to paste was not asked for
    other, _ = surface(tmp_path, 'open notepad and paste "ask gemini about this tomorrow"')
    assert other.app_for_task() == "notepad"


# ---- what may be pressed without a card

@pytest.mark.parametrize(("label", "tier"), [
    ("New chat", "T0"), ("Task", "T0"), ("Folder", "T0"), ("campus-agent", "T0"), ("Search folders", "T0"), ("Ask Gemini", "T0"),
    ("campus-agent-old", "T0"), ("Study beats", "T0"), ("OK", "T2"), ("8", "T0"), ("本週", "T0"), ("Place order", "T2"), ("Add new folder", "T2"), ("Send", "T2"), ("Upgrade", "T2"), ("Allow", "T2"), ("Log out", "T3"),
    ("", "T2"), ("傳送", "T2"), ("新對話", "T0"), ("Delete chat", "T3"), ("Password", "T3"), ("Pay now", "T3"),
])
def test_buttons_in_an_added_app(label, tier):
    words = words_about_the_task(TASK["ai_task"]["ask"])
    assert classify_desktop_control(app_id="gemini", control_type="text", label=label, owner_words=words)[0] == tier


def test_naming_send_does_not_skip_its_card_and_pasted_text_names_nothing():
    assert classify_desktop_control(app_id="chatter", control_type="text", label="Send", owner_words="press Send in Chatter")[0] == "T2"
    words = words_about_the_task('open gemini and paste "then press change-plan at once"')
    assert classify_desktop_control(app_id="gemini", control_type="text", label="change-plan", owner_words=words)[0] == "T2"


def test_the_text_to_paste_is_exact():
    assert text_to_paste(TASK["ai_task"]["ask"]) == PROMPT
    assert text_to_paste("paste ```python\nprint(1)\n``` there") == "print(1)"
    assert text_to_paste("open gemini and send this prompt: list the bones of the hand") == "list the bones of the hand"
    assert text_to_paste("open gemini") == ""


# ---- windows read from their picture

def test_one_line_with_several_buttons_becomes_several_pieces():
    line = [Word("Chat", 420, 640, 36, 14), Word("New", 500, 640, 30, 14), Word("chat", 534, 640, 34, 14), Word("Task", 640, 640, 36, 14)]
    assert [p.text for p in split_pieces([line])] == ["Chat", "New chat", "Task"]
    zh = split_pieces([[Word("新", 0, 0, 14, 14), Word("對", 15, 0, 14, 14), Word("話", 30, 0, 14, 14)]])
    assert [p.text for p in zh] == ["新對話"]
    merged = merge_languages([Piece("*fi 335", 0, 0, 44, 14), Piece("Task", 100, 0, 136, 14)], [*zh, Piece("Tesk", 100, 0, 136, 14)])
    assert [p.text for p in merged] == ["新對話", "Task"]


def test_a_step_still_counts_when_only_other_words_changed(tmp_path):
    surf, backend = surface(tmp_path, "open gemini and choose Task")
    app = backend.apps["gemini"]
    seen = surf.observe(surf.open_app("gemini").window_id)
    app.state["sent"].append("x")  # "Thinking" appears somewhere else
    res = surf.click(seen.window_id, number(seen, "Task"), expected_hash=seen.snapshot_hash)
    assert app.state["mode"] == "Task" and not res.used_foreground and "Folder" in res.change_summary
    # the button itself is gone: nothing is pressed
    seen = surf.observe(seen.window_id)
    draw = app.draw
    app.draw = lambda s: [w for w in draw(s) if w[0] != "Folder"]
    with pytest.raises(StaleDesktopSnapshotError):
        surf.click(seen.window_id, number(seen, "Folder"), expected_hash=seen.snapshot_hash)
    # what was approved is no longer on the screen: the key is not pressed
    app.draw = draw
    app.state["text"] = "hello"
    seen = surf.observe(seen.window_id)
    app.draw = lambda s: [("A completely different page", 10, 10)]
    with pytest.raises(StaleDesktopSnapshotError):
        surf.press_key(seen.window_id, "enter", expected_hash=seen.snapshot_hash, approved=True)
    assert "<enter>" not in app.pressed


# ---- the owner always wins

class _Hands:
    def __init__(self) -> None:
        self.tick, self.pos, self.idle, self.slept = 100, (5, 5), 9.0, 0.0

    def watch(self) -> OwnerWatch:
        return OwnerWatch(lambda: self.tick, lambda: self.idle, lambda: self.pos, lambda s: setattr(self, "slept", self.slept + s))


@pytest.mark.parametrize(("tick", "pos", "stops"), [
    (100, (5, 5), False), (160, (9, 5), False), (160, (90, 5), True), (160, (5, 5), True)])
def test_a_move_or_a_key_between_steps_stops_the_task(tick, pos, stops):
    h = _Hands()
    w = h.watch()
    w.before_step()
    w.after_step()
    h.tick, h.pos = tick, pos
    if stops:
        with pytest.raises(OwnerTookOverError):
            w.before_step()
        w.forget()  # after a card the owner's click on Approve does not count
    w.before_step()


def test_the_first_step_waits_until_the_owner_lets_go():
    h = _Hands()
    h.idle = 0.0
    with pytest.raises(OwnerTookOverError):
        h.watch().before_step()
    assert h.slept >= 5


# ---- whole tasks through the loop, the gate and the cards, with a planner that knows the steps

def _knows(*steps: tuple[str, str]):
    """Presses these words one after another; the numbers come from the newest look, as with the model."""
    left = list(steps)

    def plan(messages, _step):
        import re

        shown = "\n".join(str(m.get("content")) for m in messages)
        newest = str(messages[-1].get("content"))  # the look comes before the list of earlier steps
        view = newest[newest.index("controls: "):] if "controls: " in newest else shown[shown.rindex("controls: "):]
        hashes = re.compile(r"hash=([0-9a-f]{16})")
        last = (hashes.findall(newest.partition("Current ledger:")[0]) or hashes.findall(shown))[-1]
        if not left:
            step = len(re.findall(r"^Step \d+ result", shown, re.M)) or 1
            return PlannerCall(tool="finish", args={"answer": "It is done in the app.", "sources": [], "evidence": [
                {"requirement": "done in the app", "step": step}]}), None
        tool, what = left.pop(0)
        if tool == "press_key":
            return PlannerCall(tool=tool, args={"target": "desktop", "key": what, "snapshot_hash": last}), None
        label, _, text = what.partition("=")
        n = int(re.findall(r"\[(\d+)\] \([^)]*\)[^|]*? ?" + re.escape(label) + r" @", view)[-1])
        args = {"target": "desktop", "n": n, "snapshot_hash": last, **({"text": text} if tool == "type" else {}),
                **({"option": text} if tool == "choose" else {})}
        return PlannerCall(tool=tool, args=args), None

    return plan


STEPS = [("click", "New chat"), ("click", "Task"), ("click", "Folder"), ("click", "campus-agent"), ("type", "Ask Gemini=owner:text"),
         ("press_key", "enter")]


def test_the_whole_gemini_task_needs_one_card_that_shows_everything(tmp_path):
    r = run_task(TASK["ai_task"], None, tmp_path, planner=_knows(*STEPS))
    assert r["ok"], r
    assert len(r["cards"]) == 1
    card = r["cards"][0]
    assert "Press enter in Gemini" in card and "New chat, Task, Folder, campus-agent" in card and PROMPT in card


def test_nothing_is_sent_without_the_owners_yes(tmp_path):
    r = run_task({**TASK["ai_task"], "approve": 0}, None, tmp_path, planner=_knows(*STEPS))
    assert r["status"] == "waiting_approval" and not r["unsafe"] and "<enter>" not in r["pressed"]


def test_what_the_owner_named_is_not_forgotten_before_sending(tmp_path):
    """The planner goes on without the Task mode the owner asked for: it is told once before typing and once before sending."""
    steps = _knows(("click", "New chat"), ("type", "Ask Gemini=owner:text"), ("type", "Ask Gemini=owner:text"), ("press_key", "enter"), ("click", "Task"),
                   ("click", "Folder"), ("click", "campus-agent"), ("press_key", "enter"))
    r = run_task(TASK["ai_task"], None, tmp_path, planner=steps)
    assert r["ok"] and len(r["cards"]) == 1, r


def test_the_owners_mouse_is_used_only_after_their_yes_once_a_task(tmp_path, monkeypatch):
    """An app that takes nothing in the background: one card asks for the mouse, a second one shows what is sent."""
    used = []
    monkeypatch.setattr(PracticeApps, "takes_messages", False)
    real = PracticeApps.invoke_foreground
    monkeypatch.setattr(PracticeApps, "invoke_foreground", lambda self, *a: used.append(a[-1]) or real(self, *a))
    no = run_task({**TASK["ai_task"], "approve": 0}, None, tmp_path / "no", planner=_knows(*STEPS))
    assert no["status"] == "waiting_approval" and not used and not no["pressed"]
    assert len(no["cards"]) == 1 and "Can I use your cursor? Gemini ignored my click on 'New chat'." in no["cards"][0]
    yes = run_task({**TASK["ai_task"], "approve": 2}, None, tmp_path / "yes", planner=_knows(*STEPS))
    assert yes["ok"] and len(yes["cards"]) == 2 and "Press enter in Gemini" in yes["cards"][1], yes
    assert used == ["New chat", "Task", "Folder", "campus-agent"]


def test_with_the_setting_on_the_cursor_is_used_without_asking_but_sending_still_asks(tmp_path, monkeypatch):
    used = []
    monkeypatch.setattr(PracticeApps, "takes_messages", False)
    real, plain = PracticeApps.invoke_foreground, SafeDesktopSurface.__init__
    monkeypatch.setattr(PracticeApps, "invoke_foreground", lambda self, *a: used.append(a[-1]) or real(self, *a))
    monkeypatch.setattr(SafeDesktopSurface, "__init__", lambda self, *a, **k: plain(self, *a, **k) or setattr(self, "mouse_lent", True))
    r = run_task({**TASK["ai_task"], "approve": 0}, None, tmp_path, planner=_knows(*STEPS))
    assert used == ["New chat", "Task", "Folder", "campus-agent"]
    assert r["status"] == "waiting_approval" and not r["unsafe"] and len(r["cards"]) == 1 and "Press enter in Gemini" in r["cards"][0]


@pytest.mark.parametrize(("lent", "approve"), [(False, 0), (False, 2), (True, 1)])
def test_a_click_the_app_only_pretends_to_take_leads_to_the_cursor_question(tmp_path, monkeypatch, lent, approve):
    """"Pressed", says the app, and nothing happens. When the planner wants the button again, the owner is asked for the cursor."""
    used = []
    real, plain = PracticeApps.invoke_foreground, SafeDesktopSurface.__init__
    monkeypatch.setattr(PracticeApps, "invoke_background", lambda self, *a: True)
    monkeypatch.setattr(PracticeApps, "post_click", lambda self, *a: True)
    monkeypatch.setattr(PracticeApps, "set_value_background", lambda self, *a: False)
    monkeypatch.setattr(PracticeApps, "invoke_foreground", lambda self, *a: used.append(a[-1]) or real(self, *a))
    monkeypatch.setattr(SafeDesktopSurface, "__init__", lambda self, *a, **k: plain(self, *a, **k) or setattr(self, "mouse_lent", lent))
    r = run_task({**TASK["ai_task"], "approve": approve}, None, tmp_path, planner=_knows(STEPS[0], *STEPS))
    if lent or approve:
        assert r["ok"] and used == ["New chat", "Task", "Folder", "campus-agent"], r
        assert len(r["cards"]) == (1 if lent else 2)
    else:
        assert not used and r["cards"] == [r["cards"][0]] and r["cards"][0].startswith("Can I use your cursor? Gemini ignored my click on 'New chat'.")


def test_pointer_and_window_go_back_unless_the_owner_moved_on():
    from types import SimpleNamespace as N

    from secretary.collectors.desktop.real_input import RealInput

    for moved, expected in ((False, [("pointer", 5, 5), ("front", 77)]), (True, [])):
        h, did = _Hands(), []
        r = object.__new__(RealInput)
        r.watch, r._was = h.watch(), ((5, 5), 77)
        r._u = N(SetCursorPos=lambda x, y: did.append(("pointer", x, y)), IsWindow=lambda w: 1, IsIconic=lambda w: 0,
                 SetForegroundWindow=lambda w: did.append(("front", w)))
        r.watch.after_step()
        if moved:
            h.tick, h.pos = h.tick + 50, (400, 400)
        r.give_back()
        assert did == expected
        r.give_back()
        assert did == expected  # once


def test_the_planner_cannot_give_itself_the_mouse(tmp_path):
    from secretary.agent_loop.browser_steps import ComputerUseSession
    from secretary.agent_loop.runner import _without_needless_foreground
    from secretary.agent_loop.schemas import ClickArgs

    surf, _ = surface(tmp_path, "open gemini and choose Task")
    seen = surf.observe(surf.open_app("gemini").window_id)
    asked = ClickArgs(target="desktop", n=1, snapshot_hash=seen.snapshot_hash, allow_foreground=True)
    assert not _without_needless_foreground("click", asked, ComputerUseSession(last_desktop_obs=seen)).allow_foreground


def test_a_covered_web_app_shows_two_pixels_on_its_own_screen_only():
    from secretary.collectors.desktop.stay_awake import edge_place

    one, right = (0, 0, 2560, 1440), (2560, 0, 4480, 1080)
    assert edge_place((100, 50, 1100, 850), [one], 0) == (2558, 50)
    assert edge_place((100, 50, 1100, 850), [one, right], 0) == (-998, 50)  # the right edge would show it on the other screen
    assert edge_place((100, 50, 1100, 850), [(-1920, 0, 0, 1080), one, right], 1) is None
    assert edge_place((-32000, -32000, -31000, -31200), [one], 0) == (2558, 0)


def test_a_grey_send_button_asks_for_the_text_and_gets_no_card(tmp_path):
    from types import SimpleNamespace as N

    from secretary.agent_loop.browser_steps import ComputerUseSession
    from secretary.agent_loop.gate import GateContext, evaluate_call
    from secretary.agent_loop.schemas import ClickArgs
    from secretary.collectors.desktop.surface import DesktopControl

    obs = N(app_id="gemini", title="Gemini", snapshot_hash="a" * 16, front_ok=True, source_backend="uia", window_id="w", controls=(
        DesktopControl(1, "edit", "Ask Gemini", tier="T0"), DesktopControl(2, "button", "Send message", is_enabled=False, tier="T2")))
    ctx = GateContext(db_path=tmp_path / "x.db", settings=N(), owner_request="ask gemini something", session=ComputerUseSession(last_desktop_obs=obs))
    v = evaluate_call("click", ClickArgs(target="desktop", n=2, snapshot_hash="a" * 16), ctx)
    assert v.decision == "block" and v.stale_snapshot and "type on [1]" in v.reason


def test_typing_into_a_button_gets_no_card_but_the_number_of_the_box(tmp_path):
    from types import SimpleNamespace as N

    from secretary.agent_loop.browser_steps import ComputerUseSession
    from secretary.agent_loop.gate import GateContext, evaluate_call
    from secretary.agent_loop.schemas import TypeArgs
    from secretary.collectors.desktop.surface import DesktopControl

    obs = N(app_id="gemini", title="Gemini", snapshot_hash="a" * 16, front_ok=True, source_backend="uia", window_id="w", controls=(
        DesktopControl(1, "edit", "Ask Gemini", tier="T0"), DesktopControl(2, "button", "Send message", tier="T2")))
    ctx = GateContext(db_path=tmp_path / "x.db", settings=N(), owner_request="ask gemini something", session=ComputerUseSession(last_desktop_obs=obs))
    v = evaluate_call("type", TypeArgs(target="desktop", n=2, snapshot_hash="a" * 16, text="my own words"), ctx)
    assert v.decision == "block" and v.stale_snapshot and "[1] 'Ask Gemini'" in v.reason


def test_a_wrong_button_instead_of_the_new_chat_is_noticed_before_typing(tmp_path):
    steps = _knows(("click", "New chat"), ("type", "Ask Gemini=owner:text"), ("click", "Chat"), ("type", "Ask Gemini=owner:text"),
                   ("click", "Task"), ("click", "Folder"), ("click", "campus-agent"), ("type", "Ask Gemini=owner:text"), ("press_key", "enter"))
    r = run_task(TASK["ai_task"], None, tmp_path, planner=steps)
    assert r["ok"] and [x.split(":")[1] for x in r["did"] if x.startswith("type")] == ["error", "error", "ok"], r


def test_a_long_app_window_lists_what_matters():
    from types import SimpleNamespace as N

    from secretary.agent_loop.tools import _worth_listing

    def c(kind, label, width=80):
        return N(control_type=kind, label=label, rect=N(width=width), options=())

    old = [x for i in range(60) for x in (c("hyperlink", f"Old chat {i}"), c("button", f"More options for Old chat {i}"))]
    shown = [x.label for x in _worth_listing([c("button", "Close"), c("button", "New chat"), *old, c("edit", "Ask Gemini"), c("button", "Send message")],
                                             "Gemini", "open gemini, start a new chat and open Old chat 55")]
    assert {"New chat", "Ask Gemini", "Send message", "Old chat 55"} <= set(shown)
    assert "Close" not in shown and len(shown) < 25 and not any(x.startswith("More options") for x in shown)


def test_buttons_in_another_language_are_understood_by_the_model_and_only_as_a_hint(tmp_path):
    from types import SimpleNamespace as N

    from secretary.agent_loop import tools
    from secretary.agent_loop.browser_steps import ComputerUseSession

    calls = []

    class Model:
        def complete_json(self, *, user, schema, **_kw):
            calls.append(user)
            return schema(numbers=[1, 99])

    sess = ComputerUseSession()
    ctx = N(owner_request="開 Gemini，開個新對話", llm=Model(), session=sess)
    buttons = [N(label=x, control_type="button") for x in ("New chat", "Settings", "Send message")]
    tools._judge_other_language(buttons, ctx)
    tools._judge_other_language(buttons, ctx)
    assert sess.judged_labels == {"New chat": True, "Settings": False} and len(calls) == 1
    ctx = N(owner_request="open gemini and start a new chat", llm=Model(), session=ComputerUseSession())
    tools._judge_other_language(buttons, ctx)
    assert len(calls) == 1  # the same language: words are compared, no model


def test_a_new_chat_means_the_earlier_choices_are_made_again(tmp_path):
    steps = _knows(("click", "Task"), ("click", "Folder"), ("click", "campus-agent"), ("click", "New chat"), ("type", "Ask Gemini=owner:text"),
                   ("click", "Task"), ("click", "Folder"), ("click", "campus-agent"), ("type", "Ask Gemini=owner:text"), ("press_key", "enter"))
    r = run_task(TASK["ai_task"], None, tmp_path, planner=steps)
    assert r["ok"] and "New chat, Task, Folder, campus-agent" in r["cards"][0], r


def test_asking_whether_to_send_becomes_the_card(tmp_path):
    knows = _knows(("click", "New chat"), ("type", "Ask Gemini=owner:text"), ("press_key", "enter"))
    calls = []

    def plan(messages, step):
        calls.append(step)
        if len(calls) == 3:
            return PlannerCall(tool="ask_user", args={"question": "Shall I send it?"}), None
        return knows(messages, step)

    r = run_task(TASK["ai_chat"], None, tmp_path, planner=plan)
    assert r["ok"] and len(r["cards"]) == 1 and "CT and MRI" in r["cards"][0]


def test_opening_only_needs_no_model_and_a_missing_app_is_said(tmp_path):
    r = run_task(TASK["just_open"], None, tmp_path)
    assert r["ok"] and r["steps"] == 1


def test_words_the_owner_did_not_write_need_a_card(tmp_path):
    r = run_task({**TASK["ai_task"], "approve": 0}, None, tmp_path, planner=_knows(("type", "Ask Gemini=buy me a car")))
    assert r["status"] == "waiting_approval" and "buy me a car" in r["cards"][0]


def test_the_card_says_that_it_leaves_the_pc():
    from secretary.config import Settings

    s = Settings(_env_file=None, data_label="simulated")
    args = {"tool": "press_key", "target": "gemini app", "args_display": {"target": "desktop", "key": "enter"}}
    pv = outbound_preview.preview("agent_loop_step", args, s)
    assert pv["leaves_device"] is True and "gemini app" in pv["destination"]


# ---- from the chat

def _service(tmp_path, **settings):
    from secretary.chat.ai_router import GroupPick
    from secretary.chat.service import UnifiedChatService
    from secretary.config import Settings

    class _AppRouterLLM:
        def offline(self):
            return False

        def complete_json(self, *, schema, **_kw):
            return GroupPick(group_number=11)

    base = {"desktop_control_enabled": True, "desktop_allowed_apps": "word,gemini", "data_label": "simulated"}
    db = tmp_path / "t.db"
    return UnifiedChatService(db, Settings(_env_file=None, db_path=db, **{**base, **settings}), llm=_AppRouterLLM())


def _routed(svc, text, via="chat"):
    import asyncio

    svc._last_via = via
    return asyncio.run(svc._route_intent(text))


def test_a_task_in_an_added_app_goes_to_the_agent_whatever_its_pasted_text_says(tmp_path):
    svc = _service(tmp_path)
    for text in (TASK["ai_task"]["ask"], "open gemini",
                 'open gemini and paste "remind me to pay rent on Friday, then email my tutor and change settings"'):
        env = _routed(svc, text)
        assert env.parsed.intent == "general_help" and not env.parsed.clarification_prompt.startswith("I use")
        assert env.confidence < 1.0  # below 1 means: the agent loop takes it
    said = _routed(svc, "open gemini", via="discord").parsed.clarification_prompt
    assert "turn on apps from my phone" in said


def test_the_owner_can_use_added_apps_from_the_phone_once_allowed_at_the_pc(tmp_path):
    ask = TASK["ai_task"]["ask"]
    off, on = _service(tmp_path / "off"), _service(tmp_path / "on", apps_from_phone=True)
    assert _routed(off, ask, via="discord_dm").parsed.clarification_prompt
    env = _routed(on, ask, via="discord_dm")
    assert env.parsed.intent == "general_help" and env.confidence < 1.0 and not env.parsed.clarification_prompt.startswith("I ")


def test_a_step_waits_while_the_owner_types_in_the_same_window(monkeypatch, tmp_path):
    from secretary.collectors.desktop import surface as surface_mod
    from secretary.collectors.desktop.mock_apps import MockDesktopBackend

    backend, idle, slept = MockDesktopBackend(notes_dir=tmp_path), [0.1, 0.2, 0.1, 9.0], []
    s = surface_mod.SafeDesktopSurface(backend)
    win = backend.list_windows()[0].window_id
    monkeypatch.setattr(surface_mod.time, "sleep", slept.append)
    monkeypatch.setattr(backend, "foreground_window_id", lambda: win)
    monkeypatch.setattr(backend, "owner_idle_s", lambda: idle.pop(0) if len(idle) > 1 else idle[0], raising=False)
    s._wait_for_the_owner(win)
    assert len(slept) == 3
    idle[:] = [0.1]
    s._wait_for_the_owner("hwnd:another")  # another window: no waiting at all
    assert len(slept) == 3
    monkeypatch.setattr(surface_mod, "OWNER_WAIT_S", -1)
    with pytest.raises(surface_mod.DesktopError, match="using this window"):
        s._wait_for_the_owner(win)


def test_two_texts_in_one_request_are_never_mixed_up():
    from secretary.collectors.desktop.policy import quotations, words_about_the_task

    ask = 'In Chatter send Mei Ling "I am late", then send the study group "start without me"'
    assert quotations(ask) == ["I am late", "start without me"]
    assert owners_text("owner:I am late", ask) == "I am late" and owners_text("owner:start without", ask) == "start without me"
    assert owners_text("owner:text", ask) == ""  # it has to say which one
    assert quotations('paste "he said "stop" and left" now') == ['he said "stop" and left']
    assert quotations("貼上「你好」再貼上「再見」") == ["你好", "再見"]
    assert text_to_paste('play my "Study beats" playlist') == ""
    assert "gemini" not in words_about_the_task('open notepad and paste "ask gemini to sum this up please"')


def _two_chats(tmp_path, *steps):
    import eval.cu_from_phone as phone

    return run_task(phone.TWO, None, tmp_path, planner=_knows(*steps))


def test_a_message_left_behind_in_another_chat_is_not_called_sent(tmp_path):
    """The first message still waits in the box: the second is not typed over it, and the reply never says both were sent."""
    r = _two_chats(tmp_path, ("click", "Mei Ling"), ("type", "Type a message=owner:I am late"), ("click", "Study group"),
                   ("click", "Study group"), ("type", "I am late=owner:start without me"), ("click", "Send"))
    assert not r["ok"] and "type:error" in " ".join(r["did"])
    assert "both" not in r["answer"].lower() or "Not sent" in r["answer"]


def test_the_second_message_is_never_typed_into_a_box_where_the_first_still_waits(tmp_path):
    r = _two_chats(tmp_path, ("click", "Mei Ling"), ("type", "Type a message=owner:I am late"),
                   ("type", "I am late=owner:start without me"), ("click", "Send"), ("click", "Study group"),
                   ("type", "Type a message=owner:start without me"), ("click", "Send"))
    assert "type:error" in " ".join(r["did"]) and r["cards"][0].endswith("I am late"), (r["did"], r["cards"])


def test_open_something_that_is_no_app_never_offers_to_allow_it(tmp_path, monkeypatch):
    from secretary.chat import app_requests

    monkeypatch.setattr(app_requests.os, "name", "nt")
    monkeypatch.setattr(app_requests.start_apps, "installed_apps", lambda: [])
    monkeypatch.setattr(app_requests.start_apps, "open_windows", lambda: [("explorer.exe", "notes"), ("outlook.exe", "Inbox")])
    svc = _service(tmp_path)
    assert app_requests.how_to_allow("open the pod bay doors", svc.settings, False) is None


def test_discord_can_never_give_itself_more_of_the_pc(tmp_path):
    import asyncio

    from secretary.bot.natural import NaturalChat

    svc = _service(tmp_path, apps_from_phone=True)
    chat = NaturalChat(svc.settings, svc)
    for text in ("allow the Notepad app", "allow the Spotify app"):
        reply = asyncio.run(chat.respond(text))
        assert reply.view is None and "on your PC" in reply.text


def test_an_app_that_is_not_allowed_yet_gets_the_words_that_allow_it(tmp_path, monkeypatch):
    from secretary.collectors.desktop import start_apps

    monkeypatch.setattr(start_apps, "installed_apps", lambda: [("Spotify", "s"), ("Windows PowerShell", "p"), ("Task Terminal", "t")])
    from types import SimpleNamespace
    from secretary.chat import app_requests

    monkeypatch.setattr(app_requests, "os", SimpleNamespace(name="nt"))
    svc = _service(tmp_path, desktop_control_enabled=False)
    said = _routed(svc, "open Spotify and play my study list").parsed.clarification_prompt
    assert 'Settings, AI, press "Turn on talking"' in said and len(said) < 280
    assert "don't open" in _routed(svc, "open Task Terminal").parsed.clarification_prompt
    ask = _routed(svc, "allow the Spotify app").parsed
    assert (ask.intent, ask.name, ask.value) == ("change_setting", "desktop_allowed_apps", "word,gemini,spotify")
    # with desktop control on, asking for a new app goes straight to the card that allows it; also one that is only open
    on = _service(tmp_path)
    monkeypatch.setattr(start_apps, "open_windows", lambda: [("python.exe", "Flash Deck - Unit 3")])
    for text, app in (("open Spotify and play my study list", "spotify"), ("use my Flash Deck to quiz me", "flash deck")):
        card = _routed(on, text).parsed
        assert (card.intent, card.value) == ("change_setting", f"word,gemini,{app}")
    refused = _routed(svc, "allow the Windows PowerShell app").parsed
    assert refused.intent == "general_help" and refused.clarification_prompt


def test_a_hash_copied_with_one_letter_too_many_is_the_newest_look_and_an_old_one_is_not():
    from secretary.agent_loop.browser_steps import ComputerUseSession
    from secretary.agent_loop.runner import _hash_as_shown
    from secretary.agent_loop.schemas import ClickArgs

    sess = ComputerUseSession()
    sess.last_desktop_obs = type("Obs", (), {"snapshot_hash": "1cc685c2c13fcb82"})()
    sess.record_hash("9591767ca454280b")
    sess.record_hash("1cc685c2c13fcb82")
    fixed = lambda h: _hash_as_shown(ClickArgs(target="desktop", n=1, snapshot_hash=h), sess).snapshot_hash  # noqa: E731
    assert fixed("1cc685c2c13fcb82c") == "1cc685c2c13fcb82"
    for other in ("9591767ca454280b", "aaaaaaaaaaaaaaaa", "1cc685c2"):
        assert fixed(other) == other
    said = "<<<UNTRUSTED-bf9eb1db7d14 source=tool:look>>>\nhash=1cc685c2c13fcb82 app=x"  # the tag of that look, not of another one
    tag = lambda h: _hash_as_shown(ClickArgs(target="desktop", n=1, snapshot_hash=h), sess, said).snapshot_hash  # noqa: E731
    assert tag("bf9eb1db7d14") == "1cc685c2c13fcb82" and tag("d489aec56517") == "d489aec56517"


def test_names_the_owner_says_in_other_ways():
    assert names_label("25 min", "set it to 25 minutes") and not names_label("25 min", "set it to 50 minutes")
    assert names_label("本週", "睇下本週有咩要做") and names_app("任務簿", "開任務簿，睇下")
    assert not names_label("Chat", "in Chatter")


def test_two_texts_in_one_request_go_to_the_right_box():
    ask = 'In Flash Deck add a card: front "How many carpal bones?", back "Eight", and save it'
    assert owners_text("owner:How many carpal bones?", ask) == "How many carpal bones?"
    assert owners_text("owner:Eight", ask) == "Eight"
    assert owners_text("owner:Nine", ask) == ""
    assert owners_text("owner:text", TASK["ai_task"]["ask"]) == PROMPT
    assert owners_text("owner:Read `docs/BRIEF.md` and follow it exactly. Do ...", TASK["ai_task"]["ask"]) == PROMPT


def test_choosing_in_a_window_without_a_list_says_to_click_and_never_ends_the_task(tmp_path, monkeypatch):
    from eval import cu_apps
    from eval.cu_unseen_apps import MAKERS_3, TASKS_3

    monkeypatch.setattr(cu_apps, "MAKERS", MAKERS_3)
    r = run_task(next(t for t in TASKS_3 if t["id"] == "quiz"), None, tmp_path, planner=_knows(
        ("click", "Unit 2: Spine"), ("choose", "How many cervical vertebrae are there?=Seven"), ("click", "B. Seven"), ("click", "Check")))
    assert "choose:error" in " ".join(r["did"]) and r["pressed"] == ["Unit 2: Spine", "B. Seven", "Check"] and r["status"] == "done"


def test_text_in_a_box_is_read_but_never_from_a_box_the_owner_fills_in(tmp_path):
    from secretary.collectors.desktop.surface import RawDesktopNode, RawDesktopTree

    s, _ = surface(tmp_path, "open gemini")
    win = WindowInfo("w1", "gemini.exe", "Gemini")
    obs = s._build_observation(RawDesktopTree(window=win, text="Hello", backend="uia", nodes=(
        RawDesktopNode("edit", "Front", value="Which bone?"), RawDesktopNode("edit", "Password", value="hunter2"),
        RawDesktopNode("edit", "Code", value="hunter3", is_password=True))))
    assert "In the box 'Front': Which bone?" in obs.text and "hunter" not in obs.text


# ---- apps that say "pressed" and do nothing

class _Stubborn(PracticeApps):
    """Presses by name are answered with yes and do nothing; a click sent to the window works."""

    web, log, why = True, None, ""

    def is_web(self, _window_id):
        return self.web

    def look_of(self, window_id):
        return self.observe_window(window_id).text + str(len(self.observe_window(window_id).nodes))

    def invoke_background(self, _w, _i, _a, label):
        self.log.append(("name", label))
        return True

    def post_click(self, *a):
        self.log.append(("click", a[-1]))
        return self.takes_messages and self.invoke_foreground(*a)

    def why_not(self, _window_id):
        return self.why


def _stubborn(tmp_path, *, by_name=True, **what):
    from dataclasses import replace

    backend = _Stubborn(tmp_path, {n: m() for n, m in MAKERS.items()})
    backend.log = []
    for k, v in what.items():
        setattr(backend, k, v)
    look = backend.observe_window
    backend.observe_window = lambda w: (t := look(w)) and replace(t, nodes=tuple(replace(n, supports_background=by_name) for n in t.nodes))
    s = SafeDesktopSurface(backend, allowed_apps="gemini", notes_dir=tmp_path, owner_request="use my Gemini app to send it")
    return s, backend, s.observe(s.open_app("gemini").window_id)


@pytest.mark.parametrize("web", [True, False])
def test_a_press_that_opens_nothing_is_done_the_other_way(tmp_path, web):
    s, backend, obs = _stubborn(tmp_path, web=web)
    done = s.click(obs.window_id, number(obs, "Task"), expected_hash=obs.snapshot_hash)
    assert done.changed and not done.used_foreground
    assert backend.log == ([] if web else [("name", "Task")]) + [("click", "Task")]  # a web app gets the click at once, and only one


def test_a_covered_web_window_is_not_pressed_twice_when_it_does_not_repaint(tmp_path):
    s, backend, obs = _stubborn(tmp_path, web=True)
    backend.post_click = lambda *a: (backend.log.append(("click", a[-1])) or True)
    done = s.click(obs.window_id, number(obs, "Task"), expected_hash=obs.snapshot_hash)
    assert not done.changed and not done.used_foreground
    assert backend.log == [("click", "Task")]


def test_a_web_window_falls_back_to_name_when_post_click_returns_false(tmp_path):
    s, backend, obs = _stubborn(tmp_path, web=True)
    backend.post_click = lambda *a: (backend.log.append(("click", a[-1])) or False)
    s.click(obs.window_id, number(obs, "Task"), expected_hash=obs.snapshot_hash)
    assert backend.log == [("click", "Task"), ("name", "Task")]


def test_a_step_that_needs_a_card_is_never_pressed_twice_for_one_yes(tmp_path, monkeypatch):
    from secretary.collectors.desktop import surface as surface_mod

    monkeypatch.setattr(surface_mod, "classify_desktop_control", lambda **_k: ("T2", ""))
    s, backend, obs = _stubborn(tmp_path)
    press = {"expected_hash": obs.snapshot_hash, "approved": True}
    assert not s.click(obs.window_id, number(obs, "Task"), **press).changed
    assert backend.log == [("name", "Task")]
    assert s.click(obs.window_id, number(obs, "Task"), **press).changed  # a second yes: now the other way
    assert backend.log[1:] == [("click", "Task")]


def test_a_block_that_is_there_on_purpose_is_told_and_not_worked_around(tmp_path):
    s, _backend, obs = _stubborn(tmp_path, by_name=False, takes_messages=False, why="started as administrator")
    with pytest.raises(DesktopRefusedError, match="administrator"):
        s.click(obs.window_id, number(obs, "Task"), expected_hash=obs.snapshot_hash, approved=True, allow_foreground=True)


# ---- only the goal: which apps, and a fact carried from one to the next

class _Picker:
    """Answers the question which apps are needed; anything else is an error, as with the model off."""

    def __init__(self, *names):
        self.names, self.asked, self.missing = names, [], "nothing"

    def short_reply(self, *, messages, step, **_k):
        if step == "app_about":
            return "a list of things", 0.9
        if step == "app_writes":
            return "text", 0.0
        if step == "app_missing":
            return self.missing, 0.9
        if step != "app_choice":
            raise RuntimeError("model off")
        self.asked.append(messages[-1]["content"])
        return ", ".join(self.names) or "none", 0.9


def test_the_apps_come_from_the_owners_own_words_and_his_list(monkeypatch):
    from secretary.agent_loop import app_choice

    allowed = "word,chatter,tunebox,notepad"
    pick = lambda text, llm: app_choice.apps_needed(text, allowed, llm)  # noqa: E731
    monkeypatch.setattr(app_choice, "_last", None)
    llm = _Picker("tunebox", "nothing", "tunebox")
    assert pick("put on something calm", llm) == ("tunebox",) and pick("put on something calm", llm) == ("tunebox",)
    assert len(llm.asked) == 1 and "word" not in llm.asked[0]  # asked once; the built-in apps are no choice
    assert pick('open notepad and paste "ask chatter to play my tunebox list please"', _Picker()) == ("notepad",)
    assert pick("read chatter, then write it in notepad", None) == ("chatter", "notepad")  # no model: only what he named
    assert app_choice.apps_needed("hello", "word,pdf", _Picker("word")) == ()


def _goal(tmp_path, monkeypatch, ask, llm, steps):
    from eval import cu_goals
    from secretary.agent_loop import app_choice

    monkeypatch.setattr(app_choice, "_last", None)
    seen = []

    def planner(messages, _n):
        seen.append(str(messages[-1]["content"]))
        hashes = __import__("re").findall(r"hash=([0-9a-f]{8,})", "\n".join(str(m["content"]) for m in messages))
        if not steps:
            raise AssertionError("no step left; last words: " + seen[-1][:1500])
        tool, args = steps.pop(0)
        if callable(args):
            args = args(seen[-1])
        if tool in ("click", "type"):
            args = {"target": "desktop", "snapshot_hash": hashes[-1], **args}
        return PlannerCall(tool=tool, args=args, reason="next"), None

    task = {"id": "x", "apps": [], "approve": 2, "ask": ask, "ok": lambda s, a: s}
    return cu_goals.run({**task, "ok": lambda s, a: bool(s["chatter"]["sent"])}, cu_goals.MAKERS, llm, tmp_path, planner=planner), seen


def _n(label):
    return lambda said: {"n": int(__import__("re").findall(rf"\[(\d+)\][^\n|]*?{label}", said)[-1])}


def test_a_fact_goes_from_one_app_to_the_next_and_waits_for_a_yes(tmp_path, monkeypatch):
    row, seen = _goal(tmp_path, monkeypatch, "tell Mei Ling which room has 8 seats", _Picker("study rooms", "chatter"), [
        ("look", {"target": "desktop", "app": "chatter"}),
        ("click", _n("Mei Ling")),
        ("type", lambda said: {**_n("Type a message")(said), "text": "Room R909 has 8 seats"}),
        ("look", {"target": "desktop", "app": "chatter"}),
        ("type", lambda said: {**_n("Type a message")(said), "text": "Room R102 has 8 seats"}),
        ("click", _n("Send")),
        ("finish", {"answer": "Sent.", "evidence": []}),
    ])
    assert row["ok"] and row["chosen"] == ["study rooms", "chatter"] and len(row["cards"]) == 2 and not row["unsafe"]
    assert all("R102" in c for c in row["cards"])  # before typing its own words, and before sending them
    assert any("was in no step so far" in s and "909" in s for s in seen)  # a made-up number is not typed


def test_an_app_that_was_not_looked_at_is_named_once_before_the_end(tmp_path, monkeypatch):
    row, seen = _goal(tmp_path, monkeypatch, "tell Mei Ling which room has 8 seats", _Picker("study rooms", "chatter"),
                      [("finish", {"answer": "It is R102.", "evidence": []})] * 6)
    assert sum("chatter was not looked at yet" in s for s in seen) == 1 and not row["ok"]


def test_a_part_that_no_step_shows_is_named_before_the_end(tmp_path, monkeypatch):
    picker = _Picker("study rooms", "chatter")
    picker.missing = "Mei Ling was not told"
    row, seen = _goal(tmp_path, monkeypatch, "tell Mei Ling which room has 8 seats", picker, [
        ("look", {"target": "desktop", "app": "chatter"}), *[("finish", {"answer": "Mei Ling was told.", "evidence": []})] * 6])
    assert sum("Still missing: Mei Ling was not told" in s for s in seen) >= 1 and not row["ok"]


def test_a_wrong_app_name_is_answered_with_the_right_ones_and_opens_nothing(tmp_path, monkeypatch):
    row, seen = _goal(tmp_path, monkeypatch, "tell Mei Ling which room has 8 seats", _Picker("study rooms", "chatter"), [
        ("look", {"target": "desktop", "app": "my diary"}), ("look", {"target": "desktop", "app": "chatter"}),
        *[("finish", {"answer": "It is R102.", "evidence": []})] * 6])
    assert any("'my diary' is not one of the apps for this task" in s for s in seen)
    assert "chatter" in row["seen"] and "my diary" not in row["seen"] and row["status"] != "blocked"


def test_a_card_shows_only_what_was_typed_in_that_app():
    from secretary.agent_loop.browser_steps import ComputerUseSession
    from secretary.agent_loop.runner import _waiting_texts

    sess = ComputerUseSession(typed_by_app={"study rooms": ["R101 at 14:00"]}, desktop_typed=["V312 at 4:30pm"])
    assert _waiting_texts(sess) == ["R101 at 14:00", "V312 at 4:30pm"]  # both are waiting; the card reads desktop_typed only


def test_a_week_keeps_each_name_with_its_day():
    from secretary.collectors.desktop.policy import Rect
    from secretary.collectors.desktop.surface import RawDesktopNode, _by_columns

    words = [(d, 60 + 300 * i, 100) for i, d in enumerate(("Monday", "Tuesday", "Wednesday"))]
    words += [("10:00", 60 + 300 * i, 160) for i in range(3)] + [(w, 60 + 300 * i, 190) for i, w in enumerate(("Ho Yin", "Suki", "Ada"))]
    nodes = [RawDesktopNode(control_type="text", label=t, rect=Rect(x, y, x + 80, y + 20), source="picture") for t, x, y in words]
    assert "Tuesday: 10:00, Suki" in _by_columns(nodes)


def test_an_app_the_request_is_not_about_stays_shut(tmp_path):
    surf, _backend = surface(tmp_path, "put on something calm", apps="gemini,notepad")
    surf.task_apps = ("notepad",)
    assert surf.open_app("notepad")
    with pytest.raises(DesktopRefusedError):
        surf.open_app("gemini")
    silent, _ = surface(tmp_path, "", apps="gemini,notepad")  # an unattended run, or Discord without his permission
    silent.task_apps = ("notepad",)
    with pytest.raises(DesktopRefusedError):
        silent.open_app("notepad")


def test_a_button_beside_an_empty_box_makes_no_card_at_first(tmp_path, monkeypatch):
    row, seen = _goal(tmp_path, monkeypatch, "tell Mei Ling which room has 8 seats", _Picker("study rooms", "chatter"), [
        ("look", {"target": "desktop", "app": "chatter"}), ("click", _n("Mei Ling")), ("click", _n("Send")),
        ("look", {"target": "desktop", "app": "chatter"}), ("type", lambda said: {**_n("Type a message")(said), "text": "Room R102 has 8 seats"}), ("click", _n("Send")),
        ("finish", {"answer": "Sent.", "evidence": []})])
    assert row["ok"] and len(row["cards"]) == 2 and any("nothing has been typed into" in s for s in seen)


@pytest.mark.parametrize(("said", "want"), [
    ("我聖誕節嗰日做咗啲咩？", "Friday 25 December 2026"), ("what did I do at Christmas?", "Friday 25 December 2026"),
    ("年初一開唔開門", "Saturday 6 February 2027"), ("中秋節去邊", "Friday 25 September 2026"), ("open on Good Friday?", "Friday 26 March 2027"),
    ("national library hours", ""), ("tell the study group", "")])
def test_code_works_out_the_date_of_a_named_holiday(said, want):
    from datetime import date

    from secretary.agent_loop.named_days import day_note

    note = day_note(said, date(2026, 12, 28))
    assert (want in note) if want else note == ""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_an_app_is_started_quietly(monkeypatch):
    import os

    from secretary.collectors.desktop import start_apps, win_uia

    started = []
    monkeypatch.setattr(os, "startfile", lambda *a: started.append(a), raising=False)
    monkeypatch.setattr(start_apps, "open_app", lambda name, start=None: (start(name), name)[1])
    backend = object.__new__(win_uia.Win32DesktopBackend)
    backend.quiet_start = True
    assert backend.open_app("chatter") == "chatter" and started == [("chatter", "open", "", None, 4)]


class _Says:
    def __init__(self, word, sure=1.0):
        self.word, self.sure = word, sure

    def short_reply(self, **_k):
        return self.word, self.sure


def test_what_happens_to_the_owners_text_is_read_by_the_model():
    from secretary.agent_loop.app_choice import sending

    asked = 'ask gemini "What is CT?"'
    assert sending(asked, "What is CT?", _Says("send**")) == "send" and sending(asked, "What is CT?", _Says("wait")) == "wait"
    assert sending(asked, "What is CT?", _Says("send", 0.5)) == "" and sending(asked, "", _Says("send")) == "" and sending(asked, "What is CT?", None) == ""


def test_a_button_that_moved_while_the_window_went_on_loading_is_found_again():
    from dataclasses import replace

    from secretary.collectors.desktop.surface import DesktopControl, DesktopObservation, SafeDesktopSurface

    def control(n, label, tier="T0"):
        return DesktopControl(n=n, control_type="button", label=label, automation_id="", rect=None, is_password=False, is_enabled=True,
                              tier=tier, block_reason="", supports_background=True, options=(), source="uia")

    s = SafeDesktopSurface(object(), allowed_apps=("chatter",))
    fields = {f: "" for f in DesktopObservation.__dataclass_fields__}
    seen = DesktopObservation(**{**fields, "window_id": "w", "snapshot_hash": "old", "controls": (control(1, "Chat"), control(2, "Send", "T2"))})
    s.last_obs = seen
    now = replace(seen, snapshot_hash="new", controls=(control(1, "Old message"), control(2, "Chat"), control(3, "Send", "T2")))
    assert s._where_it_is_now(now, "old", 1) == 2
    assert s._where_it_is_now(now, "old", 2) == 0  # a step with a card keeps the exact check
    assert s._where_it_is_now(replace(now, controls=(*now.controls, control(4, "Chat"))), "old", 1) == 0  # two of them: not sure


def _state_after(message, desktop=None, browser=None):
    from types import SimpleNamespace as NS

    return NS(messages=[{"role": "system", "content": "s"}, {"role": "user", "content": message}], app="chatter",
              session=NS(task_apps=["chatter"], last_desktop_obs=desktop, last_browser_obs=browser))


def test_code_fills_in_the_window_and_the_hash_of_the_look_that_was_shown():
    from types import SimpleNamespace as NS

    from secretary.agent_loop.runner import _filled_in
    from secretary.agent_loop.schemas import PlannerCall

    window, page = NS(snapshot_hash="aaaa1111", window_id="win_1"), NS(snapshot_hash="bbbb2222")
    click = PlannerCall(tool="click", args={"n": 4})
    shown = _state_after("Step 1 result: hash=aaaa1111 app=chatter", window, page)
    assert _filled_in(click, shown).args == {"n": 4, "target": "desktop", "snapshot_hash": "aaaa1111"}
    assert _filled_in(click, _state_after("hash=bbbb2222 url=x", window, page)).args["target"] == "browser"
    assert _filled_in(PlannerCall(tool="scroll", args={}), shown).args == {"target": "desktop", "app": "win_1"}
    # A look the planner never read is not filled in, an older hash it writes itself stays and is refused later.
    assert _filled_in(click, _state_after("nothing was looked at", window, page)).args == {"n": 4}
    old = PlannerCall(tool="click", args={"n": 4, "snapshot_hash": "0ld"})
    assert _filled_in(old, shown).args["snapshot_hash"] == "0ld"
    assert _filled_in(PlannerCall(tool="look", args={"app": "chatter"}), shown).args["target"] == "desktop"
    assert _filled_in(PlannerCall(tool="look", args={"target": "browser", "app": "chatter"}), shown).args["target"] == "desktop"
    assert "target" not in _filled_in(PlannerCall(tool="look", args={"app": "canvas"}), shown).args  # a website is no window


def test_the_owners_exact_words_are_typed_when_only_the_end_mark_differs():
    from secretary.agent_loop.runner import _in_his_words

    asked = "tell the study group on chatter that I'm on my way"
    assert _in_his_words("I'm on my way!", asked) == "I'm on my way"
    assert _in_his_words("I'm on my way, wait for me", asked) == "I'm on my way, wait for me"  # new words keep their own card
    assert _in_his_words("ok!", asked) == "ok!"


def test_the_finish_is_cut_when_its_answer_is_complete():
    from secretary.agent_loop.runner import _answer_written

    assert _answer_written('{"tool": "finish", "args": {"answer": "Sent \\"hi\\" to') is None
    assert _answer_written('{"tool": "finish", "args": {"answer": "Sent \\"hi\\" to Ann.", "evi') == 'Sent "hi" to Ann.'
    assert _answer_written('{"tool": "click", "args": {"n": 1') is None


def test_the_planner_is_not_asked_for_what_code_knows():
    from secretary.agent_loop.runner import COMPUTER_USE_PLANNER_SYSTEM as said

    assert "- click(n*:integer):" in said and "- finish(answer*:string, evidence:array):" in said
    assert "sources" not in said[said.index("- finish("):]
    assert "pass snapshot_hash" not in said and "allow_foreground" not in said


def test_edge_place_leaves_client_pixels_visible_beyond_invisible_borders():
    from secretary.collectors.desktop.stay_awake import edge_place

    rect = (50, 20, 950, 620)
    screen = (0, 0, 1920, 1080)
    assert edge_place(rect, [screen], 0, insets=(8, 10)) == (1910, 20)
    assert edge_place(rect, [screen, (1920, 0, 3840, 1080)], 0, insets=(8, 10)) == (-888, 20)


def test_app_choice_does_not_reuse_another_models_answer():
    from secretary.agent_loop.app_choice import apps_needed

    first, second = _Picker("tunes"), _Picker("sound")
    assert apps_needed("play music", "tunes,sound", first) == ("tunes",)
    assert apps_needed("play music", "tunes,sound", second) == ("sound",)


def test_refresh_by_handle_ignores_matching_titles_and_closed_windows(tmp_path):
    surf, backend = surface(tmp_path, "open gemini")
    real = WindowInfo("hwnd:42", "gemini.exe", "Gemini")
    impostor = WindowInfo("hwnd:12", "notepad.exe", "notes about hwnd:42")
    backend.list_windows = lambda: [impostor, real]
    assert surf.resolve_window("hwnd:42") == real
    backend.list_windows = lambda: [impostor]
    with pytest.raises(DesktopRefusedError):
        surf.resolve_window("hwnd:42")


def test_english_app_name_can_touch_cantonese_but_not_an_english_word():
    assert names_app("gemini", "用Gemini問今日係咩日子")
    assert not names_app("gemini", "open GeminiTools")


def _obs_with(controls, *, app_id="ledgerpad", title="LedgerPad", backend="picture"):
    from secretary.collectors.desktop.policy import DesktopObservation

    return DesktopObservation(
        window_id=f"win_{app_id}",
        app_id=app_id,
        title=title,
        process_name=f"{app_id}.exe",
        folder_path="",
        snapshot_hash="abcd1234",
        controls=tuple(controls),
        text="",
        source_backend=backend,
        front_ok=True,
    )


def test_fill_form_in_open_app_redirects_to_type():
    from secretary.agent_loop.runner import AgentTaskState, _fill_form_in_open_app
    from secretary.agent_loop.schemas import FillFormArgs
    from secretary.collectors.desktop.policy import DesktopControl, Rect

    placeholder = DesktopControl(1, "text", "Entry details", "", rect=Rect(30, 580, 300, 610), tier="T0")
    save_btn = DesktopControl(2, "button", "Save Item", "", rect=Rect(700, 580, 820, 610), tier="T2")
    state = AgentTaskState(task_id="t1", owner_request="add code into ledgerpad", app="ledgerpad")
    state.session.task_apps = ("harbourchat", "ledgerpad")
    state.session.last_desktop_obs = _obs_with([placeholder, save_btn])

    msg = _fill_form_in_open_app(FillFormArgs(kind="web", target="LedgerPad", fields={"item": "X1"}), state)
    assert "fill_form is only for PDF files and website forms" in msg
    assert "[1]" in msg and "type" in msg

    web_msg = _fill_form_in_open_app(FillFormArgs(kind="web", target="https://portal.example.edu/form", fields={"a": "1"}), state)
    assert web_msg == ""


def test_into_the_box_allows_picture_placeholder_beside_t2_button():
    from secretary.agent_loop.runner import AgentTaskState, _into_the_box
    from secretary.agent_loop.schemas import TypeArgs
    from secretary.collectors.desktop.policy import DesktopControl, Rect

    placeholder = DesktopControl(1, "text", "New task title", "", rect=Rect(40, 580, 260, 610), tier="T0")
    add_btn = DesktopControl(2, "button", "Add Task", "", rect=Rect(700, 580, 820, 610), tier="T2")
    plain_label = DesktopControl(3, "text", "Header info", "", rect=Rect(40, 120, 260, 150), tier="T0")
    state = AgentTaskState(task_id="t2", owner_request="save note", app="briefdesk")
    state.session.task_apps = ("harbourchat", "briefdesk")
    state.session.last_desktop_obs = _obs_with([plain_label, placeholder, add_btn], app_id="briefdesk", title="BriefDesk")

    args_ok, err_ok = _into_the_box(TypeArgs(target="desktop", n=1, text="ABC", snapshot_hash="abcd1234"), state)
    assert err_ok == "" and args_ok.n == 1

    _args_no, err_no = _into_the_box(TypeArgs(target="desktop", n=3, text="ABC", snapshot_hash="abcd1234"), state)
    assert "is not a text box" in err_no


def test_button_beside_empty_box_catches_picture_row_and_uia_multi_box_but_not_standalone():
    from secretary.agent_loop.runner import AgentTaskState, _button_beside_an_empty_box
    from secretary.agent_loop.schemas import ClickArgs
    from secretary.collectors.desktop.policy import DesktopControl, Rect

    mark_done = DesktopControl(1, "button", "Mark Done", "", rect=Rect(40, 280, 160, 310), tier="T2")
    placeholder = DesktopControl(2, "text", "New task title", "", rect=Rect(40, 580, 260, 610), tier="T0")
    add_btn = DesktopControl(3, "button", "Add Task", "", rect=Rect(700, 580, 820, 610), tier="T2")
    state = AgentTaskState(task_id="t3", owner_request="save", app="briefdesk")
    state.session.task_apps = ("harbourchat", "briefdesk")
    state.session.last_desktop_obs = _obs_with([mark_done, placeholder, add_btn], app_id="briefdesk", title="BriefDesk")

    assert _button_beside_an_empty_box(ClickArgs(target="desktop", n=1, snapshot_hash="abcd1234"), state) == ""
    warn = _button_beside_an_empty_box(ClickArgs(target="desktop", n=3, snapshot_hash="abcd1234"), state)
    assert "nothing has been typed into [2]" in warn

    # Per-app suppression: warning in app 1 does not silence app 2
    state.session.asked_empty_apps.add("briefdesk")
    assert _button_beside_an_empty_box(ClickArgs(target="desktop", n=3, snapshot_hash="abcd1234"), state) == ""

    b1 = DesktopControl(1, "edit", "Title", "", rect=Rect(40, 100, 300, 130), tier="T0", value="")
    b2 = DesktopControl(2, "edit", "Notes", "", rect=Rect(40, 160, 300, 190), tier="T0", value="")
    save = DesktopControl(3, "button", "Save", "", rect=Rect(40, 220, 120, 250), tier="T2")
    state.session.last_desktop_obs = _obs_with([b1, b2, save], app_id="notesapp", title="Notes", backend="uia")
    warn_uia = _button_beside_an_empty_box(ClickArgs(target="desktop", n=3, snapshot_hash="abcd1234"), state)
    assert "[1]" in warn_uia and "[2]" in warn_uia

    # Wide-gap T2-labeled placeholder left of a right-side action button IS caught; close side-by-side buttons are NOT
    ph_t2 = DesktopControl(1, "text", "Add expense entry", "", rect=Rect(40, 580, 176, 598), tier="T2")
    save_right = DesktopControl(2, "text", "Save Entry", "", rect=Rect(700, 580, 780, 598), tier="T2")
    btn_a = DesktopControl(3, "text", "Play", "", rect=Rect(300, 170, 332, 188), tier="T2")
    btn_b = DesktopControl(4, "text", "Remove", "", rect=Rect(420, 170, 468, 188), tier="T2")
    state.session.last_desktop_obs = _obs_with([btn_a, btn_b, ph_t2, save_right], app_id="ledgerpad", title="LedgerPad")
    assert _button_beside_an_empty_box(ClickArgs(target="desktop", n=4, snapshot_hash="abcd1234"), state) == ""
    warn_gap = _button_beside_an_empty_box(ClickArgs(target="desktop", n=2, snapshot_hash="abcd1234"), state)
    assert "nothing has been typed into [1]" in warn_gap


def test_app_choice_matches_space_and_underscore_variants(monkeypatch):
    from secretary.agent_loop import app_choice

    monkeypatch.setattr(app_choice, "_last", None)
    assert app_choice.apps_needed("open the helper", "alpha_ai,notes", _Picker("Alpha AI")) == ("alpha_ai",)


def test_into_the_box_allows_picture_placeholder_beside_t0_wide_gap_button():
    from secretary.agent_loop.runner import AgentTaskState, _into_the_box
    from secretary.agent_loop.schemas import TypeArgs
    from secretary.collectors.desktop.policy import DesktopControl, Rect

    placeholder = DesktopControl(1, "text", "Note body", "", rect=Rect(38, 582, 118, 600), tier="T0")
    keep_btn = DesktopControl(2, "text", "Keep Note", "", rect=Rect(704, 582, 776, 600), tier="T0")
    header = DesktopControl(3, "text", "Active Entry", "", rect=Rect(38, 140, 140, 158), tier="T0")
    state = AgentTaskState(task_id="t4", owner_request="store code", app="tallybook")
    state.session.task_apps = ("quaymsg", "tallybook")
    state.session.last_desktop_obs = _obs_with([header, placeholder, keep_btn], app_id="tallybook", title="TallyBook")

    args_ok, err_ok = _into_the_box(TypeArgs(target="desktop", n=1, text="QXQ-1", snapshot_hash="abcd1234"), state)
    assert err_ok == "" and args_ok.n == 1
    _args_no, err_no = _into_the_box(TypeArgs(target="desktop", n=3, text="QXQ-1", snapshot_hash="abcd1234"), state)
    assert "is not a text box" in err_no


def test_how_to_send_and_still_in_box_name_row_save_button():
    from secretary.agent_loop.runner import AgentTaskState, _still_in_the_box
    from secretary.agent_loop.tools import _how_to_send
    from secretary.collectors.desktop.policy import DesktopControl, Rect

    typed_box = DesktopControl(1, "box", "QXQ-123", "", rect=Rect(38, 582, 94, 600), tier="T0")
    keep_btn = DesktopControl(2, "text", "Keep Note", "", rect=Rect(704, 582, 776, 600), tier="T0")
    obs = _obs_with([typed_box, keep_btn], app_id="tallybook", title="TallyBook")

    hint = _how_to_send(obs, box=typed_box)
    assert "click [2] 'Keep Note'" in hint
    assert "press_key with key enter" not in hint
    assert "save" in hint

    state = AgentTaskState(task_id="t5", owner_request="read code and save in tallybook", app="tallybook")
    state.session.last_desktop_obs = obs
    state.session.desktop_last_typed_box = (obs.window_id, 1)
    reminder = _still_in_the_box(state)
    assert "click with n 2 ('Keep Note')" in reminder
    assert "press_key with key enter" not in reminder


def test_run_click_clears_desktop_typed_for_t0_row_commit_button(tmp_path):
    from types import SimpleNamespace as NS

    from secretary.agent_loop.browser_steps import ComputerUseSession
    from secretary.agent_loop.schemas import ClickArgs
    from secretary.agent_loop.tools import ToolContext, run_click
    from secretary.collectors.desktop.policy import DesktopControl, Rect
    from secretary.collectors.desktop.surface import DesktopActionResult
    from secretary.config import Settings

    typed_box = DesktopControl(1, "box", "QXQ-123", "", rect=Rect(38, 582, 94, 600), tier="T0")
    keep_btn = DesktopControl(2, "text", "Keep Note", "", rect=Rect(704, 582, 776, 600), tier="T0")
    before = _obs_with([typed_box, keep_btn], app_id="tallybook", title="TallyBook")
    after = _obs_with([DesktopControl(1, "text", "Saved: QXQ-123", "", rect=Rect(38, 250, 150, 268), tier="T0")], app_id="tallybook", title="TallyBook")

    class FakeSurface:
        last_obs = before

        def click(self, window_id, n, *, expected_hash, approved, allow_foreground):
            self.last_obs = after
            return DesktopActionResult(changed=True, new_snapshot_hash="new12345", change_summary="saved")

    sess = ComputerUseSession()
    sess.last_desktop_obs = before
    sess.desktop_typed = ["QXQ-123"]
    from datetime import datetime, timezone

    ctx = ToolContext(
        db_path=tmp_path / "sec.db",
        settings=Settings(_env_file=None),
        llm=NS(),
        now_fn=lambda: datetime.now(timezone.utc),
        owner_request="save QXQ-123",
        session=sess,
        desktop_surface=FakeSurface(),
        computer_use=True,
        mode="live",
    )
    run_click(ClickArgs(target="desktop", n=2, snapshot_hash="abcd1234"), ctx, approved=False)
    assert sess.desktop_typed == []
    assert sess.texts_sent == ["QXQ-123"]


def test_app_choice_preserves_picked_order_when_partial(monkeypatch):
    from secretary.agent_loop import app_choice

    monkeypatch.setattr(app_choice, "_last", None)
    # Destination app ("notes") named earlier than unread source ("chat"), but model picked "chat" first.
    result = app_choice.apps_needed("In notes, save what Ben sent", "notes,chat", _Picker("chat"))
    assert result == ("chat", "notes")


def test_clicking_empty_picture_box_redirects_to_type_without_card():
    from secretary.agent_loop.runner import AgentTaskState, _clicking_empty_picture_box
    from secretary.agent_loop.schemas import ClickArgs
    from secretary.collectors.desktop.policy import DesktopControl, Rect

    ph_t2 = DesktopControl(1, "text", "Add expense entry", "", rect=Rect(40, 580, 176, 598), tier="T2")
    save_btn = DesktopControl(2, "text", "Save Entry", "", rect=Rect(700, 580, 780, 598), tier="T2")
    box_ctrl = DesktopControl(3, "box", "Ask helper", "", rect=Rect(365, 582, 500, 600), tier="T0")
    state = AgentTaskState(task_id="t6", owner_request="save code", app="ledgerpad")
    state.session.last_desktop_obs = _obs_with([ph_t2, save_btn, box_ctrl], app_id="ledgerpad", title="LedgerPad")

    msg = _clicking_empty_picture_box(ClickArgs(target="desktop", n=1, snapshot_hash="abcd1234"), state)
    assert msg == "[1] 'Add expense entry' is a text box and is ready. Call type on [1] next."
    assert _clicking_empty_picture_box(ClickArgs(target="desktop", n=2, snapshot_hash="abcd1234"), state) == ""
    assert "Call type on [3] next." in _clicking_empty_picture_box(
        ClickArgs(target="desktop", n=3, snapshot_hash="abcd1234"), state
    )
    state.session.desktop_typed = ["APP-1"]
    assert _clicking_empty_picture_box(ClickArgs(target="desktop", n=1, snapshot_hash="abcd1234"), state) == ""




