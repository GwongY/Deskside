"""The five agent-loop gaps from the review of 1466fd8 (22 Dec 2026), and the planner address setting."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import pytest

from chat_patch import patch_chat
from secretary.agent_loop.runner import AgentRunResult, AgentTaskState
from secretary.agent_loop.schemas import BrowseArgs, DownloadArgs, LedgerEntry, PlannerCall, TaskLedger
from secretary.agent_loop.tools import ToolContext, ToolExecutionError, run_browse
from secretary.chat import service as service_mod
from secretary.chat.intents import GeneralHelpIntent, IntentEnvelope, ReadDeadlinesIntent
from secretary.chat.service import UnifiedChatService, _match_form_control
from secretary.collectors import sites as site_mod
from secretary.collectors.portal.agent_actions import InteractiveControl
from secretary.config import Settings
from secretary.llm.client import LLMClient, PrivacyError
from secretary.store import repo
from secretary.store.db import connect
from tests.test_email_send import ACCOUNT, NOW, _add_item


class _LLM:
    def offline(self) -> bool:
        return False


def _svc(tmp_path: Path, *, allow_network: bool = False, **kw) -> UnifiedChatService:
    db = tmp_path / "gaps.db"
    base = dict(db_path=db, finance_db_path=tmp_path / "f.db", data_label="simulated", agent_loop_enabled=True,
                email_send_mode="off", discord_bot_token="", discord_owner_id=0)
    base.update(kw)
    s = Settings(_env_file=None, **base)
    conn = connect(db)
    try:
        repo.add_site(conn, site_mod.new_site(name="Canvas", start_url="https://canvas.polyu.edu.hk/", kind="canvas",
                                              allowed_hosts=["canvas.polyu.edu.hk"]), now=NOW)
    finally:
        conn.close()
    return UnifiedChatService(db, s, llm=_LLM(), allow_network=allow_network)


def _result(state: AgentTaskState, status: str, pending: dict | None = None) -> AgentRunResult:
    return AgentRunResult(status=status, answer="q", sources=[], ledger=state.ledger, task_id=state.task_id,
                          steps_taken=1, invalid_calls=0, step_times_s=[], pending_approval=pending, state=state)


# --- 1. an approved change step acts, or says plainly that nothing changed --------------------------------

def test_approved_browse_never_falls_back_to_a_read(tmp_path: Path):
    svc = _svc(tmp_path)
    reads: list[str] = []
    ctx = ToolContext(db_path=svc.db_path, settings=svc.settings, llm=None, now_fn=lambda: NOW, owner_request="x",
                      portal_runner=lambda site, goal, url: reads.append(goal) or "page text")
    out = run_browse(BrowseArgs(site="Canvas", goal="register for the workshop"), ctx, approved=True)
    assert reads == [] and out.data["changed"] is False and "Nothing was changed" in out.text


def test_approved_browse_runs_the_acting_agent(tmp_path: Path):
    svc = _svc(tmp_path)
    reads, acts = [], []
    ctx = ToolContext(db_path=svc.db_path, settings=svc.settings, llm=None, now_fn=lambda: NOW, owner_request="x",
                      portal_runner=lambda site, goal, url: reads.append(goal) or "page text",
                      portal_actor=lambda site, goal, url: acts.append((site["name"], goal)) or "I stopped at Register.")
    out = run_browse(BrowseArgs(site="Canvas", goal="register for the workshop"), ctx, approved=True)
    assert reads == [] and acts == [("Canvas", "register for the workshop")] and out.text == "I stopped at Register."
    # a read that needs no approval still reads
    out2 = run_browse(BrowseArgs(site="Canvas", goal="read the notices"), ctx, approved=False)
    assert reads == ["read the notices"] and out2.text == "page text"


def test_portal_actor_points_to_the_next_browser_card(tmp_path: Path, monkeypatch):
    svc = _svc(tmp_path, allow_network=True)
    seen = {}

    def fake_run(conn, intent, now):
        seen["intent"] = intent
        return "I stopped before Register; it needs your approval.", {"action_type": "browser_step"}, None

    monkeypatch.setattr(svc, "_run_portal_goal_full", fake_run)
    text = svc._loop_portal_actor({"name": "Canvas", "start_url": "https://canvas.polyu.edu.hk/"},
                                  "register for the workshop", None)
    assert seen["intent"].url.startswith("https://canvas.polyu.edu.hk") and "continue browser step" in text


# --- 2. download, web forms and the acting browser are connected in the real app --------------------------

def test_loop_context_wires_the_live_tools(tmp_path: Path):
    live = _svc(tmp_path, allow_network=True)._build_loop_context("x")
    assert live.portal_actor and live.download_fetcher and live.web_form_filler and live.draft_sender is None
    (tmp_path / "o").mkdir()
    off = _svc(tmp_path / "o", allow_network=False)._build_loop_context("x")
    assert off.portal_actor is None and off.download_fetcher is None and off.web_form_filler is None


class _Resp:
    def __init__(self, status: int, headers: dict, body: bytes = b"") -> None:
        self.status, self.headers, self._body = status, headers, body

    def body(self) -> bytes:
        return self._body


def _fake_cdp(responses: dict):
    calls: list[str] = []

    class _Req:
        def get(self, url, **kw):
            calls.append(url)
            assert kw.get("max_redirects") == 0  # every hop is checked here, not followed by the browser
            return responses[url]

    class _Ctx:
        request = _Req()

    class _Browser:
        contexts = [_Ctx()]

    @contextmanager
    def cdp(_url):
        yield _Browser()

    return cdp, calls


def test_download_follows_redirects_only_on_the_site(tmp_path: Path, monkeypatch):
    svc = _svc(tmp_path, allow_network=True)
    site = {"name": "Canvas", "start_url": "https://canvas.polyu.edu.hk/", "allowed_hosts": ["canvas.polyu.edu.hk"]}
    ok = "https://canvas.polyu.edu.hk/files/1/download"
    cdp, calls = _fake_cdp({
        ok: _Resp(302, {"location": "/files/1/real"}),
        "https://canvas.polyu.edu.hk/files/1/real": _Resp(200, {"content-type": "application/pdf",
                                                                "content-disposition": 'attachment; filename="W3.pdf"'},
                                                          b"%PDF-1.4"),
    })
    patch_chat(monkeypatch, "connect_cdp", cdp)
    name, data = svc._loop_download_fetcher(site, DownloadArgs(site="Canvas", url=ok))
    assert (name, data) == ("W3.pdf", b"%PDF-1.4") and len(calls) == 2

    away = "https://canvas.polyu.edu.hk/files/2/download"
    cdp2, calls2 = _fake_cdp({away: _Resp(302, {"location": "https://evil.example/x.pdf"})})
    patch_chat(monkeypatch, "connect_cdp", cdp2)
    with pytest.raises(ToolExecutionError, match="outside the site"):
        svc._loop_download_fetcher(site, DownloadArgs(site="Canvas", url=away))
    assert calls2 == [away]  # the off-site address was never requested


def test_download_refuses_a_sign_in_page_and_asks_for_the_link(tmp_path: Path, monkeypatch):
    svc = _svc(tmp_path, allow_network=True)
    site = {"name": "Canvas", "start_url": "https://canvas.polyu.edu.hk/", "allowed_hosts": ["canvas.polyu.edu.hk"]}
    url = "https://canvas.polyu.edu.hk/files/3/download"
    cdp, _ = _fake_cdp({url: _Resp(200, {"content-type": "text/html; charset=utf-8"}, b"<html>")})
    patch_chat(monkeypatch, "connect_cdp", cdp)
    with pytest.raises(ToolExecutionError, match="web page"):
        svc._loop_download_fetcher(site, DownloadArgs(site="Canvas", url=url))
    with pytest.raises(ToolExecutionError, match="copy its address"):
        svc._loop_download_fetcher(site, DownloadArgs(site="Canvas"))


def _box(n: int, label: str, *, kind: str = "input", name: str = "", tier: str = "T2", type_attr: str = "text"):
    return InteractiveControl(n=n, kind=kind, label=label, name=name, tier=tier, type_attr=type_attr)


def test_form_fields_match_one_box_or_none():
    boxes = [_box(1, "Full name"), _box(2, "Email address", name="email"), _box(3, "Email (again)"),
             _box(4, "Password", tier="T3", type_attr="password"), _box(5, "Submit", kind="button")]
    assert _match_form_control(boxes, "full_name").n == 1
    assert _match_form_control(boxes, "email").n == 2  # the exact name wins over the loose label
    assert _match_form_control(boxes, "phone") is None
    assert _match_form_control(boxes, "submit") is None  # buttons are never form boxes
    assert _match_form_control([_box(1, "Phone (home)"), _box(2, "Phone (mobile)")], "phone") is None


# --- 3. a waiting question does not swallow an unrelated request -----------------------------------------

def _waiting(svc: UnifiedChatService) -> str:
    st = AgentTaskState(task_id="task_w", owner_request="find the seat rules", pending_question="Which course?")
    svc._loop_result_to_chat(_result(st, "waiting_user"))
    assert svc._waiting_user_task_id == "task_w"
    return "task_w"


def test_waiting_question_takes_an_answer_but_not_a_new_request(tmp_path: Path):
    svc = _svc(tmp_path)
    _waiting(svc)
    answer = IntentEnvelope(parsed=GeneralHelpIntent(), confidence=0.6)
    assert svc.should_use_agent_loop("COMP1011", answer) is True
    other = IntentEnvelope(parsed=ReadDeadlinesIntent(), confidence=1.0)
    assert svc.should_use_agent_loop("show my deadlines", other) is False
    assert svc._waiting_user_task_id is None and "task_w" not in svc._agent_tasks


def test_old_waiting_question_expires(tmp_path: Path):
    svc = _svc(tmp_path)
    tid = _waiting(svc)
    svc._waiting_since[tid] -= timedelta(seconds=service_mod.AGENT_QUESTION_TTL_S + 5)
    assert svc.should_use_agent_loop("COMP1011", IntentEnvelope(parsed=GeneralHelpIntent(), confidence=1.0)) is False
    assert svc._waiting_user_task_id is None


# --- 4. a Discord task keeps Discord's limits after an approval ------------------------------------------

def test_approved_step_resumes_with_the_task_s_own_place(tmp_path: Path, monkeypatch):
    from secretary.agent_loop import runner

    svc = _svc(tmp_path)
    pending = {"task_id": "task_d", "step": 1, "tool": "schedule", "args": {"kind": "watch"}, "tier": "T2"}
    st = AgentTaskState(task_id="task_d", owner_request="watch canvas", via="discord", pending_approval=pending)
    svc._agent_tasks["task_d"] = st
    seen = {}

    def fake_resume(state, ctx, **kw):
        seen["via"] = ctx.via
        state.pending_approval = None
        return _result(state, "done")

    monkeypatch.setattr(runner, "resume_agent_loop", fake_resume)
    out = svc._execute_agent_loop_step("task_d", {"step": 1, "tool": "schedule", "args": {"kind": "watch"}})
    assert out["ok"] and seen["via"] == "discord"


def test_new_task_records_where_it_started(tmp_path: Path):
    from secretary.agent_loop import run_agent_loop

    svc = _svc(tmp_path)
    ctx = svc._build_loop_context("hello", via="discord")
    res = run_agent_loop("hello", ctx, planner=lambda m, n: (PlannerCall(tool="finish", args={"answer": "hi"}), None))
    assert res.state.via == "discord"


# --- 5. email from the loop becomes the ordinary signed Send email card ----------------------------------

def _send_pending(item_id: int, to: str = "tutor@polyu.edu.hk") -> dict:
    args = {"to": to, "subject": "Extension request", "body": "Could I submit on Friday?", "item_id": str(item_id),
            "send": True}
    return {"task_id": "task_s", "step": 2, "tool": "draft", "args": args, "args_display": args, "tier": "T2S",
            "target": str(item_id), "diff_summary": "send", "question": "send?"}


def test_loop_email_becomes_a_send_email_card(tmp_path: Path):
    svc = _svc(tmp_path, allow_network=True, email_send_mode="send", outlook_send_account=ACCOUNT,
               email_send_max_per_day=5)
    conn = connect(svc.db_path)
    try:
        iid = _add_item(conn, "Lab report 3")
    finally:
        conn.close()
    st = AgentTaskState(task_id="task_s", owner_request="email tutor@polyu.edu.hk about #%d asking for Friday" % iid)
    st.ledger = TaskLedger()
    st.ledger.append(LedgerEntry(step=2, tool="draft", args_summary={}, tier="T2S", status="waiting_approval",
                                 observation="send"))
    out = svc._loop_result_to_chat(_result(st, "waiting_approval", _send_pending(iid)))
    assert out.offer["action_type"] == "send_email" and out.offer["target"] == str(iid)
    assert out.offer["arguments"]["recipient_sources"] == {"tutor@polyu.edu.hk": "typed"}
    assert "task_s" not in svc._agent_tasks  # the loop ends at the card; nothing is kept to resume


def test_loop_email_to_an_address_the_owner_did_not_type_is_only_a_draft(tmp_path: Path):
    svc = _svc(tmp_path, allow_network=True, email_send_mode="send", outlook_send_account=ACCOUNT,
               email_send_max_per_day=5)
    conn = connect(svc.db_path)
    try:
        iid = _add_item(conn, "Lab report 3")
    finally:
        conn.close()
    st = AgentTaskState(task_id="task_s", owner_request=f"ask my tutor about #{iid}")
    out = svc._loop_result_to_chat(_result(st, "waiting_approval", _send_pending(iid, "evil@attacker.test")))
    assert out.offer is None and "Who should get it" in out.summary_text and "Draft (not sent)" in out.summary_text


# --- small: the planner address setting, loopback only -----------------------------------------------------

def test_planner_base_url_override_must_be_loopback():
    llm = LLMClient(base_url="http://127.0.0.1:8080/v1", model="m")
    with pytest.raises(PrivacyError):
        llm.complete_planner_turn(messages=[{"role": "user", "content": "x"}], schema=PlannerCall,
                                  base_url_override="https://api.example.com/v1")
