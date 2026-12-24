"""A task that waits, stops or meets a dead page must leave the tab free, end in time and say what it found."""
from __future__ import annotations

import asyncio
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from chat_patch import patch_chat
from secretary.agent_loop import runner
from secretary.agent_loop.browser_steps import ComputerUseSession, UncertainActionError
from secretary.agent_loop.read_only import wants_read_only
from secretary.agent_loop.runner import CancellationToken, _is_question, run_agent_loop
from secretary.agent_loop.schemas import PlannerCall, SearchArgs
from secretary.agent_loop.tools import ToolContext, ToolExecutionError, run_search
from secretary.chat import service as svc_mod
from secretary.collectors import cdp
from secretary.collectors.browser_worker import BrowserStuckError, BrowserWorker
from secretary.collectors.portal.agent_actions import classify_control
from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 11, 25, 9, 0, tzinfo=HK)
HOST = "lms.example.edu.hk"


# ---- browser worker

def test_a_stuck_call_is_ended_and_the_caller_gets_its_answer():
    worker, freed = BrowserWorker(), threading.Event()

    def connect_and_hang():
        cdp.DRIVER_STARTED.get()(freed.set)
        freed.wait(10)

    t0 = time.monotonic()
    with pytest.raises(BrowserStuckError):
        worker.run(connect_and_hang, 0.1)
    assert freed.is_set() and time.monotonic() - t0 < 3
    worker.finish()


def test_worker_passes_results_and_errors_through():
    worker = BrowserWorker()
    assert worker.run(lambda: 7, 5) == 7
    with pytest.raises(KeyError):
        worker.run(lambda: {}["x"], 5)
    worker.finish()


# ---- the tab

class _Tab:
    def __init__(self, url="about:blank", alive=True) -> None:
        self.url, self.alive, self.routes, self.popups = url, alive, [], []
        self.locator = lambda _s: SimpleNamespace(first=SimpleNamespace(wait_for=self._wait))

    def _wait(self, **_kw):
        if not self.alive:
            raise PlaywrightTimeoutError("no answer")

    def is_closed(self):
        return False

    def title(self):
        assert self.alive, "a call without a time limit was made on a dead tab"
        return "Home"

    def content(self):
        assert self.alive, "a call without a time limit was made on a dead tab"
        return "<a href='/logout'>Log out</a>"

    def route(self, _p, fn):
        self.routes.append(fn)

    def unroute(self, _p, fn):
        self.routes.remove(fn)

    def on(self, _e, fn):
        self.popups.append(fn)

    def remove_listener(self, _e, fn):
        self.popups.remove(fn)


def test_detach_frees_every_tab_the_task_used_and_attach_guards_once():
    a, b = _Tab(f"https://{HOST}/a"), _Tab(f"https://{HOST}/b")
    a.context = b.context = SimpleNamespace(pages=[a, b])
    s = PlaywrightBrowserSurface(a, allowed_hosts=[HOST])
    s.observe = lambda: None
    s.switch_tab()
    assert len(a.routes) == len(b.routes) == 1
    s.detach()
    assert not (a.routes or b.routes or a.popups or b.popups)
    s.attach()
    s.attach()
    assert len(b.routes) == 1 and not a.routes


def test_a_tab_that_does_not_answer_is_never_reused():
    dead, live = _Tab(f"https://{HOST}/x", alive=False), _Tab(f"https://{HOST}/y")
    assert cdp.find_signed_in_tab(SimpleNamespace(pages=[live, dead]), [HOST]) is live
    assert cdp.find_signed_in_tab(SimpleNamespace(pages=[dead]), [HOST]) is None


@pytest.fixture
def controller(monkeypatch):
    tabs: list[_Tab] = []
    log = SimpleNamespace(tabs=tabs, connections=0, hang=None)

    def new_page():
        tabs.append(_Tab())
        return tabs[-1]

    @contextmanager
    def connect_cdp(_url):
        log.connections += 1
        started = cdp.DRIVER_STARTED.get()
        if started:
            started(lambda: log.hang and log.hang.set())
        yield SimpleNamespace(contexts=[SimpleNamespace(new_page=new_page, pages=tabs)], is_connected=lambda: True)

    def goto(self, url):
        self._page.url = url

    def observe(self):
        if log.hang is not None and not log.hang.is_set():
            log.hang.wait(10)
            raise RuntimeError("connection closed")
        return SimpleNamespace(snapshot_hash="h", guarded=len(self._page.routes))

    patch_chat(monkeypatch, "connect_cdp", connect_cdp)
    monkeypatch.setattr(PlaywrightBrowserSurface, "goto", goto)
    monkeypatch.setattr(PlaywrightBrowserSurface, "observe", observe)
    settings = SimpleNamespace(chrome_cdp_url="http://127.0.0.1:9333", portal_danger_words="")
    ctrl = svc_mod._LazyBrowserStepController(svc_mod.UnifiedChatService(":memory:", settings))
    yield ctrl, log
    ctrl.close()


def test_a_waiting_task_leaves_its_tab_free_and_guards_it_again_for_the_next_step(controller):
    ctrl, log = controller
    ctrl.open_url(f"https://{HOST}/", [HOST])
    ctrl.suspend()
    ctrl.suspend()
    assert log.tabs[0].routes == []
    assert ctrl.look().guarded == 1 and len(log.tabs) == 1


def test_a_page_that_hangs_ends_the_step_and_the_next_open_starts_afresh(controller):
    ctrl, log = controller
    ctrl.open_url(f"https://{HOST}/", [HOST])
    ctrl.STEP_LIMIT_S, log.hang = 0.1, threading.Event()
    with pytest.raises(UncertainActionError, match="stopped answering"):
        ctrl.look()
    with pytest.raises(ToolExecutionError, match="open"):
        ctrl.look()
    log.tabs[0].alive, log.hang = False, None
    ctrl.open_url(f"https://{HOST}/", [HOST])
    assert log.connections == 2 and len(log.tabs) == 2


# ---- the loop

def _ctx(tmp_path: Path, **kw) -> ToolContext:
    db = tmp_path / "t.db"
    connect(db).close()
    return ToolContext(db_path=db, settings=SimpleNamespace(), llm=None, now_fn=lambda: NOW, owner_request="x",
                       session=ComputerUseSession(), assessor_fn=lambda *_a: (True, "ok"), **kw)


SEARCH = PlannerCall(tool="search", args={"query": "lab"}, reason="look")
REMEMBER = PlannerCall(tool="remember", args={"kind": "note", "key": "k", "value": "due this week"}, reason="save")
FINISH = PlannerCall(tool="finish", args={"answer": "The lab report is due Friday.", "sources": [], "evidence": []}, reason="done")


@pytest.mark.parametrize("text", [
    "see what is due, but don't change anything", "Read-only please: what is new?", "check my courses without touching anything",
    "just look at Moodle for me", "睇下有咩功課，唔好改任何嘢", "do not click or edit anything", "Don’t modify anything, only tell me",
])
def test_no_changes_wording_is_understood(text):
    assert wants_read_only(text)


@pytest.mark.parametrize("text", [
    "register me for the tutorial", "don't send it yet, show me first", "change my digest time", "what changed today?",
    "don't change anything except the digest time", "改做聽日",
])
def test_other_wording_keeps_the_usual_cards(text):
    assert not wants_read_only(text)


def test_after_no_changes_a_changing_step_is_neither_run_nor_offered(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.owner_request = "what is due this week? don't change anything"
    r = run_agent_loop("what is due this week? don't change anything", ctx, planner=lambda _m, n: (REMEMBER if n == 1 else FINISH, None),
                       require_evidence=False)
    assert r.pending_approval is None and r.ledger.entries[0].status == "skipped" and "due Friday" in r.answer
    conn = connect(ctx.db_path)
    assert conn.execute("SELECT COUNT(*) FROM setting WHERE key LIKE 'owner_note.%'").fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize("text", ["Hi there, have a think and tell me what needs doing", "Evening. Show me the new notices",
                                  "Quick one: which quiz is next"])
def test_a_question_after_a_greeting_is_a_question(text):
    assert _is_question(text)


@pytest.mark.parametrize("text", ["Book a room and tell me the number", "register for the talk, then show me the page"])
def test_a_job_with_a_report_is_not_only_a_question(text):
    assert not _is_question(text)


def _with_lab(monkeypatch):
    from secretary.agent_loop.tools import ToolResult

    monkeypatch.setattr(runner, "execute_tool", lambda *_a, **_k: ToolResult(text="Lab report due Friday", sources=["item:#1"]))


def test_a_stop_at_the_limit_still_tells_what_was_found(tmp_path, monkeypatch):
    _with_lab(monkeypatch)

    def planner(msgs, _n):
        return (FINISH if msgs[-1]["content"].startswith("No more steps") else SEARCH), None

    r = run_agent_loop("what is due?", _ctx(tmp_path), planner=planner, max_steps=1, answer_on_stop=True)
    assert r.status == "stopped_limit" and "due Friday" in r.answer and "limit" in r.answer


def test_an_unusable_last_answer_leaves_the_plain_reason(tmp_path, monkeypatch):
    _with_lab(monkeypatch)
    r = run_agent_loop("what is due?", _ctx(tmp_path), planner=lambda _m, _n: (SEARCH, None), max_steps=1, answer_on_stop=True)
    # Findings first, then the limit: a stop still says what was found (AGENT_LOOP_DESIGN.md).
    # The last planner reply is unusable, so the reason must stay visible and the saved finding must stay too.
    assert r.status == "stopped_limit"
    assert "due Friday" in r.answer
    assert "Reached the 1-step limit" in r.answer
    assert r.answer.index("due Friday") < r.answer.index("Reached the 1-step limit")
    assert "I'm not sure" not in r.answer


# ---- calendar views, saved items, the outer limit

@pytest.mark.parametrize(("label", "tier"), [
    ("Today", "T0"), ("Week view", "T0"), ("Agenda", "T0"), ("今天", "T0"), ("Month", "T0"),
    ("Book today", "T2"), ("Add to agenda", "T2"), ("Reserve this week", "T2"), ("Pay today", "T3"),
])
def test_calendar_view_buttons_only_as_a_whole_label(label, tier):
    assert classify_control(kind="button", label=label)[0] == tier


def test_a_view_word_that_submits_a_form_still_needs_approval():
    assert classify_control(kind="button", label="Today", type_attr="submit")[0] == "T2"
    assert classify_control(kind="button", label="Today", in_form=True)[0] == "T2"


def test_searching_for_what_is_upcoming_lists_saved_deadlines(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    row = {"id": 4, "type": "deadline", "course": "ABC1", "title": "Lab", "due_at": "2026-11-27T10:00:00Z"}
    seen = {}
    monkeypatch.setattr("secretary.agent_loop.tools.repo.items_due_between",
                        lambda _c, a, b: seen.update(span=b - a) or [row])
    r = run_search(SearchArgs(query="upcoming deadlines", scope="deadlines"), ctx)
    assert "#4 (deadline) [ABC1] Lab — 2026-11-27 18:00" in r.text and r.sources == ["item:#4"]
    assert seen["span"] == timedelta(days=14)


def test_chat_answers_when_a_step_never_ends(monkeypatch):
    patch_chat(monkeypatch, "CHAT_LOOP_MAX_S", 0.05)
    patch_chat(monkeypatch, "CHAT_LOOP_GRACE_S", 0.05)
    release, aborted, token = threading.Event(), [], CancellationToken()

    def stuck(**_kw):
        release.wait(10)

    svc = svc_mod.UnifiedChatService(":memory:", SimpleNamespace())
    ctx = SimpleNamespace(browser_steps=SimpleNamespace(abort=lambda: (aborted.append(1), release.set())))
    t0 = time.monotonic()
    assert asyncio.run(svc._loop_in_thread(stuck, token=token, ctx=ctx)) is None
    assert aborted and token.is_cancelled() and time.monotonic() - t0 < 5


def test_a_step_only_the_owner_may_do_is_refused_but_the_answer_so_far_is_kept(tmp_path, monkeypatch):
    from secretary.agent_loop.gate import GateVerdict

    _with_lab(monkeypatch)
    real = runner.evaluate_call
    monkeypatch.setattr(runner, "evaluate_call", lambda tool, *a, **k: GateVerdict(
        tier="T3", decision="block", reason="This step is yours: press Submit yourself.") if tool == "remember" else real(tool, *a, **k))
    ran = []
    monkeypatch.setattr(runner, "execute_tool", _record(runner.execute_tool, ran))

    def planner(msgs, n):
        return (FINISH if msgs[-1]["content"].startswith("No more steps") else SEARCH if n == 1 else REMEMBER), None

    r = run_agent_loop("what is due?", _ctx(tmp_path), planner=planner, answer_on_stop=True)
    assert r.status == "blocked" and "due Friday" in r.answer and "This step is yours" in r.answer and ran == ["search"]


def _record(fn, ran):
    def run(tool, *a, **k):
        ran.append(tool)
        return fn(tool, *a, **k)
    return run


# ---- which part of the app answers

@pytest.mark.parametrize(("text", "new"), [
    ("And when does it start?", True), ("which lecturer runs it?", True), ("咁幾時開始？", True),
    ("the second one", False), ("Moodle", False), ("yes, that page", False), ("what I said before", False),
])
def test_a_new_question_is_not_the_answer_to_a_waiting_task(text, new):
    svc = svc_mod.UnifiedChatService(":memory:", SimpleNamespace(agent_loop_enabled=True, computer_use_enabled=False, tz=HK),
                                     llm=SimpleNamespace(offline=lambda: False))
    svc._agent_tasks["t1"], svc._waiting_user_task_id, svc._waiting_since["t1"] = SimpleNamespace(), "t1", svc._now()
    envelope = svc_mod.IntentEnvelope(parsed=svc_mod.GeneralHelpIntent(), reply_language="en", confidence=0.9)
    svc.should_use_agent_loop(text, envelope)
    assert (svc._waiting_user_task_id is None) is new


@pytest.mark.parametrize(("text", "help_"), [
    ("anything new on Moodle about the field trip?", True), ("does moodle say who marks it?", True),
    ("show my deadlines on Moodle", False), ("what are my grades?", False), ("the moodlesque theme", False),
])
def test_a_question_about_a_named_site_is_looked_up_there(text, help_, monkeypatch):
    svc = svc_mod.UnifiedChatService(":memory:", SimpleNamespace(), llm=SimpleNamespace(offline=lambda: False))
    monkeypatch.setattr(svc, "_named_site_goal", lambda *_a: None)
    monkeypatch.setattr(svc, "_grade_followup", lambda *_a: None)
    monkeypatch.setattr(svc, "_chat_sites", lambda: [SimpleNamespace(name="Moodle", enabled=True)])
    model = svc_mod.IntentEnvelope(parsed=svc_mod.ShowGradesIntent(), reply_language="en", confidence=1.0)
    out = asyncio.run(svc._live_site_after_model(model, text, "en"))
    assert isinstance(out.parsed, svc_mod.GeneralHelpIntent) is help_


def test_the_activity_log_only_answers_what_the_assistant_did():
    log = svc_mod.ShowTimelineIntent()
    assert svc_mod._off_topic_route(log, "are these the same dates you have saved?")
    assert not svc_mod._off_topic_route(log, "what have you been doing since Monday?")


def _chat(monkeypatch, tmp_path):
    db = tmp_path / "c.db"
    connect(db).close()
    svc = svc_mod.UnifiedChatService(db, SimpleNamespace(tz=HK), llm=SimpleNamespace(offline=lambda: False))
    monkeypatch.setattr(svc, "_named_site_goal", lambda *_a: None)
    monkeypatch.setattr(svc, "_chat_sites", lambda: [])
    return svc


def _env(parsed):
    return svc_mod.IntentEnvelope(parsed=parsed, reply_language="en", confidence=1.0)


def test_the_same_saved_list_is_not_shown_twice_for_different_words(monkeypatch, tmp_path):
    svc = _chat(monkeypatch, tmp_path)
    digest = svc_mod.ShowDigestIntent()
    first = asyncio.run(svc._live_site_after_model(_env(digest), "what's on?", "en"))
    assert first.parsed is digest
    svc._last_view = digest.model_dump(exclude={"reply_language"})
    svc.note_chat_turn("what's on?", "Two things.")
    again = asyncio.run(svc._live_site_after_model(_env(digest), "What's on?", "en"))
    more = asyncio.run(svc._live_site_after_model(_env(digest), "is there nothing else?", "en"))
    assert again.parsed is digest and isinstance(more.parsed, svc_mod.GeneralHelpIntent)


def test_why_without_a_stored_message_goes_back_to_the_conversation(monkeypatch, tmp_path):
    svc = _chat(monkeypatch, tmp_path)
    why = svc_mod.ExplainDecisionIntent(title_hint="all of those")
    assert isinstance(asyncio.run(svc._live_site_after_model(_env(why), "and the reasons for all of those?", "en")).parsed,
                      svc_mod.GeneralHelpIntent)
    monkeypatch.setattr(svc_mod.explain, "find_candidates", lambda *_a, **_k: [("item", 1, "Lab")])
    assert asyncio.run(svc._live_site_after_model(_env(why), "why is the lab urgent", "en")).parsed is why


def test_a_reply_lost_in_thinking_is_asked_for_again_without_it():
    from secretary.llm.client import LLMOutputError

    asked = []

    class Model:
        def complete_planner_turn(self, *, thinking, max_tokens, **_k):
            asked.append(thinking)
            if thinking:
                raise LLMOutputError("cut off")
            return FINISH, {"role": "assistant", "content": "{}"}

    call = runner._default_planner(SimpleNamespace(llm=Model(), settings=SimpleNamespace(llm_planner_thinking=True)))
    assert call([{"role": "user", "content": "x"}], 1)[0] is FINISH and asked == [True, False]


def test_a_check_that_names_no_item_is_about_the_conversation(monkeypatch, tmp_path):
    svc = _chat(monkeypatch, tmp_path)
    audit = svc_mod.ShowAuditIntent()
    svc._route_context = ""
    assert asyncio.run(svc._live_site_after_model(_env(audit), "audit it", "en")).parsed is audit
    svc._route_context = "User: what's on?\nAssistant: The lab and the quiz."
    out = asyncio.run(svc._live_site_after_model(_env(audit), "do both places say the same?", "en"))
    assert isinstance(out.parsed, svc_mod.GeneralHelpIntent)
    monkeypatch.setattr(svc, "_lead_item", lambda *_a: 3)
    assert asyncio.run(svc._live_site_after_model(_env(audit), "check the lab's source", "en")).parsed is audit
