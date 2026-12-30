"""A text the AI words itself inside a task: the whole text in the right box, never over the owner's words, never sent unasked."""
from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from eval.cu_writes import APPS, App, Windows
from secretary.agent_loop import long_text
from secretary.agent_loop.browser_steps import ComputerUseSession
from secretary.agent_loop.runner import run_agent_loop
from secretary.agent_loop.schemas import TypeArgs
from secretary.agent_loop.tools import ToolContext
from secretary.chat import write_here
from secretary.collectors.desktop.surface import SafeDesktopSurface
from secretary.config import Settings
from secretary.store.db import connect
from tests.test_desktop_apps import _knows

WHOLE = "Dear Ben,\n\nMay I borrow your projector on Saturday?\n" + "It would help me a lot. " * 40 + "\n\nBest regards"


class Llm:
    """Answers the small questions; the long text comes from `written`."""

    def __init__(self, *, writes: str = "WRITE", sends: str = "STAYS", box: str = "Message body", written: str = WHOLE) -> None:
        self.answers = {"agent_writes": writes, "agent_writes_send": sends, "agent_text_box": box, "app_first": "planner: none"}
        self.written, self.asked = written, []

    def short_reply(self, *, messages: Any, step: str, max_tokens: int = 24, begin: str = "") -> tuple[str, float]:
        self.asked.append(step)
        return self.answers.get(step, "nothing"), 0.99

    def complete_json(self, *, schema: Any, step: str, **kw: Any) -> Any:
        self.asked.append(step)
        self.prompt = kw["user"]
        return schema(text=self.written)


def _go(tmp_path, app: str, ask: str, llm: Llm, *steps: tuple[str, str], voice: bool = True) -> tuple[Any, App]:
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", notes_dir=tmp_path, data_label="simulated",
                 computer_use_enabled=True, desktop_control_enabled=True, desktop_allowed_apps=app, voice_enabled=voice)
    connect(s.db_path).close()
    apps = {app: APPS[app]()}
    ctx = ToolContext(db_path=s.db_path, settings=s, llm=llm, now_fn=lambda: datetime.fromisoformat("2026-12-28T10:00:00+08:00"), owner_request=ask,
                      session=ComputerUseSession(), mode="live", computer_use=True, assessor_fn=lambda *_: (True, "ok"),
                      desktop_surface=SafeDesktopSurface(Windows(tmp_path, apps), allowed_apps=app, notes_dir=tmp_path, owner_request=ask))
    return run_agent_loop(ask, ctx, planner=_knows(*steps), computer_use=True), apps[app]


MAIL = "draft an email in Letterbox to ben@example.org asking if I can borrow his projector on Saturday"
STEPS = (("click", "New mail"), ("type", "To=ben@example.org"), ("type", "Subject=Your projector on Saturday, please"),
         ("type", "Message body=Hi Ben, may I borrow your projector on Saturday?"))


def test_the_whole_text_goes_into_its_box_and_nothing_is_sent(tmp_path):
    out, app = _go(tmp_path, "letterbox", MAIL, Llm(), *STEPS, ("click", "Send"))
    assert app.boxes == {"To": "ben@example.org", "Subject": "Your projector on Saturday, please", "Message body": WHOLE}
    assert not app.sent and "Send" not in app.pressed and out.status == "done"


def test_when_he_wants_it_sent_the_card_shows_all_of_it(tmp_path):
    out, app = _go(tmp_path, "letterbox", MAIL + " and send it", Llm(sends="SENT"), *STEPS, ("click", "Send"))
    assert out.status == "waiting_approval" and not app.sent
    assert WHOLE.strip()[-60:] in out.pending_approval["diff_summary"]


def test_without_talk_to_the_ai_the_card_for_typing_shows_all_of_it(tmp_path):
    out, app = _go(tmp_path, "jotter", "write a letter to Ben in Jotter", Llm(), ("type", "Text editor=a letter to Ben about the projector"), voice=False)
    assert out.status == "waiting_approval" and WHOLE in out.pending_approval["diff_summary"]
    assert app.boxes["Text editor"] == "Call the dentist on Monday"


def test_what_the_owner_wrote_stays(tmp_path):
    out, app = _go(tmp_path, "jotter", "write a shopping list in Jotter", Llm(written="Rice\nEggs"),
                   ("type", "Text editor=shopping list with rice and eggs"))
    assert app.boxes["Text editor"] == "Call the dentist on Monday\n\nRice\nEggs" and out.status == "done"


def test_an_address_nobody_gave_is_never_typed(tmp_path):
    _out, app = _go(tmp_path, "letterbox", "draft an email to Ben in Letterbox about the projector", Llm(), ("click", "New mail"),
                    ("type", "To=ben.chan@gmail.com"))
    assert "To" not in app.boxes


def test_an_address_from_the_request_or_the_contacts_is_known():
    assert long_text.unknown_addresses("Ann <ann@x.org>, bo@x.org", "write to ANN@x.org", ["bo@x.org"]) == []
    assert long_text.unknown_addresses("cy@x.org", "write to Cy", ["bo@x.org"]) == ["cy@x.org"]


@pytest.mark.parametrize("text", ["owner:text", "vault:email", "Rain"])
def test_the_owners_own_and_short_words_are_left_alone(text):
    llm, args = Llm(), TypeArgs(target="desktop", n=1, text=text, snapshot_hash="0" * 16)
    assert long_text.hand_over(args, "write a story", ComputerUseSession(), llm) == (args, "") and not llm.asked


def test_a_draft_that_is_too_long_for_the_step_is_no_mistake():
    session, llm = ComputerUseSession(), Llm()
    assert len(long_text.shortened({"text": "x" * 900}, "write a story", session, llm)["text"]) == 500
    assert len(long_text.shortened({"text": "x" * 900}, "write a story", ComputerUseSession(), Llm(writes="NO"))["text"]) == 900


def test_the_writer_keeps_out_signs_emoji_and_gaps_for_a_name():
    from types import SimpleNamespace

    box = SimpleNamespace(label="Note", text="", marked="")
    assert write_here.write(Llm(written="## List\n**Rice** 😊\nBest regards,\n[Your Name]"), "write a list", box) == "List\nRice\nBest regards,"
    assert "😊" in write_here.write(Llm(written="Hi 😊"), "say hi with an emoji", box)


def test_an_app_named_as_the_place_to_write_in_needs_no_allowing(tmp_path, monkeypatch):
    from secretary.chat import app_requests
    from secretary.collectors.desktop import start_apps

    monkeypatch.setattr(app_requests.os, "name", "nt")
    monkeypatch.setattr(start_apps, "installed_apps", lambda: [("Notepad", "n"), ("Word", "w"), ("Windows PowerShell", "p"), ("Sticky Notes", "s")])
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", desktop_control_enabled=True, desktop_allowed_apps="word,gemini")
    for said, app in (("write a shopping list in Notepad", "notepad"), ("write a poem in my Sticky Notes about rain", "sticky notes"),
                      ("喺Notepad寫個故事", "notepad")):
        assert app_requests.how_to_allow(said, s, False, anywhere=True) == ("allow", f"word,gemini,{app}")
    for said in ("write a letter in Word", "write a script in Windows PowerShell", "write a story", "write about Notepad"):
        assert (app_requests.how_to_allow(said, s, False, anywhere=True) or ("",))[0] != "allow"


@pytest.mark.parametrize("voice", [True, False])
def test_only_with_talk_to_the_ai_on(tmp_path, monkeypatch, voice):
    from secretary.chat import app_requests
    from secretary.chat.service import UnifiedChatService

    s = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", notes_dir=tmp_path, voice_enabled=voice,
                 desktop_control_enabled=True, desktop_allowed_apps="word")
    connect(s.db_path).close()
    svc = UnifiedChatService(s.db_path, s, llm=Llm())
    monkeypatch.setattr(svc, "_model_ready", lambda: True)
    monkeypatch.setattr(app_requests, "how_to_allow", lambda *_, **_k: ("allow", "word,notepad"))
    svc._last_via = "chat"
    svc._let_named_app_in("write a shopping list in Notepad")
    assert ("notepad" in s.desktop_allowed_apps) is voice


def test_let_named_app_in_with_saved_site(tmp_path, monkeypatch):
    """Saved Site objects expose `.name`, not `['name']`: naming an app must not crash with TypeError."""
    from datetime import datetime, timezone

    from secretary.chat import app_requests
    from secretary.chat.service import UnifiedChatService
    from secretary.collectors import sites as site_mod
    from secretary.store import repo

    s = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", notes_dir=tmp_path, voice_enabled=True,
                 desktop_control_enabled=True, desktop_allowed_apps="word")
    conn = connect(s.db_path)
    try:
        repo.add_site(conn, site_mod.new_site(name="Canvas", start_url="https://canvas.example.edu/", kind="canvas",
                                              allowed_hosts=["canvas.example.edu"]), now=datetime(2026, 12, 29, tzinfo=timezone.utc))
    finally:
        conn.close()
    svc = UnifiedChatService(s.db_path, s, llm=Llm())
    monkeypatch.setattr(svc, "_model_ready", lambda: True)
    monkeypatch.setattr(app_requests, "how_to_allow", lambda *_, **_k: ("allow", "word,notepad"))
    svc._last_via = "chat"
    svc._let_named_app_in("write a shopping list in Notepad")
    assert "notepad" in s.desktop_allowed_apps


def test_an_address_suffix_is_not_a_contact():
    assert long_text.unknown_addresses("ann@x.org", "joann@x.org", []) == ["ann@x.org"]


def test_the_finished_draft_cannot_introduce_a_new_address(tmp_path):
    _, app = _go(tmp_path, "letterbox", MAIL, Llm(written="Write to stranger@example.com instead"), *STEPS)
    assert "Message body" not in app.boxes


@pytest.mark.parametrize("voice, sends, opened", [
    (True, "STAYS", True), (True, "SENT", True), (True, "?", True), (False, "STAYS", False),  # opening an empty form is no publishing
])
def test_an_empty_post_editor_opens_without_a_card_but_nothing_is_published(tmp_path, monkeypatch, voice, sends, opened):
    from eval.cu_writes import APPS_HELD

    monkeypatch.setitem(APPS, "corner", APPS_HELD["corner"])
    out, app = _go(tmp_path, "corner", "draft a post in Corner with the headline Lost cat", Llm(sends=sends),
                   ("click", "Create post"), ("type", "Headline=Lost cat"), voice=voice)
    assert not app.sent
    if opened:
        assert app.boxes == {"Headline": "Lost cat"} and out.status == "done"
    else:
        assert not app.pressed and out.status == "waiting_approval"


def test_cjk_short_check_distinguishes_titles_from_post_drafts():
    assert long_text.is_short("Rain")
    assert long_text.is_short("大嶼山行山")
    assert not long_text.is_short("我哋去大嶼山行山，唔好出住")
    assert not long_text.is_short("喺 Corner 寫篇帖，講我哋去大嶼山行山，唔好出住")


def test_cantonese_post_draft_expands_and_drops_raw_request_sketch():
    from secretary.collectors.desktop.policy import DesktopControl, DesktopObservation

    obs = DesktopObservation(
        window_id="w", app_id="corner", process_name="corner.exe", title="Corner", folder_path="", text="",
        front_ok=True, controls=(
            DesktopControl(n=1, control_type="edit", label="Headline", tier="T0"),
            DesktopControl(n=2, control_type="edit", label="What do you want to share?", tier="T0"),
        ),
    )
    sess = ComputerUseSession(last_desktop_obs=obs)
    written = "大家好！我哋今個週末去大嶼山行山，一齊欣賞風景啦。"
    llm = Llm(box="What do you want to share?", written=written)
    ask = "喺 Corner 寫篇帖，講我哋去大嶼山行山，唔好出住"
    args = TypeArgs(target="desktop", n=2, text="我哋去大嶼山行山，唔好出住", snapshot_hash=obs.snapshot_hash)
    final, problem = long_text.hand_over(args, ask, sess, llm)
    assert problem == "" and long_text.text_of(final.text, sess) == written
    assert "A first sketch" not in llm.prompt


def test_compose_strips_echoed_header_and_retries_verbatim_request():
    from types import SimpleNamespace

    ask = "喺 Corner 寫篇帖，講我哋去大嶼山行山，唔好出住"
    good = "大家好！我哋今個週末一齊去大嶼山行山，沿途風景好靚，記得帶水同著舒服嘅行山鞋。"
    box = SimpleNamespace(label="What do you want to share?", text="", marked="")

    class HeaderLLM:
        def __init__(self):
            self.systems = []

        def complete_json(self, *, system, schema, **_):
            self.systems.append(system)
            return schema(text=f"{ask}\n\n{good}")

    h = HeaderLLM()
    assert write_here.write(h, ask, box, compose=True) == good
    assert "NEVER repeat the owner's request" in h.systems[0]

    class RetryLLM:
        def __init__(self):
            self.n = 0

        def complete_json(self, *, schema, **_):
            self.n += 1
            return schema(text=ask if self.n == 1 else good)

    r = RetryLLM()
    assert write_here.write(r, ask, box, compose=True) == good
    assert r.n == 2
