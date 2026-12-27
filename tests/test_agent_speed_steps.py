"""What makes the agent loop faster must not change what it does: the page wait, the bounded messages, replies cut short."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from secretary.agent_loop import runner
from secretary.agent_loop.assessor import EvidenceVerdict
from secretary.agent_loop.runner import _begins_not_there, _default_planner, _messages_for_planner, _with_live_ledger
from secretary.agent_loop.schemas import FinishCall, LedgerEntry, PlannerCall, TaskLedger
from secretary.agent_loop.tools import ComputerUseSession, ToolContext
from secretary.collectors.portal.browser_surface import PlaywrightBrowserSurface
from secretary.config import Settings
from secretary.llm.client import LLMClient, ReplyCutShort
from secretary.safety.untrusted import wrap_untrusted

HOST = "canvas.example.edu.hk"


# ---- a short page that is finished is read at once

class _Page:
    """Answers `evaluate` with [ready state, elements, characters] and counts the slow waits."""

    def __init__(self, sizes: list[list[Any]], text: str = "Lab 2 is due on Friday at noon in room Y409, says the page.") -> None:
        self.sizes, self.text, self.idle_waits, self.listeners = sizes, text, 0, {}
        self.loading_looks, self.loads_for = 0, 0
        self.url = f"https://{HOST}/"
        self.context = SimpleNamespace(pages=[self])

    def on(self, name: str, fn: Any) -> None:
        self.listeners[name] = fn

    def evaluate(self, js: str) -> Any:
        if "loading" in js:
            self.loading_looks += 1
            return self.loading_looks <= self.loads_for
        return self.sizes.pop(0) if len(self.sizes) > 1 else self.sizes[0]

    def wait_for_timeout(self, _ms: int) -> None:
        pass

    def inner_text(self, _sel: str, **_kw: Any) -> str:
        return self.text

    def wait_for_load_state(self, state: str, **_kw: Any) -> None:
        self.idle_waits += state == "networkidle"


def _waits(page: _Page, *, asks: bool = False) -> int:
    s = PlaywrightBrowserSurface(page, allowed_hosts=[HOST])
    if asks:
        page.listeners["request"](SimpleNamespace(url="x"))
    s._wait_loaded()
    return page.idle_waits


def test_a_finished_short_page_is_read_without_the_long_wait():
    assert _waits(_Page([["complete", 30, 60]])) == 0


@pytest.mark.parametrize("sizes", [
    [["interactive", 30, 60]],  # still loading
    [["complete", 4, 10]],  # almost nothing on it yet
    [["complete", 30, 60], ["complete", 44, 180]],  # content still arrives
])
def test_a_page_that_may_not_be_finished_is_waited_for_as_before(sizes):
    assert _waits(_Page(sizes)) == 1


def test_a_page_that_still_asks_for_data_is_waited_for():
    page = _Page([["complete", 30, 60]])
    assert _waits(page, asks=True) == 1


def test_an_answered_request_no_longer_counts():
    page = _Page([["complete", 30, 60]])
    s = PlaywrightBrowserSurface(page, allowed_hosts=[HOST])
    r = SimpleNamespace(url="x")
    page.listeners["request"](r)
    page.listeners["requestfailed"](r)
    s._wait_loaded()
    assert page.idle_waits == 0


def test_a_page_that_says_loading_is_given_time_and_one_that_always_does_only_once():
    page = _Page([["complete", 30, 60]])
    page.loads_for = 12
    _waits(page)
    assert page.loading_looks == 13
    page.loads_for, page.loading_looks = 10_000, 0
    s = PlaywrightBrowserSurface(page, allowed_hosts=[HOST])
    s._wait_loaded()
    looked = page.loading_looks
    s._wait_loaded()
    assert 10 < looked < 100 and page.loading_looks == looked


# ---- what the planner is sent keeps its beginning, stays bounded and stays wrapped

def _task(steps: int, size: int = 3_500) -> list[dict[str, Any]]:
    out = [{"role": "system", "content": "s" * 7_500}, {"role": "user", "content": "Owner request: find it"}]
    for n in range(1, steps + 1):
        out += [{"role": "assistant", "content": '{"tool":"open"}'},
                {"role": "user", "content": f"Step {n} result (open, ok):\n{wrap_untrusted('p' * size, source='page')}\n\nChoose the next tool call."}]
    return out


def test_old_pages_are_cut_in_groups_so_that_the_beginning_rarely_changes():
    whole = _task(30)
    changed, before = 0, None
    for n in range(1, 31):
        sent = _messages_for_planner(whole[: 2 + 2 * n])
        if before is not None:
            changed += any(a != b for a, b in zip(before, sent))
        before = sent
        assert sum(len(m["content"]) for m in sent) <= runner.MAX_PLANNER_CHARS
    assert changed <= 10  # one more page was cut at nearly every step before


def test_a_cut_page_keeps_its_wrapper_and_the_newest_pages_stay_whole():
    sent = _messages_for_planner(_task(9))
    cut = [m["content"] for m in sent if "only its beginning kept" in m["content"]]
    assert cut and all(c.count("<<<UNTRUSTED-") == c.count("<<<END-UNTRUSTED-") == 1 and c.endswith(">>>") for c in cut)
    assert "p" * 3_500 in sent[-1]["content"] and "p" * 3_500 in sent[-3]["content"]


def test_the_step_list_does_not_repeat_a_page_shown_above():
    ledger = TaskLedger()
    for n in (1, 2):
        ledger.append(LedgerEntry(step=n, tool="open", args_summary={"url": f"https://{HOST}/{n}"}, tier="T0", status="ok",
                                  observation=f"observation {n}"))
    msgs = [{"role": "system", "content": "s"},
            {"role": "user", "content": "Step 2 result (open, ok):\nx\n\nChoose the next tool call."}]
    last = _with_live_ledger(msgs, ledger)[-1]["content"]
    assert "observation 1" in last and "observation 2" not in last and f"https://{HOST}/2" in last


def test_the_forms_still_accept_the_whole_reply():
    assert EvidenceVerdict.model_validate({"proved": True}).proved
    assert not EvidenceVerdict.model_validate({"proved": False, "reason": "another course"}).proved
    json.dumps(PlannerCall.model_json_schema())


# ---- a reply that will not be used is not written to its end

def test_not_there_is_seen_while_the_reply_is_written():
    begun = '{"tool": "finish", "args": {"answer": "The midterm date is not shown'
    assert _begins_not_there(begun) == "The midterm date is not shown"
    assert _begins_not_there('{"tool": "finish", "args": {"answer": "It is on 5 March.", "sources": ["not found"]') is None
    assert _begins_not_there('{"tool": "click", "args": {"n": 1}, "reason": "The date is not shown here"') is None


def _client(handler: Any) -> LLMClient:
    return LLMClient("http://127.0.0.1:8080/v1", "m", transport=httpx.MockTransport(handler))


def _sse(*parts: str) -> bytes:
    rows = [json.dumps({"choices": [{"delta": {"content": p}}]}, ensure_ascii=False) for p in parts]
    return "".join(f"data: {r}\n\n" for r in [*rows, json.dumps({"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 3}}), "[DONE]"]).encode()


def _turn(c: LLMClient, stop: Any) -> Any:
    return c.complete_planner_turn(messages=[{"role": "user", "content": "x"}], schema=PlannerCall, thinking=False, stop_when=stop)


def test_a_reply_read_as_it_is_written_is_the_same_reply():
    seen: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            seen.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=_sse('{"tool":"finish","args":{"answer":"星期五\u2028中午"', '},"reason":""}'))

    call, msg = _turn(_client(handler), lambda _t: False)
    assert call.tool == "finish" and call.args["answer"] == "星期五\u2028中午" and msg["content"].endswith("}")
    assert seen[-1]["stream"] is True


def test_a_reply_is_stopped_as_soon_as_it_is_clear():
    c = _client(lambda _r: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse("ab", "cd", "ef")))
    with pytest.raises(ReplyCutShort) as cut:
        _turn(c, lambda t: "c" in t)
    assert cut.value.text == "abcd"


def test_a_server_that_does_not_stream_still_works():
    body = {"choices": [{"message": {"content": '{"tool":"look","args":{},"reason":""}'}}], "usage": {}}
    call, _ = _turn(_client(lambda _r: httpx.Response(200, json=body)), lambda _t: False)
    assert call.tool == "look"


class _Writes:
    """A model whose quick reply begins with "it is not there"."""

    def __init__(self) -> None:
        self.thinking: list[bool] = []

    def complete_planner_turn(self, *, thinking: bool, stop_when: Any = None, **_kw: Any) -> Any:
        self.thinking.append(thinking)
        text = '{"tool":"finish","args":{"answer":"The date is not shown'
        if stop_when is not None and stop_when(text):
            raise ReplyCutShort(text)
        call = PlannerCall(tool="finish", args={"answer": "The date is not shown anywhere on the site."}, reason="")
        return call, {"role": "assistant", "content": call.model_dump_json()}


class _SaysYes(_Writes):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[Any] = []

    def short_reply(self, **_kw: Any) -> tuple[str, float]:
        return "Yes", 0.99

    def complete_planner_turn(self, *, schema: Any, **_kw: Any) -> Any:
        self.forms.append(schema)
        call = PlannerCall(tool="finish", args={"answer": "60%"}, reason="")
        return call, {"role": "assistant", "content": call.model_dump_json()}


@pytest.mark.parametrize("request_text,form", [("How much is the exam worth?", FinishCall), ("Save the week 5 sheet", PlannerCall)])
def test_a_question_whose_answer_is_on_the_page_can_only_be_finished(tmp_path: Path, request_text, form):
    s = Settings(_env_file=None, agent_smart_planner=True, agent_fast_pick=True, db_path=str(tmp_path / "s.db"))
    llm = _SaysYes()
    ctx = ToolContext(db_path=s.db_path, settings=s, llm=llm, now_fn=lambda: datetime(2026, 12, 27, tzinfo=timezone.utc),
                      owner_request=request_text, computer_use=True, mode="live", session=ComputerUseSession())
    _default_planner(ctx)([{"role": "user", "content": "Step 1 result (open, ok): Final exam 60%"}], 1)
    assert llm.forms == [form]
    assert FinishCall.model_json_schema()["properties"]["tool"] == {"const": "finish"}
    assert set(FinishCall.model_json_schema()["properties"]["args"]["properties"]) == {"answer", "evidence"}  # sources come from the steps


@pytest.mark.parametrize("goes_back,thought", [(True, [False]), (False, [False, True])])
def test_not_there_is_thought_through_only_when_it_may_be_the_answer(tmp_path: Path, goes_back, thought):
    s = Settings(_env_file=None, agent_smart_planner=True, agent_fast_pick=False, db_path=str(tmp_path / "s.db"))
    llm = _Writes()
    ctx = ToolContext(db_path=s.db_path, settings=s, llm=llm, now_fn=lambda: datetime(2026, 12, 27, tzinfo=timezone.utc),
                      owner_request="When is the midterm?", computer_use=True, mode="live", session=ComputerUseSession())
    call, _ = _default_planner(ctx, lambda _a, _n: goes_back)([{"role": "user", "content": "Step 1 result (open, ok): page"}], 1)
    assert llm.thinking == thought
    # a half-written answer is never the one that is judged
    assert call.args["answer"].endswith("." if not goes_back else "shown")


# ---- pages read at the same time, and a stop for thinking (27 Dec, ideas from Bosco's research)

def _site_session():
    from secretary.agent_loop.browser_steps import ComputerUseSession

    s = ComputerUseSession(current_site={"name": "Canvas"})
    s.seen_links = {f"https://canvas.polyu.edu.hk/c/{x}": x.capitalize() for x in ("assignments", "syllabus", "announcements")}
    return s


def test_likely_pages_are_judged_one_by_one_before_they_are_read_together(monkeypatch):
    from types import SimpleNamespace as N

    from secretary.agent_loop import runner

    judged = []

    def gate(tool, args, _ctx):
        judged.append((tool, args.url))
        return N(decision="block" if "syllabus" in args.url else "allow")

    monkeypatch.setattr(runner, "evaluate_call", gate)
    ctx = N(settings=N(), browser_steps=N(open_together=None), gate_ctx=lambda: None)
    state = N(session=_site_session())
    places = [f"{label}: {url}" for url, label in state.session.seen_links.items()]
    first, rest = runner._read_together(places, state, ctx)
    assert first.url.endswith("/assignments") and [u.rsplit("/", 1)[1] for u in rest] == ["announcements"]
    assert len(judged) == 3 and {t for t, _ in judged} == {"open"}
    assert runner._read_together(places[:1], state, ctx) is None  # one page is opened as before
    ctx.settings = N(agent_read_together=False)
    assert runner._read_together(places, state, ctx) is None


def test_pages_read_together_show_their_text_but_only_the_open_page_has_numbers():
    from types import SimpleNamespace as N

    from secretary.agent_loop.schemas import MAX_OBSERVATION_CHARS
    from secretary.agent_loop.tools import _format_browser_obs

    def page(name):
        link = N(n=1, label=f"Link on {name}", kind="link", tier="T0", url=f"https://canvas.polyu.edu.hk/{name}/1", options=(), value="", state="")
        return N(url=f"https://canvas.polyu.edu.hk/{name}", title=name, snapshot_hash="a" * 16, controls=(link,),
                 text="\n".join([f"{name} line {i} " + "x" * 60 for i in range(90)] + [f"The late penalty on {name} is 10%"]))

    ctx = N(owner_request="what is the late penalty", session=_site_session())
    text = _format_browser_obs(page("open"), ctx, [page("second"), page("third")])
    assert len(text) < MAX_OBSERVATION_CHARS
    assert all(f"The late penalty on {x} is 10%" in text for x in ("open", "second", "third"))
    assert "Link on open" in text and "Link on second" not in text
    assert "https://canvas.polyu.edu.hk/second" in ctx.session.opened_urls


def test_a_side_page_that_fails_or_wants_a_password_is_left_out_and_every_tab_is_closed():
    from types import SimpleNamespace as N

    from secretary.agent_loop.browser_steps import BrowserStepController

    closed = []

    class Surface:
        def goto(self, url):
            pass

        def observe(self):
            return "front"

        def start_reading(self, url):
            if url.endswith("broken"):
                raise RuntimeError("no tab")
            return N(finish_reading=lambda: closed.append(url) or (None if "login" in url else url))

    host = ("canvas.polyu.edu.hk",)
    base = "https://canvas.polyu.edu.hk/"
    obs, rest = BrowserStepController(Surface(), allowed_hosts=host).open_together(
        base, [base + "a", base + "login", base + "broken", "https://elsewhere.example/x"], host)
    assert obs == "front" and rest == [base + "a"] and closed == [base + "a", base + "login"]


def test_the_thinking_stop_is_sent_only_with_thinking():
    import json

    import httpx

    from secretary.agent_loop.schemas import PlannerCall
    from secretary.llm.client import LLMClient

    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"tool": "look", "args": {}}'}}], "usage": {}})

    llm = LLMClient.__new__(LLMClient)
    try:
        llm = LLMClient("http://127.0.0.1:9/v1", "m", transport=httpx.MockTransport(answer))
    except TypeError:
        llm = LLMClient("http://127.0.0.1:9/v1", "m")
        llm._http = httpx.Client(transport=httpx.MockTransport(answer))
    for thinking in (True, False):
        llm._planner_attempt(messages=[{"role": "user", "content": "x"}], schema=PlannerCall, step="s", max_tokens=9, temperature=0.0,
                             thinking=thinking, preserve_thinking=True, model="m", use_template_kwargs=True, use_json_schema=True,
                             base_url="http://127.0.0.1:9/v1", thinking_stop=128)
    assert sent[0]["reasoning_budget_tokens"] == 128 and "reasoning_budget_tokens" not in sent[1]
