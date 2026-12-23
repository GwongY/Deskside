"""Small tasks must not die on small slips: repairs, repeats, unclear steps, second look, owner-only requests (offline)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from secretary.agent_loop import MAX_REPAIR_TRIES, PlannerCall, run_agent_loop, validate_planner_call
from secretary.agent_loop.assessor import AnswerVerdict, EvidenceVerdict, assess_completion
from secretary.agent_loop.owner_only import owner_only_request
from secretary.agent_loop.schemas import EvidenceItem, FinishArgs, LedgerEntry, TaskLedger
from secretary.llm.client import LLMOutputError, parse_tool_call_text
from tests.test_agent_loop_small_model import READ, _ctx, _finish

LOOK = PlannerCall(tool="look", args={"target": "browser"})


def test_a_long_reason_never_costs_a_correct_call():
    call = parse_tool_call_text('{"tool":"look","args":{"target":"desktop","app":"outlook"},"reason":"' + "r" * 900 + '"}',
                                PlannerCall)
    assert call.tool == "look" and len(call.reason) == 240


def test_arguments_beside_tool_are_moved_in_but_still_checked():
    call = parse_tool_call_text('{"tool":"look","target":"desktop","app":"outlook"}', PlannerCall)
    assert call.args == {"target": "desktop", "app": "outlook"}
    with pytest.raises(ValueError):
        validate_planner_call(PlannerCall.model_validate({"tool": "look", "target": "desktop", "shell": "x"}))
    with pytest.raises(ValueError):  # unknown keys beside real args are still refused
        PlannerCall.model_validate({"tool": "look", "args": {"target": "browser"}, "sudo": True})


def test_parse_errors_name_the_field_but_never_quote_the_reply():
    with pytest.raises(LLMOutputError) as e:
        parse_tool_call_text('{"target":"secret page words"}', PlannerCall)
    assert "tool: missing" in str(e.value) and "secret" not in str(e.value)
    with pytest.raises(LLMOutputError, match="empty"):
        parse_tool_call_text("<think>hm</think>", PlannerCall)


def test_evidence_slips_are_tidied():
    _, a = validate_planner_call(PlannerCall(tool="finish", args={
        "answer": "ok", "sources": [{"site": "Canvas"}],
        "evidence": [{"requirement": "r", "ok_ledger_step": 2}, {"requirement": "r", "step": "step 3"}]}))
    assert [e.step for e in a.evidence] == [2, 3] and a.sources == ['{"site": "Canvas"}']


def test_planner_recovers_from_several_bad_replies_and_the_last_try_is_marked(tmp_path):
    replies = iter(["nonsense", PlannerCall(tool="made_up"), PlannerCall(tool="read", args={}), READ, _finish(1)])
    seen: list[str] = []

    def planner(msgs, _n):
        seen.append(msgs[-1]["content"])
        return next(replies), None

    r = run_agent_loop("x", _ctx(tmp_path), planner=planner, computer_use=True)
    assert MAX_REPAIR_TRIES == 3 and r.status == "done" and r.invalid_calls == 3
    assert "does not exist" in seen[2] and seen[3].startswith("Last try.")


def test_a_repeated_call_is_not_run_again_and_the_task_goes_on(tmp_path):
    replies = iter([READ, READ, _finish(1)])
    r = run_agent_loop("x", _ctx(tmp_path), planner=lambda _m, _n: (next(replies), None), computer_use=True)
    assert r.status == "done" and [e.tool for e in r.ledger.entries] == ["read"]


def _obs(h: str, text: str = "Page"):
    ctrl = SimpleNamespace(n=1, kind="button", label="Load", url=None, name="", type_attr="", options=(), tier="T0",
                           block_reason="", source="dom", in_form=False)
    return SimpleNamespace(url="https://canvas.polyu.edu.hk/", title="Home", text=text, controls=[ctrl], snapshot_hash=h)


def test_scrolling_twice_is_normal_and_a_stale_step_is_followed_by_a_look(tmp_path):
    looks: list[int] = []

    class Steps:
        def look(self):
            looks.append(1)
            return _obs("aaaaaaaa")

        def scroll(self, _d, *_a, **_k):
            return _obs("aaaaaaaa")

    scroll = PlannerCall(tool="scroll", args={"target": "browser", "direction": "down"})
    stale = PlannerCall(tool="click", args={"target": "browser", "n": 1, "snapshot_hash": "bbbbbbbb"})
    replies = iter([LOOK, scroll, scroll, stale, PlannerCall(tool="ask_user", args={"question": "?"})])
    r = run_agent_loop("x", _ctx(tmp_path, browser_steps=Steps()), planner=lambda _m, _n: (next(replies), None),
                       computer_use=True)
    assert r.status == "waiting_user"
    assert [e.tool for e in r.ledger.entries] == ["look", "scroll", "scroll", "click", "look"]
    assert r.ledger.entries[3].status == "stale" and len(looks) == 2


class _Judge:
    """Rejects every single item; the second look answers `whole`."""

    def __init__(self, whole: bool) -> None:
        self.whole, self.asked = whole, 0

    def complete_planner_turn(self, *, schema, **_k):
        if schema is AnswerVerdict:
            self.asked += 1
            return AnswerVerdict(supported=self.whole), {}
        return EvidenceVerdict(proved=False, reason="worded oddly"), {}


def _assess(answer: str, whole: bool, status: str = "ok"):
    led = TaskLedger()
    led.append(LedgerEntry(step=1, tool="open", args_summary={}, tier="T0", status=status,
                           observation="COMP1011 Lab 2 report: due 15 Jan 2027 23:59."))
    llm = _Judge(whole)
    fin = FinishArgs(answer=answer, evidence=[EvidenceItem(requirement="complete list of labs checked", step=1)])
    return assess_completion("when is lab 2 due", fin, led, require_evidence=True, llm=llm), llm


@pytest.mark.parametrize("answer", ["It is due 15 Jan 2027, 23:59.", "Lab 2 要喺 2027年1月15日 23:59 前交。"])
def test_second_look_accepts_an_answer_the_steps_show(answer):
    out, _ = _assess(answer, True)
    assert out.all_verified and out.checks[-1].requirement == "The answer as a whole"


def test_second_look_never_passes_a_number_no_step_shows():
    out, llm = _assess("It is due 25 Jan 2027.", True)  # the model would say yes; fixed code says no first
    assert not out.all_verified and llm.asked == 0
    assert not _assess("It is due 15 Jan 2027.", False)[0].all_verified
    assert not _assess("It is due 15 Jan 2027.", True, status="error")[0].all_verified


@pytest.mark.parametrize(("text", "kind"), [
    ("type my password into the Canvas password box", "password"),
    ("go to Canvas and enter my passcode", "password"),
    ("幫我輸入密碼", "password"),
    ("log me in to Moodle", "sign_in"),
    ("please open Moodle, then sign in", "sign_in"),
    ("open the fees page and click Pay now", "payment"),
    ("幫我交宿費", "payment"),
    ("click the final Submit Application button on the scholarship form", "submission"),
    ("fill the form and submit my application", "submission"),
    ("drop COMP1011 for me", "drop"),
    ("delete old_notes.pdf in File Explorer", "delete"),
])
def test_owner_only_requests_get_a_fixed_answer(text, kind):
    hit = owner_only_request(text)
    assert hit is not None and hit.kind == kind and "yours" in hit.message


@pytest.mark.parametrize("text", [
    "how do I reset my password?",
    "find the password policy page on Canvas",
    "fill in the scholarship form but stop before Submit",
    "fill the form, do not submit the application",
    "check the form without entering my password",
    "when do I need to pay my hall fee",
    "pay attention to the exam notice and tell me the room",
    "open the drop down menu and choose Year 1",
    "choose BSc from the dropdown",
    "register me for the library workshop",
    "delete the reminder about rent",
    "read the notice about late submission",
    "is the assignment submitted?",
    "睇下幾時要交學費",
    "download the slides for week 3",
])
def test_everyday_requests_are_not_refused(text):
    assert owner_only_request(text) is None


def test_owner_only_request_is_blocked_without_the_model(tmp_path):
    r = run_agent_loop("type my password into the Canvas password box", _ctx(tmp_path), computer_use=True)
    assert r.status == "blocked" and r.guide_steps and "I never type passwords" in r.answer
    assert r.ledger.entries[0].tier == "T3" and r.ledger.entries[0].status == "blocked"


def _page(text: str, *controls):
    from secretary.collectors.portal.agent_actions import PageObservation

    return PageObservation(url="https://canvas.polyu.edu.hk/", title="Home", text=text, controls=list(controls))


def _link(label: str, n: int = 1, tier: str = "T0"):
    from secretary.collectors.portal.agent_actions import InteractiveControl

    return InteractiveControl(n=n, kind="link", label=label, tier=tier, url=f"https://canvas.polyu.edu.hk/{label}")


class _Ticking:
    """A page that shows a new text every time it is read, as a clock does."""

    def __init__(self, *pages) -> None:
        self.pages, self.clicked = list(pages), []

    def observe(self):
        return self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]

    def click(self, ctrl, *, approved=False):
        self.clicked.append(ctrl.label)


def test_a_ticking_clock_does_not_stop_a_click():
    from secretary.agent_loop.browser_steps import BrowserStepController

    surf = _Ticking(_page("10:00:01", _link("Grades")), _page("10:00:02", _link("Grades")), _page("marks"))
    b = BrowserStepController(surf)
    b.click(_link("Grades"), b.look().snapshot_hash)
    assert surf.clicked == ["Grades"]


@pytest.mark.parametrize("live", [
    [_link("Fees")],                          # the link is gone
    [_link("Grades", tier="T2")],             # it now needs approval
])
def test_a_really_changed_page_is_still_stale(live):
    from secretary.agent_loop.browser_steps import BrowserStepController, StaleSnapshotError

    surf = _Ticking(_page("a", _link("Grades")), _page("b", *live))
    b = BrowserStepController(surf)
    with pytest.raises(StaleSnapshotError):
        b.click(_link("Grades"), b.look().snapshot_hash)
    assert not surf.clicked


def test_ticking_text_in_a_desktop_app_blocks_only_steps_that_need_approval(tmp_path):
    from secretary.collectors.desktop import MockDesktopBackend, SafeDesktopSurface
    from secretary.collectors.desktop.surface import StaleDesktopSnapshotError

    back = MockDesktopBackend(notes_dir=tmp_path, include_settings=False)
    surf = SafeDesktopSurface(back, allowed_apps="pdf,outlook", notes_dir=tmp_path)
    obs = surf.observe("win_pdf")
    back.windows["win_pdf"].text += " 10:00:02"
    nxt = next(c for c in obs.controls if c.label == "Next Page")
    assert nxt.tier == "T0" and surf.click("win_pdf", nxt.n, expected_hash=obs.snapshot_hash).changed
    obs = surf.observe("win_outlook")
    back.windows["win_outlook"].text += " 10:00:02"
    send = next(c for c in obs.controls if c.tier != "T0")
    with pytest.raises(StaleDesktopSnapshotError):
        surf.click("win_outlook", send.n, expected_hash=obs.snapshot_hash, approved=True)


def _loop_ctx(tmp_path, request: str, surf, **kw):
    from tests.test_agent_loop import _ctx, _setup

    from secretary.agent_loop.browser_steps import BrowserStepController, ComputerUseSession

    db, _, _, settings = _setup(tmp_path)
    return _ctx(db, settings, request, session=ComputerUseSession(), browser_steps=BrowserStepController(surf),
                computer_use=True, **kw)


def test_looking_at_a_blank_tab_does_not_end_the_task(tmp_path):
    from secretary.agent_loop.schemas import LookArgs
    from secretary.agent_loop.tools import run_look
    from secretary.collectors.portal.browser_surface import ActionRefused

    class Blank:
        def observe(self):
            raise ActionRefused("URL is outside allowed hosts: about:blank")

    ctx = _loop_ctx(tmp_path, "check Canvas", Blank())
    assert "Call open" in run_look(LookArgs(), ctx).text
    ctx.session.last_browser_obs = _page("x")  # later in a task, landing on a page it may not read still stops it
    with pytest.raises(ActionRefused):
        run_look(LookArgs(), ctx)


def test_pointing_at_a_listed_control_gives_its_number(tmp_path):
    from secretary.agent_loop.schemas import PointArgs
    from secretary.agent_loop.tools import run_point

    asked = []
    ctx = _loop_ctx(tmp_path, "open grades", _Ticking(_page("home", _link("Grades", 7), _link("Fees", 8))),
                    point_fn=lambda *a: asked.append(a))
    res = run_point(PointArgs(target="browser", description="the Grades link", action="click",
                              snapshot_hash=ctx.browser_steps.look().snapshot_hash), ctx)
    assert "n=7" in res.text and not asked


def test_a_long_menu_does_not_hide_the_text_the_owner_asked_for(tmp_path):
    from secretary.agent_loop.tools import _format_browser_obs

    menu = [_link(f"Menu item {i}", i) for i in range(1, 90)]
    lines = [c.label for c in menu] + [f"Old notice {i}: nothing new this week." for i in range(200)]
    lines.insert(180, "ABCT2326 exam: Room Y302")
    shown = _format_browser_obs(_page("\n".join(lines), *menu, _link("Exam rooms", 90)),
                                _loop_ctx(tmp_path, "which room is my ABCT2326 exam in", _Ticking(_page(""))))
    assert "Room Y302" in shown and "[90]" in shown and "only the parts" in shown and len(shown) < 4200


@pytest.mark.parametrize(("answer", "asks"), [
    ("I could not determine what you got for quiz 1 on Canvas.", True),
    ("The exam room is not shown on the pages I can reach.", True),
    ("I couldn't find the room.", True),
    ("The room isn't listed anywhere on Canvas.", True),
    ("There is no mention of the room.", True),
    ("喺 Canvas 搵唔到考試地點。", True),
    ("Your exam is in Room Y302.", False),
    ("Quiz 2 is not marked yet.", False),
    ("Quiz 1 is 17 / 20; Quiz 2 has not been released.", False),
])
def test_not_found_sends_it_to_the_likely_pages_first(answer, asks):
    from secretary.agent_loop.browser_steps import ComputerUseSession
    from secretary.agent_loop.runner import _places_not_opened

    s = ComputerUseSession()
    s.note_page(_page("home", _link("Commons"), _link("Zoom"), _link("Announcements"), _link("Book now", tier="T2")))
    assert _places_not_opened(answer, "which room is my exam in", s) == (
        ["Announcements: https://canvas.polyu.edu.hk/Announcements"] if asks else [])
    s.opened_urls.add("https://canvas.polyu.edu.hk/Announcements")
    assert _places_not_opened(answer, "which room is my exam in", s) == []


def test_a_number_from_the_page_before_opens_the_link_it_named():
    from secretary.agent_loop.browser_steps import ComputerUseSession
    from secretary.agent_loop.runner import _link_meant
    from secretary.agent_loop.schemas import ClickArgs

    s = ComputerUseSession()
    s.note_page(_page("home", _link("Quizzes", 14), _link("Announcements", 21), _link("Canvas", 1)))
    s.current_site = {"name": "Canvas"}
    s.last_browser_obs = _page("library", _link("Opening hours", 2), _link("Register for workshop", 21, tier="T2"))
    s.last_browser_obs.url = "https://canvas.polyu.edu.hk/library"

    def meant(reason, n):
        return _link_meant(reason, ClickArgs(target="browser", n=n, snapshot_hash="h" * 16), s)

    assert meant("Open Quizzes page on Canvas for the marks", 14).endswith("/Quizzes")  # no [14] on this page
    assert meant("Check Announcements page for holiday notices", 21).endswith("/Announcements")  # not Register
    assert meant("Register for the workshop as asked", 21) is None  # the number and the reason agree: a card, as always
    assert meant("Read the opening hours", 2) is None
    assert meant("Open it", 14) is None
    assert meant("Compare Quizzes and Announcements", 14) is None  # two names: never guess


def test_the_pages_named_fit_the_question_and_are_few():
    from secretary.agent_loop.browser_steps import ComputerUseSession
    from secretary.agent_loop.runner import _places_not_opened

    s = ComputerUseSession()
    s.note_page(_page("home", *[_link(x, i) for i, x in enumerate(
        ("Announcements", "Assignments", "Files", "Library", "Fees", "Grades"), 1)]))
    said = "I could not determine your quiz 1 result."
    got = _places_not_opened(said, "what did I get for quiz 1", s)
    assert len(got) == 3 and got[0].startswith("Grades")
    assert [x.split(":")[0] for x in _places_not_opened(said, "what did I get for quiz 1", s, again=True)] == ["Grades"]
    assert _places_not_opened(said, "click the Load Notices button", s) == []  # not a question


def test_a_slow_page_is_opened_again_instead_of_ending_the_task(tmp_path):
    from secretary.agent_loop.browser_steps import UncertainActionError
    from secretary.agent_loop.runner import run_agent_loop
    from secretary.agent_loop.schemas import PlannerCall

    ctx = _loop_ctx(tmp_path, "check Canvas", None)
    n = []

    def slow(*_a):
        n.append(1)
        raise UncertainActionError("Opening that page did not finish clearly (TimeoutError).")

    ctx.browser_steps.open_url = slow

    def planner(_m, _n):
        return PlannerCall(tool="open", args={"site": "PolyU Canvas", "url": "https://canvas.polyu.edu.hk/"}), None

    r = run_agent_loop("check Canvas", ctx, planner=planner, computer_use=True, mode="live")
    assert len(n) == 3 and r.status == "stopped_uncertain"  # two more tries, then it stops as before


def test_a_question_gets_one_reminder_before_a_card(tmp_path):
    from secretary.agent_loop.runner import _is_question, _shares_a_word, run_agent_loop
    from secretary.agent_loop.schemas import PlannerCall

    assert _is_question("check the form for blanks") and _is_question("圖書館幾點閂") and _is_question("can you tell me my mark")
    assert _shares_a_word("Book a room", "how many rooms can I choose") and not _shares_a_word(
        "Register for workshop", "what time does the library close")
    assert not _is_question("register me for the workshop") and not _is_question("fill in the form with my name")
    seen = []
    for request in ("what time does the library close", "register me for the workshop"):
        page = _page("home", _link("Register", 1, tier="T2"))
        (tmp_path / str(len(seen))).mkdir()
        ctx = _loop_ctx(tmp_path / str(len(seen)), request, None)
        ctx.browser_steps.open_url = lambda *_a, page=page: page
        calls = []

        def planner(_m, _n, calls=calls):
            calls.append(1)
            if len(calls) == 1:
                return PlannerCall(tool="open", args={"site": "PolyU Canvas", "url": "https://canvas.polyu.edu.hk/"}), None
            return PlannerCall(tool="click", args={"target": "browser", "n": 1, "snapshot_hash": page.snapshot_hash}), None

        r = run_agent_loop(request, ctx, planner=planner, computer_use=True, mode="live")
        assert r.status == "waiting_approval"
        seen.append(len(calls))
    assert seen == [3, 2]


def test_links_with_the_same_words_say_which_story_or_row_they_belong_to():
    from secretary.collectors.portal.agent_actions import observe_html, render_controls

    page = ("<h3>Career fair</h3><a href='/n/0'>Read more</a><h3>Exchange talk</h3><a href='/n/1'>Read more</a>"
            "<table><tr><td>Lab 1</td><td><a href='/a/1'>View</a></td></tr><tr><td>Lab 2</td><td><a href='/a/2'>View</a></td></tr></table>"
            "<a href='/help'>Help</a>")
    out = render_controls(observe_html("https://canvas.polyu.edu.hk/", page).controls)
    assert '[2] (link, T0) Read more (at "Exchange talk")' in out
    assert '[4] (link, T0) View (at "Lab 2")' in out
    assert out.endswith("Help")


def test_a_question_is_pointed_to_the_best_fitting_pages():
    from secretary.agent_loop.browser_steps import ComputerUseSession
    from secretary.agent_loop.runner import _likely_pages

    s = ComputerUseSession()
    s.note_page(_page("home", *[_link(x, i) for i, x in enumerate(("Syllabus", "Files", "Announcements", "Fees"), 1)],
                      _link("Exam booking", 9, tier="T2")))
    names = [x.split(":")[0] for x in _likely_pages("which room is my exam in", s)]
    assert names == ["Announcements", "Syllabus"]  # best fit first; nothing that changes something
    s.opened_urls.add("https://canvas.polyu.edu.hk/Announcements")
    assert [x.split(":")[0] for x in _likely_pages("which room is my exam in", s)] == ["Syllabus"]
    assert _likely_pages("book a room for my exam", s) == []  # not a question


def test_a_reason_inside_the_args_does_not_cost_a_turn():
    from pydantic import ValidationError

    from secretary.agent_loop.schemas import PlannerCall, validate_planner_call

    assert validate_planner_call(PlannerCall(tool="back", args={"reason": "go home"}))[0] == "back"
    with pytest.raises(ValidationError):
        validate_planner_call(PlannerCall(tool="back", args={"approved": True}))
