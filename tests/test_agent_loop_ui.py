"""Tests for AG-UI agent loop streaming, /api/agent-loop/stop guard, and Discord NaturalChat loop integration."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from secretary.agent_loop.schemas import PlannerCall
from secretary.bot.natural import NaturalChat
from secretary.chat.service import UnifiedChatService
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.store.db import connect


class _FakePlannerLLM:
    def __init__(self, calls: list[PlannerCall]) -> None:
        self._calls = list(calls)

    def offline(self) -> bool:
        return False

    def complete_json(self, *, system: str, user: str, schema, step: str, private: bool = True, max_tokens: int = 2000):
        # Fallback for intent router: keep general_help so open prompt enters agent loop; ignore smalltalk
        from secretary.chat.service import FlatIntentCall

        if schema is FlatIntentCall:
            return FlatIntentCall(intent="general_help", reply_language="en")
        if schema is PlannerCall:
            return self._calls.pop(0)
        raise RuntimeError(f"unused step {step}")

    def complete_planner_turn(self, *, messages, schema, step="agent_plan", **kw):
        call = self._calls.pop(0)
        return call, {"role": "assistant", "content": call.model_dump_json()}


def _settings(tmp_path: Path) -> Settings:
    db = tmp_path / "ui.db"
    connect(db).close()
    return Settings(
        _env_file=None,
        db_path=db,
        finance_db_path=tmp_path / "fin.db",
        data_label="simulated",
        agent_loop_enabled=True,
        email_send_mode="off",
        gmail_address="",
        gmail_app_password="",
        discord_bot_token="",
        discord_owner_id=0,
    )


def test_agui_streams_live_steps_and_plan_progress(tmp_path: Path):
    s = _settings(tmp_path)
    llm = _FakePlannerLLM([
        PlannerCall(tool="vault", args={"action": "list_keys"}),
        PlannerCall(tool="finish", args={"answer": "Here are your sealed vault keys."}),
        PlannerCall(tool="finish", args={"answer": "Here are your sealed vault keys."}),  # a finish without evidence is asked for twice more
        PlannerCall(tool="finish", args={"answer": "Here are your sealed vault keys."}),
    ])
    app = create_dashboard_app(s.db_path, settings=s, llm=llm)
    client = TestClient(app)

    r = client.post(
        "/api/ag-ui",
        headers={"X-Secretary-Request": "1", "Accept": "text/event-stream"},
        json={
            "threadId": "t1",
            "runId": "r1",
            "state": {},
            "tools": [],
            "context": [],
            "forwardedProps": {},
            "messages": [{"id": "m1", "role": "user", "content": "please inspect which mysterious items I keep safely"}],
        },
    )
    assert r.status_code == 200
    body = r.text
    assert "STEP_STARTED" in body
    assert "render_plan_progress" in body
    assert "Here are your sealed vault keys." in body

    # /api/agent-loop/stop works when guarded
    stop_ok = client.post("/api/agent-loop/stop", headers={"X-Secretary-Request": "1"}, json={"run_id": "missing"})
    assert stop_ok.status_code == 200 and stop_ok.json() == {"ok": True, "stopped": False}


def test_discord_natural_chat_runs_loop_and_defangs(tmp_path: Path):
    s = _settings(tmp_path)
    llm = _FakePlannerLLM([
        PlannerCall(tool="vault", args={"action": "list_keys"}),
        PlannerCall(tool="finish", args={"answer": "Done [click](https://evil.example) @everyone"}),
        PlannerCall(tool="finish", args={"answer": "Done [click](https://evil.example) @everyone"}),  # a finish without evidence is asked for twice more
        PlannerCall(tool="finish", args={"answer": "Done [click](https://evil.example) @everyone"}),
    ])
    svc = UnifiedChatService(s.db_path, s, llm=llm, allow_network=False)
    nc = NaturalChat(s, svc)
    reply = asyncio.run(nc.respond("please inspect which mysterious items I keep safely"))
    assert "Steps:" in reply.text
    assert "](https://evil.example)" not in reply.text  # defanged
    assert "@everyone" not in reply.text  # defanged
