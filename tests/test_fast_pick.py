"""The fast picker (`agent_loop/fast_pick.py`) and the speed-up file (`llm/server.py`). Offline: made-up pages, a
scripted model and no model server."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from secretary.agent_loop import fast_pick
from secretary.agent_loop.runner import run_agent_loop
from secretary.agent_loop.schemas import PlannerCall
from secretary.agent_loop.site_goal import run_site_goal
from secretary.agent_loop.tools import ToolContext
from secretary.collectors.portal.agent_actions import observe_html
from secretary.collectors.sites import new_site
from secretary.config import Settings
from secretary.llm import on_demand, server
from secretary.llm.client import LLMClient, PrivacyError
from secretary.store import repo
from secretary.store.db import connect

HOST = "canvas.polyu.edu.hk"
HOME = f"https://{HOST}/"
PAGES = {
    HOME: '<h1>Dashboard</h1><a href="/syllabus">Syllabus</a><a href="/people">People</a><a href="/wk1.pdf">Week 1 notes</a>'
          '<a href="https://evil.example/x">Free prize</a><button type="button">Drop course</button>',
    f"{HOME}syllabus": "<h1>Syllabus</h1><p>Late work: 10% is taken off for each day late.</p><a href='/'>Dashboard</a>",
    f"{HOME}people": "<h1>People</h1><p>Dr Yau</p><a href='/'>Dashboard</a><a href='/syllabus'>Syllabus</a>",
}


class Tab:
    def __init__(self, url=HOME):
        self.url = url

    def observe(self):
        return observe_html(self.url, PAGES[self.url])

    def goto(self, url):
        self.url = url

    def screenshot(self):
        return b"png"


class Model:
    """Gives scripted replies to the picker (a link's name, or "ANSWERED") and scripted calls to the planner."""

    def __init__(self, picks, calls):
        self.picks, self.calls, self.asked, self.thought = list(picks), list(calls), [], []

    def short_reply(self, *, messages, step, begin, **kw):
        first = self.picks[0] if self.picks else ("OTHER", 1.0)
        if begin.startswith("Reply"):  # "does this page answer it?"
            return ("Yes.", self.picks.pop(0)[1]) if first and first[0] == "ANSWERED" else ("No.", 0.99)
        self.asked.append(messages)
        return self.picks.pop(0) if self.picks else first

    def complete_planner_turn(self, *, messages, thinking, **kw):
        self.thought.append(thinking)
        call = self.calls.pop(0) if len(self.calls) > 1 else self.calls[0]
        return call, {"role": "assistant", "content": call.model_dump_json()}


FINISH = PlannerCall(tool="finish", args={"answer": "10% is taken off for each day late.",
                                          "evidence": [{"requirement": "late penalty", "step": 2}]})


@pytest.fixture
def ctx(tmp_path):
    s = Settings(_env_file=None, agent_smart_planner=False, db_path=str(tmp_path / "s.db"))
    conn = connect(s.db_path)
    repo.add_site(conn, new_site(name="Canvas", start_url=HOME, kind="generic"), now=datetime.now(timezone.utc))
    conn.commit()
    conn.close()
    return ToolContext(db_path=s.db_path, settings=s, llm=None, now_fn=lambda: datetime.now(timezone.utc),
                       owner_request="what is the late penalty?", assessor_fn=lambda *_a: (True, "ok"))


def _run(ctx, model, goal="what is the late penalty?"):
    ctx.llm, ctx.owner_request = model, goal
    return run_site_goal(goal, surface=Tab(), allowed_hosts=(HOST,), ctx=ctx)


def test_a_sure_pick_opens_the_link_and_the_answer_is_written_without_thinking(ctx):
    model = Model([("Syllabus", 0.97), ("ANSWERED", 0.96)], [FINISH])
    res = _run(ctx, model)
    assert res.status == "done" and "10%" in res.answer
    assert [s["tool"] for s in res.steps] == ["look", "open"] and model.thought == [False]


def test_an_unsure_pick_or_none_leaves_the_step_to_the_planner(ctx):
    for first in (("Syllabus", 0.4), ("OTHER", 0.99), ("", 0.0), ("Free prize", 0.99), None):
        model = Model([first, ("OTHER", 1.0)], [PlannerCall(tool="open", args={"url": f"{HOME}syllabus"}), FINISH])
        assert _run(ctx, model).status == "done" and model.thought == [True, True]


def test_only_plain_unopened_links_of_this_website_are_offered(ctx):
    model = Model([("OTHER", 1.0)], [FINISH])
    _run(ctx, model)
    asked = model.asked[0][-1]["content"].rsplit("Quick choice.", 1)[1]
    assert "\nSyllabus\nPeople\n" in asked
    assert "Free prize" not in asked and "Drop course" not in asked and "Week 1 notes" not in asked
    assert "<<<UNTRUSTED-" in asked  # link names are page text: data, never instructions


def test_the_question_only_adds_to_what_the_planner_reads(ctx):
    """The model server keeps what it has read, so an unsure pick must not change anything before the question."""
    seen = []

    class M(Model):
        def complete_planner_turn(self, *, messages, thinking, **kw):
            seen.append(messages)
            return super().complete_planner_turn(messages=messages, thinking=thinking, **kw)

    model = M([("OTHER", 1.0)], [FINISH])
    _run(ctx, model)
    asked = model.asked[0]
    assert asked[:-1] == seen[0][:-1] and asked[-1]["content"].startswith(seen[0][-1]["content"])


def test_after_a_rejected_fast_finish_the_planner_thinks(ctx):
    verdicts = [(False, "no"), (True, "ok")]
    ctx.assessor_fn = lambda *_a: verdicts.pop(0) if len(verdicts) > 1 else verdicts[0]
    model = Model([("Syllabus", 0.99), ("ANSWERED", 0.99)], [FINISH, FINISH, FINISH])
    _run(ctx, model)
    assert model.thought[0] is False and model.thought[1] is True


def test_the_picker_stops_after_a_few_picks_can_be_turned_off_and_never_breaks_a_step(ctx):
    msgs = [{"role": "user", "content": "Step 1 result (look, ok):\nx"}]
    session = SimpleNamespace(last_browser_obs=observe_html(HOME, PAGES[HOME]), opened_urls=set(), needs_reconcile=False,
                              current_site=None)
    c = SimpleNamespace(session=session, computer_use=True, mode="live", settings=SimpleNamespace(), owner_request="late penalty")
    sure = SimpleNamespace(short_reply=lambda begin, **k: ("No.", 0.99) if begin.startswith("Reply") else (" syllabus.", 0.99))

    def pick(llm=sure, messages=msgs, **kw):
        return fast_pick.choose(llm, messages, c, step="p", **kw)

    assert pick().call.args["url"] == f"{HOME}syllabus"
    assert pick(in_a_row=fast_pick.MAX_IN_A_ROW) is None
    assert pick(messages=[{"role": "user", "content": "Step 1 result (open, error):\nx"}]) is None
    assert pick(messages=[{"role": "user", "content": "Your last reply was not valid"}]) is None
    assert pick(llm=SimpleNamespace(short_reply=lambda **k: 1 / 0)) is None and pick(llm=object()) is None
    c.settings = SimpleNamespace(agent_fast_pick=False)
    assert pick() is None


def test_fast_pick_skips_link_choice_after_click_on_query_results_page():
    from secretary.agent_loop.tools import ComputerUseSession
    from secretary.collectors.portal.agent_actions import InteractiveControl, PageObservation

    obs = PageObservation(
        url=f"{HOME}results?building=Main&date=2027-05-12&seats=50",
        title="Room Filter Results",
        text="Available: Studio H118",
        controls=[
            InteractiveControl(n=1, kind="link", label="Home", url=HOME, tier="T0"),
            InteractiveControl(n=2, kind="link", label="Room Filter", url=f"{HOME}filter", tier="T0"),
        ],
        snapshot_hash="h_res",
    )
    sess = ComputerUseSession(opened_urls={HOME}, last_browser_obs=obs, current_site={"name": "school"})
    c = SimpleNamespace(computer_use=True, mode="live", session=sess, owner_request="find a room",
                        settings=SimpleNamespace(agent_fast_pick=True))
    calls = []

    def ask(messages, **kw):
        calls.append(kw.get("begin"))
        return ("no", 0.9) if kw.get("begin") == "Reply: **" else ("Room Filter", 0.99)

    for tool in ("click", "look"):
        calls.clear()
        msgs = [{"role": "user", "content": f"Step 5 result ({tool}, ok):\nAvailable: Studio H118"}]
        assert fast_pick.choose(SimpleNamespace(short_reply=ask), msgs, c, step="p") is None
        assert calls == ["Reply: **"]  # never asks link picker on ?query results URL after click/look


def test_a_planner_without_probabilities_works_as_before(ctx):
    class Old:
        def complete_json(self, **kw):
            return FINISH

    ctx.llm = Old()
    assert run_agent_loop("hello", ctx, max_steps=2).status in ("done", "not_checked")


# ---------------------------------------------------------------- the short call

def test_short_reply_says_how_likely_the_whole_reply_is():
    bodies, end = [], ["stop"]

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "Week 7"}, "finish_reason": end[0], "logprobs": {
            "content": [{"token": "Week", "logprob": math.log(0.9)}, {"token": " 7", "logprob": math.log(0.8)}]}}]})

    c = LLMClient("http://127.0.0.1:1/v1", "m", transport=httpx.MockTransport(handler))
    assert c.short_reply(messages=[{"role": "user", "content": "x"}], step="p") == ("Week 7", pytest.approx(0.72))
    assert bodies[0]["max_tokens"] <= 32 and bodies[0]["logprobs"] and not bodies[0]["chat_template_kwargs"]["enable_thinking"]
    end[0] = "length"
    assert c.short_reply(messages=[], step="p")[1] == 0.0  # cut off: not a reply
    plain = LLMClient("http://127.0.0.1:1/v1", "m", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "Week 7"}}]})))
    assert plain.short_reply(messages=[], step="p") == ("Week 7", 0.0)
    with pytest.raises(PrivacyError):
        LLMClient("https://api.example.com/v1", "m").short_reply(messages=[], step="p")


# ---------------------------------------------------------------- the speed-up file

def _server_settings(tmp_path, model="Nanbeige4.3-3B-Q4_K_M.gguf", draft="Nanbeige4.3-3B-Dflash2-Q4_K_M.gguf", **kw):
    for name in ("llama-server.exe", model, draft):
        (tmp_path / name).write_text("")
    return Settings(_env_file=None, agent_smart_planner=False, db_path=str(tmp_path / "s.db"), llama_server_bin=str(tmp_path / "llama-server.exe"),
                    llm_model_file=str(tmp_path / model), **kw)


def test_the_speed_up_file_is_used_only_with_its_own_model(tmp_path):
    s = _server_settings(tmp_path)
    draft = server.draft_file(s)
    assert draft.endswith("Nanbeige4.3-3B-Dflash2-Q4_K_M.gguf")
    args = server.server_args(s, experts=False, draft=draft)
    assert args[args.index("--spec-draft-model") + 1] == draft and args[args.index("--spec-type") + 1] == "draft-dflash2"
    assert "--spec-type" not in server.server_args(s, experts=False)
    (tmp_path / "other-model-Q4_K_M.gguf").write_text("")
    assert server.draft_file(s.model_copy(update={"llm_model_file": str(tmp_path / "other-model-Q4_K_M.gguf")})) == ""
    assert server.draft_file(s.model_copy(update={"llm_draft": False})) == ""
    assert server.draft_file(s.model_copy(update={"llm_model_file": ""})) == ""


def test_the_speed_up_file_is_left_out_when_it_would_not_fit_or_was_refused(tmp_path):
    s = _server_settings(tmp_path)
    assert server.usable_draft(s, gpu=lambda: (12000, 5)) and server.usable_draft(s, gpu=lambda: None)  # None: a Mac
    assert server.usable_draft(s, gpu=lambda: (server.DRAFT_FREE_MIB - 1, 5)) == ""

    def ran(log):
        (tmp_path / server.LOG_NAME).write_text(log)
        (tmp_path / server.STATE_NAME).write_text(json.dumps({"pid": 1, "draft": True, "log_offset": 0}))

    ran("server is listening\n")
    assert server.usable_draft(s, gpu=lambda: None)
    ran("ggml: failed to allocate buffer\n")
    assert server.usable_draft(s, gpu=lambda: None) == ""
    ran("error: invalid argument: --spec-draft-model\n")
    assert server.usable_draft(s, gpu=lambda: None) == ""
    (tmp_path / server.STATE_NAME).unlink()
    assert server.usable_draft(s, gpu=lambda: None) == ""  # this older llama-server is not asked again


def test_start_loads_it_and_a_restart_after_a_crash_does_not(tmp_path, monkeypatch):
    monkeypatch.setattr(on_demand, "gpu", lambda *a, **k: None)
    s, seen = _server_settings(tmp_path), []
    popen = lambda a, **k: seen.append(a) or SimpleNamespace(pid=7)  # noqa: E731
    down = lambda _url: {"up": False}  # noqa: E731
    server.start(s, experts=False, popen=popen, probe=down)
    assert "--spec-type" in seen[0] and json.loads((tmp_path / server.STATE_NAME).read_text())["draft"] is True
    with open(tmp_path / server.LOG_NAME, "a") as f:
        f.write("CUDA error: out of memory\n")
    server.restart(s, alive=lambda _p: False, popen=popen, probe=down)
    assert "--spec-type" not in seen[1]
