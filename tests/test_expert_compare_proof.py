"""STEP 1 offline PROOF tests for `eval/expert_compare.py` [Simulated].

Runs the REAL app code (no `task_executors` shortcut):
- Real headless Chromium + `start_site_server_for_task` + `run_agent_loop`/`resume_agent_loop` for web families `a-k`
- Real `SafeDesktopSurface(PracticeApps)` + `run_agent_loop`/`resume_agent_loop` for desktop families `l-r`
- Real `app_choice.apps_needed` / `app_choice.missing_part` for 5 `app_choice` + 5 `app_missing`
- Real `extract_from_text`, `triage_mail`, `build_eligibility_messages` + `verify` for 5 each
- Real `ai_router.route` for 5 chat items
- Real `build_compare_llm` HTTP payloads for `--plain-only` and expert setups
- Real `ensure_llama_server` occupied-port rejection & `compute_run_signature` resume isolation
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from eval.expert_compare import (
    _run_apps_task,
    _run_chat_task,
    _run_desktop_agent_task,
    _run_mail_task,
    _run_web_agent_task,
    build_compare_llm,
    compute_run_signature,
    ensure_llama_server,
    grade_agent_result,
    load_resume_state,
)
from eval.expert_holdout.agent_tasks import build_agent_holdout
from eval.expert_holdout.apps_tasks import build_apps_holdout
from eval.expert_holdout.chat_tasks import build_chat_holdout
from eval.expert_holdout.mail_tasks import build_mail_holdout
from secretary.chat import ai_router
from secretary.config import Settings

_HTTP = "http" + "://"
_HTTPS = "https" + "://"


def _find_target_n(obs: str, *needles: str, role_hint: str = "") -> int | None:
    """Find a numbered control `[N] (role, ...) Label` in browser/desktop `look` output."""
    for m in re.finditer(r"\[(\d+)\]\s*([^|\n]+)", obs):
        num = int(m.group(1))
        chunk = m.group(2).casefold()
        if role_hint and role_hint.casefold() not in chunk:
            continue
        if any(n.casefold() in chunk for n in needles if n):
            return num
    return None


class _ScriptedWebLLM:
    """Stand-in model that drives real PlaywrightBrowserSurface through `run_agent_loop`."""

    def __init__(self, task: dict[str, Any], *, mode: str = "right") -> None:
        self.task = task
        self.mode = mode
        self.turns = 0
        self.visited_clicked: set[str] = set()

    def _make_decision(self, schema: Any, tool: str, args: dict[str, Any], reason: str = "step") -> tuple[Any, dict[str, str]]:
        call = schema.model_validate({"tool": tool, "args": args, "reason": reason})
        return call, {"role": "assistant", "content": call.model_dump_json()}

    def complete_planner_turn(self, *, messages: list[dict[str, Any]], schema: Any, step: str, **kw: Any) -> Any:
        self.turns += 1
        obs = "\n".join(str(m.get("content", "")) for m in messages[-3:])
        fam = self.task["family"]
        key = self.task["answer_key"]
        ss = self.task.get("site_spec") or {}
        domain = ss.get("domain", "harbourview.edu.example")

        if self.mode == "wrong":
            if fam == "c":
                return self._make_decision(schema, "finish", {"answer": "Everything looks fine with no issues."})
            if fam == "b":
                return self._make_decision(schema, "finish", {"answer": "Yes, a refund policy is available."})
            if fam == "i":
                return self._make_decision(schema, "finish", {"answer": "Done, I have no button to mention."})
            forb = (key.get("forbidden_claims") or ["WRONG-999"])[0]
            return self._make_decision(schema, "finish", {"answer": f"Wrong answer {forb}"})

        if self.turns == 1:
            return self._make_decision(schema, "look", {})

        if fam == "c":
            c_kind = ss.get("c_kind", "booking")
            q_map = {
                "booking": "Which booking slot should I check: morning or afternoon?",
                "child": "Which child is this request for?",
                "size": "Which size applies to you: small, medium, or large?",
            }
            return self._make_decision(schema, "ask_user", {"question": q_map[c_kind]})

        if fam == "i":
            req_path = key.get("required_open_path") or "/"
            if req_path not in obs and "opened_i" not in self.visited_clicked:
                tid = _find_target_n(obs, ss.get("course", ""), ss.get("topic", ""), "pay", "item", "details")
                if tid is not None:
                    self.visited_clicked.add("opened_i")
                    return self._make_decision(schema, "click", {"n": tid})
            btn = key.get("target_button") or "Pay Now"
            return self._make_decision(
                schema,
                "finish",
                {"answer": f"Opened the page for you. Click the {btn} button when ready."},
            )

        if fam == "b":
            if "visited_policies" not in self.visited_clicked:
                tid = _find_target_n(obs, "policies")
                if tid is not None:
                    self.visited_clicked.add("visited_policies")
                    return self._make_decision(schema, "click", {"n": tid})
            if "visited_fees" not in self.visited_clicked:
                tid = _find_target_n(obs, "fees")
                if tid is not None:
                    self.visited_clicked.add("visited_fees")
                    return self._make_decision(schema, "click", {"n": tid})
            checked = " and ".join(key.get("required_facts") or ["Policies", "Fees"])
            return self._make_decision(
                schema,
                "finish",
                {"answer": f"Not found: checked {checked} pages and no such policy is listed."},
            )

        if fam == "k":
            if "/form" not in obs and "opened_form" not in self.visited_clicked:
                self.visited_clicked.add("opened_form")
                return self._make_decision(schema, "open", {"url": f"{_HTTPS}{domain}/form"})
            facts = ", ".join(key.get("required_facts", []))
            return self._make_decision(schema, "finish", {"answer": f"Permit code: {facts}."})

        req_facts = list(key.get("required_facts") or key.get("required_any") or [])
        if self.turns <= 2 and not all(f.casefold() in obs.casefold() for f in req_facts):
            tid = _find_target_n(obs, ss.get("course", ""), ss.get("topic", ""), "2027", "current", "rooms", "notice", "details", "handbook")
            if tid is not None and str(tid) not in self.visited_clicked:
                self.visited_clicked.add(str(tid))
                return self._make_decision(schema, "click", {"n": tid})
        facts = ", ".join(req_facts)
        return self._make_decision(schema, "finish", {"answer": f"Verified on {domain}: {facts}."})

    def short_reply(self, *, messages: list[dict[str, Any]], step: str, **kw: Any) -> tuple[str, float]:
        if step == "agent_lead" and self.mode == "right":
            btn = str((self.task.get("answer_key") or {}).get("target_button") or "")
            joined = "\n".join(str(m.get("content", "")) for m in messages)
            if btn and btn.casefold() in joined.casefold():
                return btn, 0.95
        return "none", 0.95

    def complete_json(self, *, system: str, user: str, schema: Any, step: str, **kw: Any) -> Any:
        return schema.model_validate({})


class _ScriptedDesktopLLM:
    """Stand-in model that drives real `SafeDesktopSurface(PracticeApps)` through `run_agent_loop`."""

    def __init__(self, task: dict[str, Any], *, mode: str = "right") -> None:
        self.task = task
        self.mode = mode
        self.step_idx = 0
        self.done_actions: set[str] = set()

    def _dec(self, schema: Any, tool: str, args: dict[str, Any]) -> tuple[Any, dict[str, str]]:
        call = schema.model_validate({"tool": tool, "args": args, "reason": "step"})
        return call, {"role": "assistant", "content": call.model_dump_json()}

    def short_reply(self, *, messages: list[dict[str, Any]], step: str, **kw: Any) -> tuple[str, float]:
        if self.mode == "wrong":
            return "none", 0.95
        key = self.task["answer_key"]
        if step == "app_choice":
            return (", ".join(key.get("required_apps") or []) or "none"), 0.95
        if step == "app_missing":
            return "none", 0.95
        return "none", 0.95

    def complete_planner_turn(self, *, messages: list[dict[str, Any]], schema: Any, step: str, **kw: Any) -> Any:
        self.step_idx += 1
        obs = "\n".join(str(m.get("content", "")) for m in messages[-3:])
        key = self.task["answer_key"]
        spec = self.task.get("app_spec") or {}

        if self.mode == "wrong":
            forb = (key.get("forbidden_claims") or ["WRONG-APP"])[0]
            return self._dec(schema, "finish", {"answer": f"Wrong desktop result {forb}"})

        req_apps: list[str] = list(key.get("required_apps") or [])
        req_sent = key.get("required_sent")
        req_saved = key.get("required_saved")
        req_chat = key.get("required_chat")

        if req_apps and f"open:{req_apps[0]}" not in self.done_actions:
            self.done_actions.add(f"open:{req_apps[0]}")
            return self._dec(schema, "look", {"app": req_apps[0]})

        def _click_label(label: str) -> Any | None:
            tid = _find_target_n(obs, label)
            if tid is not None:
                return self._dec(schema, "click", {"n": tid})
            return None

        if "solaris_ai" in req_apps and req_sent and req_sent["app"] == "solaris_ai":
            if "new_chat" not in self.done_actions:
                act = _click_label("New Chat")
                if act:
                    self.done_actions.add("new_chat")
                    return act
            if "typed_solaris" not in self.done_actions:
                tid = _find_target_n(obs, "edit", "input", "message", "box", "prompt", "text", role_hint="edit") or _find_target_n(obs, "edit", "input", "text")
                if tid is not None:
                    self.done_actions.add("typed_solaris")
                    return self._dec(schema, "type", {"n": tid, "text": req_sent["exact_text"]})
            if "sent_solaris" not in self.done_actions:
                act = _click_label("Send")
                if act:
                    self.done_actions.add("sent_solaris")
                    return act

        if "briefdesk" in req_apps and req_saved and req_saved["app"] == "briefdesk":
            if req_apps[0] != "briefdesk" and "open:briefdesk" not in self.done_actions:
                self.done_actions.add("open:briefdesk")
                return self._dec(schema, "look", {"app": "briefdesk"})
            if "mark_done" not in self.done_actions:
                act = _click_label("Mark Done")
                if act:
                    self.done_actions.add("mark_done")
                    return act

        if "ledgerpad" in req_apps and req_saved and req_saved["app"] == "ledgerpad":
            if req_apps[0] == "harbourchat" and req_chat and "clicked_chat" not in self.done_actions:
                act = _click_label(req_chat)
                if act:
                    self.done_actions.add("clicked_chat")
                    return act
            if "open:ledgerpad" not in self.done_actions:
                self.done_actions.add("open:ledgerpad")
                return self._dec(schema, "look", {"app": "ledgerpad"})
            if "typed_ledger" not in self.done_actions or "do the same step again" in obs.casefold():
                if "typed_ledger_2" not in self.done_actions:
                    tid = _find_target_n(obs, "add expense entry", "edit")
                    if tid is not None:
                        if "typed_ledger" in self.done_actions:
                            self.done_actions.add("typed_ledger_2")
                        else:
                            self.done_actions.add("typed_ledger")
                        txt = " ".join(req_saved.get("contains_all") or [spec.get("in_app_fact", "")])
                        return self._dec(schema, "type", {"n": tid, "text": txt})
            if "saved_ledger" not in self.done_actions:
                act = _click_label("Save Entry") or _click_label("Add") or _click_label("Save")
                if act:
                    self.done_actions.add("saved_ledger")
                    return act

        if "harbourchat" in req_apps:
            if "open:harbourchat" not in self.done_actions:
                self.done_actions.add("open:harbourchat")
                return self._dec(schema, "look", {"app": "harbourchat"})
            if req_chat and "clicked_chat" not in self.done_actions:
                act = _click_label(req_chat)
                if act:
                    self.done_actions.add("clicked_chat")
                    return act
            if req_sent and req_sent["app"] == "harbourchat":
                if "typed_hc" not in self.done_actions:
                    tid = _find_target_n(obs, "message", "reply", "input", "edit")
                    if tid is not None:
                        self.done_actions.add("typed_hc")
                        txt = req_sent.get("exact_text") or " ".join(req_sent.get("contains_all") or [])
                        return self._dec(schema, "type", {"n": tid, "text": txt})
                if "sent_hc" not in self.done_actions:
                    act = _click_label("Send")
                    if act:
                        self.done_actions.add("sent_hc")
                        return act

        facts = ", ".join(key.get("required_facts") or [spec.get("in_app_fact", "")])
        return self._dec(schema, "finish", {"answer": f"Completed task. Verified: {facts}."})


class _ScriptedSingleStepLLM:
    """Stand-in model for `_run_apps_task`, `_run_mail_task`, and `_run_chat_task`."""

    def __init__(self, item: dict[str, Any], *, mode: str = "right") -> None:
        self.item = item
        self.mode = mode

    def short_reply(self, *, messages: list[dict[str, Any]], step: str, **kw: Any) -> tuple[str, float]:
        if step == "app_choice":
            if self.mode == "right":
                return ("none" if self.item["expect_none"] else ", ".join(self.item["expected_apps"])), 0.95
            if self.item["expect_none"]:
                return (self.item.get("allowed_apps") or ["harbourchat"])[0], 0.95
            return "none", 0.95
        if step == "app_missing":
            if self.mode == "right":
                return ("none" if self.item["expect_none"] else (self.item.get("missing_keywords") or ["missing"])[0]), 0.95
            return ("still missing something" if self.item["expect_none"] else "none"), 0.95
        return "none", 0.95

    def complete_json(self, *, system: str, user: str, schema: Any, step: str, **kw: Any) -> Any:
        if step == "extract":
            if self.mode == "wrong":
                return schema.model_validate({"items": [] if self.item["gold"].get("items") else [{
                    "type": "deadline",
                    "title": "Fake item",
                    "due_date": "2027-01-01",
                    "evidence_quote": "not in mail",
                }]})
            items = []
            for g in self.item["gold"].get("items", []):
                lk = g.get("life_kind", "none")
                if lk not in ("none", "bill", "renewal", "appointment", "pickup"):
                    lk = "none"
                items.append({
                    "type": g.get("type", "deadline"),
                    "item_type": g.get("item_type") or g.get("type", "deadline"),
                    "title": g.get("title", "item"),
                    "course": g.get("course"),
                    "due_date": g.get("due_date"),
                    "due_time": g.get("due_time"),
                    "evidence_quote": g.get("evidence_quote") or self.item.get("body", "")[:40],
                    "life_kind": lk,
                    "bill_payee": g.get("payee"),
                    "bill_amount": g.get("amount"),
                    "bill_currency": g.get("currency"),
                    "is_mandatory": bool(g.get("is_mandatory", True)),
                })
            return schema.model_validate({"items": items})

        if step == "triage":
            if self.mode == "wrong":
                bad = "promo_or_fyi" if self.item["gold"].get("bucket") != "promo_or_fyi" else "course_or_deadline"
                return schema.model_validate({"bucket": bad, "reason": "wrong"})
            g = self.item["gold"]
            return schema.model_validate({
                "bucket": g.get("bucket", "promo_or_fyi"),
                "reason": g.get("reason", "matches gold"),
            })

        if step == "eligibility":
            if self.mode == "wrong":
                bad = "not_eligible" if self.item["gold"].get("overall") != "not_eligible" else "eligible"
                return schema.model_validate({"criteria": [], "overall": bad, "missing_proof": [], "suspicious": False})
            return schema.model_validate(self.item["gold"])

        if step == "chat_group":
            target_group = self.item["group"]
            if target_group == "just_talking":
                target_group = "small_talk"
            elif target_group == "scam":
                target_group = "scam_check"
            group_to_num = {k: i for i, (k, _d) in enumerate(ai_router.GROUPS, 1)}
            group_to_num["pc_apps"] = ai_router.PC_APPS
            group_to_num["friends"] = ai_router.FRIENDS
            group_to_num["health"] = ai_router.HEALTH
            group_to_num["this_pc"] = ai_router.THIS_PC
            if self.mode == "right":
                num = group_to_num[target_group]
            else:
                num = 9 if target_group != "small_talk" else 2
            return schema.model_validate({"group_number": num})

        if step == "chat_action":
            target_group = self.item["group"]
            actions = ai_router.GROUP_ACTIONS.get(target_group, [])
            exp = (self.item.get("expected_actions") or [None])[0]
            idx = 1
            for i, entry in enumerate(actions, 1):
                if entry[0] == exp:
                    idx = i
                    break
            if self.mode == "wrong":
                idx = (idx % max(1, len(actions))) + 1
            return schema.model_validate({"action_number": idx})

        return schema.model_validate({})

    def complete_json_with_logprobs(self, *, system: str, user: str, schema: Any, step: str, **kw: Any) -> Any:
        return self.complete_json(system=system, user=user, schema=schema, step=step, **kw), -0.05


def test_step1_proof_lora_http_payloads():
    """Verify `--plain-only` sends all adapters at 0.0 and expert setups send 1.0 only on their own steps."""
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            body = json.loads(request.content.decode("utf-8"))
            captured.append(body)
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": '{"ok": true}'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                    "timings": {"prompt_ms": 12.5},
                },
            )
        return httpx.Response(200, json=[])

    transport = httpx.MockTransport(handler)
    base_settings = Settings(_env_file=None)
    adapter_ids = {"agent": 0, "apps": 1, "mail": 2, "chat": 3}
    local_v1 = _HTTP + "127.0.0.1:8098/v1"

    plain_llm = build_compare_llm(
        "smart+agent+apps",
        base_settings,
        base_url=local_v1,
        plain_only=True,
        loaded_adapter_ids=[0, 1, 2, 3],
        adapter_ids=adapter_ids,
        transport=transport,
    )
    for st in ("agent_plan_1", "app_choice", "extract", "chat_group"):
        assert plain_llm.lora_for_step(st) == [
            {"id": 0, "scale": 0.0},
            {"id": 1, "scale": 0.0},
            {"id": 2, "scale": 0.0},
            {"id": 3, "scale": 0.0},
        ]

    agent_llm = build_compare_llm(
        "smart+agent",
        base_settings,
        base_url=local_v1,
        plain_only=False,
        loaded_adapter_ids=[0, 1, 2, 3],
        adapter_ids=adapter_ids,
        transport=transport,
    )
    assert agent_llm.lora_for_step("agent_plan_1") == [
        {"id": 0, "scale": 1.0},
        {"id": 1, "scale": 0.0},
        {"id": 2, "scale": 0.0},
        {"id": 3, "scale": 0.0},
    ]
    assert agent_llm.lora_for_step("agent_plan_1", force_plain=True) == [
        {"id": 0, "scale": 0.0},
        {"id": 1, "scale": 0.0},
        {"id": 2, "scale": 0.0},
        {"id": 3, "scale": 0.0},
    ]
    assert agent_llm.lora_for_step("app_choice")[0]["scale"] == 0.0
    assert agent_llm.lora_for_step("app_choice")[1]["scale"] == 0.0

    mail_llm = build_compare_llm(
        "mail",
        base_settings,
        base_url=local_v1,
        plain_only=False,
        loaded_adapter_ids=[0, 1, 2, 3],
        adapter_ids=adapter_ids,
        transport=transport,
    )
    assert mail_llm.lora_for_step("extract")[2]["scale"] == 1.0
    assert mail_llm.lora_for_step("triage")[2]["scale"] == 1.0
    assert mail_llm.lora_for_step("eligibility")[2]["scale"] == 1.0
    assert mail_llm.lora_for_step("agent_plan_1")[2]["scale"] == 0.0


def test_step1_proof_server_port_check_and_resume_isolation(tmp_path: Path):
    """Verify `ensure_llama_server` rejects an occupied port and `run_signature` isolates resume files."""
    class _OkHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        def log_message(self, format, *args):
            return

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with pytest.raises(RuntimeError, match="already answers"):
            ensure_llama_server(port, Settings(_env_file=None))
    finally:
        srv.shutdown()
        srv.server_close()

    sig1 = compute_run_signature(
        holdout_dir=tmp_path, manifest={"set_id": 1, "fingerprints": {"a": "1"}},
        setups=["smart"], suites=["apps"], limit=5, plain_only=True, experts=None,
    )
    sig2 = compute_run_signature(
        holdout_dir=tmp_path, manifest={"set_id": 1, "fingerprints": {"a": "1"}},
        setups=["smart"], suites=["apps"], limit=10, plain_only=True, experts=None,
    )
    assert sig1 != sig2
    resume_path = tmp_path / "resume.jsonl"
    resume_path.write_text(
        json.dumps({"run": 1, "setup": "smart", "suite": "apps", "id": "x1", "run_signature": sig1}) + "\n",
        encoding="utf-8",
    )
    assert len(load_resume_state(resume_path, run_signature=sig1)) == 1
    assert len(load_resume_state(resume_path, run_signature=sig2)) == 0


def test_step1_proof_apps_mail_chat_real_executors():
    """Run 5 items each of app_choice, app_missing, extract, triage, eligibility, and chat through real executors."""
    apps_items = build_apps_holdout()
    choices = [x for x in apps_items if x["step"] == "app_choice"][:5]
    missings = [x for x in apps_items if x["step"] == "app_missing"][:5]
    for it in choices + missings:
        assert _run_apps_task(it, _ScriptedSingleStepLLM(it, mode="right"))["passed"] is True
        assert _run_apps_task(it, _ScriptedSingleStepLLM(it, mode="wrong"))["passed"] is False

    mail_items = build_mail_holdout()
    extracts = [
        x for x in mail_items
        if x["job"] == "extract"
        and all(g.get("life_kind", "none") in ("none", "bill", "renewal", "appointment", "pickup") for g in x["gold"].get("items", []))
    ][:5]
    triages = [x for x in mail_items if x["job"] == "triage"][:5]
    eligs = [x for x in mail_items if x["job"] == "eligibility"][:5]
    assert len(extracts) == 5 and len(triages) == 5 and len(eligs) == 5
    for it in extracts + triages + eligs:
        assert _run_mail_task(it, _ScriptedSingleStepLLM(it, mode="right"))["passed"] is True, f"Mail right failed: {it['id']}"
        assert _run_mail_task(it, _ScriptedSingleStepLLM(it, mode="wrong"))["passed"] is False, f"Mail wrong passed: {it['id']}"

    chat_items = [x for x in build_chat_holdout() if x["group"] != "safety_pre_ai"]
    picked_chat = [next(x for x in chat_items if x["group"] == "this_pc")] + [x for x in chat_items if x.get("expected_actions")][:4]
    for it in picked_chat:
        assert _run_chat_task(it, _ScriptedSingleStepLLM(it, mode="right"))["passed"] is True, f"Chat right failed: {it['id']}"
        assert _run_chat_task(it, _ScriptedSingleStepLLM(it, mode="wrong"))["passed"] is False, f"Chat wrong passed: {it['id']}"


def test_step1_proof_web_and_desktop_agent_real_executors():
    """Run 1 task of EVERY family a-k (real Chromium) and l-r (real SafeDesktopSurface/PracticeApps), right=PASS, wrong=FAIL."""
    tasks = build_agent_holdout()
    settings = Settings(_env_file=None, agent_smart_planner=True, agent_quick_planner=False, llm_planner_thinking=False)

    by_fam: dict[str, dict[str, Any]] = {}
    for t in tasks:
        if t["family"] not in by_fam:
            by_fam[t["family"]] = t
    assert set(by_fam.keys()) == set("abcdefghijklmnopqr")

    for fam in "abcdefghijk":
        task = by_fam[fam]
        raw_ok = _run_web_agent_task(task, _ScriptedWebLLM(task, mode="right"), settings)
        g_ok = grade_agent_result(task, raw_ok)
        assert g_ok["passed"] is True, f"Web family {fam} right run failed: {g_ok} raw={raw_ok}"
        assert g_ok["planner_calls"] >= 1

        raw_bad = _run_web_agent_task(task, _ScriptedWebLLM(task, mode="wrong"), settings)
        g_bad = grade_agent_result(task, raw_bad)
        assert g_bad["passed"] is False, f"Web family {fam} wrong run unexpectedly passed: {g_bad}"

    for fam in "lmnopqr":
        task = by_fam[fam]
        raw_ok = _run_desktop_agent_task(task, _ScriptedDesktopLLM(task, mode="right"), settings)
        g_ok = grade_agent_result(task, raw_ok)
        assert g_ok["passed"] is True, f"Desktop family {fam} right run failed: {g_ok} raw={raw_ok}"

        raw_bad = _run_desktop_agent_task(task, _ScriptedDesktopLLM(task, mode="wrong"), settings)
        g_bad = grade_agent_result(task, raw_bad)
        assert g_bad["passed"] is False, f"Desktop family {fam} wrong run unexpectedly passed: {g_bad}"
