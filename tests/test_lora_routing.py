"""Offline tests for LoRA step routing, prefix matching, and thinking-turn isolation."""
from __future__ import annotations

import json
from typing import Any

import httpx
from pydantic import BaseModel

from secretary.agent_loop.runner import _default_planner
from secretary.agent_loop.schemas import PlannerCall
from secretary.config import Settings
from secretary.llm.client import LLMClient
from secretary.llm.factory import parse_lora_by_step


class _TinySchema(BaseModel):
    ok: bool


def _mock_transport(captured: list[dict[str, Any]], *, discovered: list[dict[str, Any]] | None = None,
                    reply_content: str = '{"ok": true}') -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/lora-adapters"):
            return httpx.Response(200, json=discovered or [])
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [{
                    "message": {"role": "assistant", "content": reply_content},
                    "finish_reason": "stop",
                    "logprobs": {"content": [{"token": "ok", "logprob": -0.05}]},
                }],
                "usage": {"prompt_tokens": 12, "completion_tokens": 4},
            },
        )
    return httpx.MockTransport(handler)


def _client_with_mock(lora_by_step: dict[str, int] | None, captured: list[dict[str, Any]],
                      *, discovered: list[dict[str, Any]] | None = None,
                      reply_content: str = '{"ok": true}') -> LLMClient:
    client = LLMClient(
        base_url=Settings().llm_base_url,
        model="nanbeige4.3-3b-q4_k_m",
        lora_by_step=lora_by_step,
        probe_lora_adapters=discovered is not None,
    )
    client._http = httpx.Client(transport=_mock_transport(captured, discovered=discovered, reply_content=reply_content))
    return client


def test_parse_full_four_expert_spec() -> None:
    spec = (
        "agent_plan_*:0,app_choice:1,app_missing:1,"
        "extract:2,triage:2,eligibility:2,chat_group:3,chat_action:3"
    )
    parsed = parse_lora_by_step(spec)
    assert parsed == {
        "agent_plan_*": 0,
        "app_choice": 1,
        "app_missing": 1,
        "extract": 2,
        "triage": 2,
        "eligibility": 2,
        "chat_group": 3,
        "chat_action": 3,
    }


def test_prefix_matching_precedence_and_exact_agent_plan_isolation() -> None:
    mapping = {
        "agent_*": 3,
        "agent_plan_*": 0,
        "agent_plan_1": 2,
        "app_choice": 1,
    }
    captured: list[dict[str, Any]] = []
    client = _client_with_mock(mapping, captured)

    # Exact match beats prefix
    assert client.lora_for_step("agent_plan_1") == [
        {"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.0}, {"id": 2, "scale": 1.0}, {"id": 3, "scale": 0.0},
    ]
    # Longest prefix beats shorter prefix
    assert client.lora_for_step("agent_plan_2") == [
        {"id": 0, "scale": 1.0}, {"id": 1, "scale": 0.0}, {"id": 2, "scale": 0.0}, {"id": 3, "scale": 0.0},
    ]
    # Shorter prefix still matches non-plan agent steps
    assert client.lora_for_step("agent_other") == [
        {"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.0}, {"id": 2, "scale": 0.0}, {"id": 3, "scale": 1.0},
    ]

    # Exact "agent_plan" (used by tools.py) MUST NOT match "agent_plan_*"
    client_only_plan = _client_with_mock({"agent_plan_*": 0, "app_choice": 1}, captured)
    assert client_only_plan.lora_for_step("agent_plan") == [
        {"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.0},
    ]
    assert client_only_plan.lora_for_step("agent_plan_1") == [
        {"id": 0, "scale": 1.0}, {"id": 1, "scale": 0.0},
    ]


def test_plain_steps_always_zeroed_across_all_client_methods() -> None:
    mapping = parse_lora_by_step(
        "agent_plan_*:0,app_choice:1,app_missing:1,"
        "extract:2,triage:2,eligibility:2,chat_group:3,chat_action:3"
    )
    plain_steps = [
        "agent_plan",
        "agent_assess",
        "agent_lead",
        "app_send",
        "app_first",
        "app_door",
        "app_about",
        "app_writes",
        "app_or_self",
        "agent_pick_1",
        "agent_filter_1",
        "pc_command",
        "finance_extract",
        "lecture_tips",
        "form_field_map",
        "portal_links",
    ]
    all_zero = [{"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.0}, {"id": 2, "scale": 0.0}, {"id": 3, "scale": 0.0}]
    captured: list[dict[str, Any]] = []
    client = _client_with_mock(mapping, captured)
    for step in plain_steps:
        assert client.lora_for_step(step) == all_zero, f"{step} must stay plain"

    # complete_json sends all-zero lora for plain step and scale 1.0 for mail step
    client.complete_json(system="s", user="u", schema=_TinySchema, step="agent_assess")
    assert captured[-1]["lora"] == all_zero

    client.complete_json(system="s", user="u", schema=_TinySchema, step="extract")
    assert captured[-1]["lora"] == [
        {"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.0}, {"id": 2, "scale": 1.0}, {"id": 3, "scale": 0.0},
    ]

    # short_reply sends adapter 1 for app_choice and all-zero for app_send
    client.short_reply(messages=[{"role": "user", "content": "hi"}], step="app_choice", begin="Apps: **")
    assert captured[-1]["lora"] == [
        {"id": 0, "scale": 0.0}, {"id": 1, "scale": 1.0}, {"id": 2, "scale": 0.0}, {"id": 3, "scale": 0.0},
    ]
    client.short_reply(messages=[{"role": "user", "content": "hi"}], step="app_send", begin="Send: **")
    assert captured[-1]["lora"] == all_zero


def test_no_lora_configured_or_discovered_omits_lora_key() -> None:
    captured: list[dict[str, Any]] = []
    client = _client_with_mock({}, captured, discovered=[])
    client.complete_json(system="s", user="u", schema=_TinySchema, step="extract")
    assert "lora" not in captured[-1]
    client.short_reply(messages=[{"role": "user", "content": "hi"}], step="app_choice")
    assert "lora" not in captured[-1]


def test_discovered_adapters_zeroed_even_when_unconfigured() -> None:
    captured: list[dict[str, Any]] = []
    client = _client_with_mock({}, captured, discovered=[{"id": 0}, {"id": 1}])
    client.complete_json(system="s", user="u", schema=_TinySchema, step="extract")
    assert captured[-1]["lora"] == [{"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.0}]


def test_complete_planner_turn_use_expert_flag() -> None:
    mapping = {"agent_plan_*": 0, "app_choice": 1}
    captured: list[dict[str, Any]] = []
    reply = json.dumps({"tool": "finish", "args": {"answer": "Done."}, "reason": "Done"})
    client = _client_with_mock(mapping, captured, reply_content=reply)

    # Non-thinking with use_expert=True -> adapter 0 active
    client.complete_planner_turn(
        messages=[{"role": "user", "content": "hi"}],
        schema=PlannerCall,
        step="agent_plan_3",
        thinking=False,
        use_expert=True,
    )
    assert captured[-1]["lora"] == [{"id": 0, "scale": 1.0}, {"id": 1, "scale": 0.0}]

    # Thinking with use_expert=False -> all adapters 0.0 (plain base model)
    client.complete_planner_turn(
        messages=[{"role": "user", "content": "hi"}],
        schema=PlannerCall,
        step="agent_plan_3",
        thinking=True,
        use_expert=False,
    )
    assert captured[-1]["lora"] == [{"id": 0, "scale": 0.0}, {"id": 1, "scale": 0.0}]


def test_runner_default_planner_uses_expert_on_non_thinking_and_plain_on_thinking() -> None:
    calls: list[dict[str, Any]] = []

    class _FakeLLM:
        def complete_planner_turn(self, *, messages, schema, step="agent_plan", thinking=True,
                                  use_expert=True, **kwargs):
            calls.append({"step": step, "thinking": thinking, "use_expert": use_expert})
            call = PlannerCall(tool="finish", args={"answer": "Found it."}, reason="Done")
            return call, {"role": "assistant", "content": call.model_dump_json()}

    class _FakeCtx:
        def __init__(self, settings: Settings, llm: Any) -> None:
            self.settings = settings
            self.llm = llm
            self.owner_request = "Find the exam room"
            self.session = None

    # Default setting: llm_planner_thinking_expert is False
    s_default = Settings(agent_smart_planner=False, llm_planner_thinking=True, agent_fast_pick=False)
    assert s_default.llm_planner_thinking_expert is False

    # Thinking turn -> use_expert=False
    planner = _default_planner(_FakeCtx(s_default, _FakeLLM()))
    planner([{"role": "user", "content": "x"}], 1)
    assert calls[-1] == {"step": "agent_plan_1", "thinking": True, "use_expert": False}

    # Non-thinking turn -> use_expert=True
    s_no_think = Settings(agent_smart_planner=False, llm_planner_thinking=False, agent_fast_pick=False)
    planner_no_think = _default_planner(_FakeCtx(s_no_think, _FakeLLM()))
    planner_no_think([{"role": "user", "content": "x"}], 2)
    assert calls[-1] == {"step": "agent_plan_2", "thinking": False, "use_expert": True}

    # Explicit opt-in: llm_planner_thinking_expert=True -> thinking turn uses expert
    s_opt_in = Settings(
        agent_smart_planner=False, llm_planner_thinking=True,
        llm_planner_thinking_expert=True, agent_fast_pick=False,
    )
    planner_opt_in = _default_planner(_FakeCtx(s_opt_in, _FakeLLM()))
    planner_opt_in([{"role": "user", "content": "x"}], 3)
    assert calls[-1] == {"step": "agent_plan_3", "thinking": True, "use_expert": True}
