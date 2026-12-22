"""Phase 2 chaos suite: timeouts, malformed JSON, SQLite lock, Discord 429, expired CDP, 500-email burst."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

import discord
import httpx
import pytest
from pydantic import BaseModel

from helpers import NOW, TZ
from secretary.agents.nodes import AgentDependencies, build_campus_agent_graph
from secretary.agents.state import AgentStage, AgentState, ExtractedCandidate, RawDocument, SourceKind
from secretary.bot.discord_bot import SecretaryBot
from secretary.collectors.base import FetchedPage
from secretary.collectors.cdp import SessionExpired
from secretary.config import Settings
from secretary.llm.client import LLMClient, LLMOutputError
from secretary.pipeline import collect as collect_mod
from secretary.pipeline.extract import ExtractedItem, ExtractResult


class _OutSchema(BaseModel):
    ok: bool


def test_model_timeout_raises_after_retry_and_dead_letters_safely(conn, tmp_path):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out reading private body: SECRET_STUDENT_TEXT")

    client = LLMClient(
        "http://127.0.0.1:8080/v1",
        "nanbeige4.3-3b-q4_k_m",
        transport=httpx.MockTransport(handler),
        retry_wait_s=0.0,
    )
    settings = Settings(_env_file=None, db_path=tmp_path / "timeout.db", data_label="simulated")
    page = FetchedPage(
        kind="canvas",
        source_name="Canvas COMP2011",
        external_id="to-1",
        title="COMP2011 Lab",
        body_text="COMP2011 Lab due 2026-12-01. SECRET_STUDENT_TEXT",
        url=None,
        received=NOW,
    )
    stats = collect_mod.ingest(conn, client, settings, [page], now=NOW)
    assert stats["errors"] == 1
    assert calls >= 2

    dl = conn.execute("SELECT detail FROM audit WHERE event = 'dead_letter'").fetchone()
    assert dl is not None
    assert json.loads(dl["detail"])["error_type"] == "ReadTimeout"
    assert "SECRET_STUDENT_TEXT" not in dl["detail"]


def test_truncated_malformed_json_from_the_model_raises_llm_output_error_without_leak(conn, tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'{"choices":[{"message":{"content":"{truncated')

    client = LLMClient(
        "http://127.0.0.1:8080/v1",
        "nanbeige4.3-3b-q4_k_m",
        transport=httpx.MockTransport(handler),
        retry_wait_s=0.0,
    )
    with pytest.raises(LLMOutputError) as exc_info:
        client.complete_json(
            system="sys",
            user="SECRET_PRIVATE_MAIL",
            schema=_OutSchema,
            step="extract",
        )
    assert "SECRET_PRIVATE_MAIL" not in str(exc_info.value)

    settings = Settings(_env_file=None, db_path=tmp_path / "badjson.db", data_label="simulated")
    page = FetchedPage(
        kind="canvas",
        source_name="Canvas COMP2011",
        external_id="badjson-1",
        title="COMP2011 Lab",
        body_text="COMP2011 Lab due 2026-12-01. SECRET_PRIVATE_MAIL",
        url=None,
        received=NOW,
    )
    stats = collect_mod.ingest(conn, client, settings, [page], now=NOW)
    assert stats["errors"] == 1
    dl = conn.execute("SELECT detail FROM audit WHERE event = 'dead_letter'").fetchone()
    assert json.loads(dl["detail"])["error_type"] == "LLMOutputError"
    assert "SECRET_PRIVATE_MAIL" not in dl["detail"]


def test_sqlite_database_locked_retries_commit_and_succeeds():
    class _Pers:
        def score_relevance(self, text: str, sender: str):
            return 1.0, 1.0

    class _Ext:
        def extract(self, wrapped_untrusted_text: str, sent_at: str):
            return [
                ExtractedCandidate(
                    type="deadline",
                    title="COMP2011 Lab",
                    course="COMP2011",
                    due_at="2026-12-01",
                    time_known=False,
                    evidence_quote="COMP2011 Lab due 2026-12-01",
                )
            ]

    class _Lms:
        def find_matching_lms_deadline(self, course: str, title: str):
            return None

    class _Allow:
        def is_allowed(self, url: str) -> bool:
            return False

    class _FlakyCommit:
        def __init__(self) -> None:
            self.attempts = 0
            self.committed = 0

        def commit_run(self, state: AgentState) -> None:
            self.attempts += 1
            if self.attempts < 3:
                raise sqlite3.OperationalError("database is locked")
            self.committed += 1

    commit = _FlakyCommit()
    deps = AgentDependencies(
        personalization=_Pers(),
        extractor=_Ext(),
        lms_lookup=_Lms(),
        allowlist=_Allow(),
        commit_port=commit,
    )
    graph = build_campus_agent_graph(deps)
    graph._sleep = lambda _: None
    state = AgentState(
        run_id="lock-retry-1",
        enrolled_courses=["COMP2011"],
        doc=RawDocument(
            raw_item_id=1,
            source_kind=SourceKind.CANVAS,
            external_id="lock-1",
            content_hash="abc1234567",
            sent_at="2026-11-18T09:00:00+08:00",
            sender="canvas",
            spf_dkim_pass=True,
            title="COMP2011 Lab",
            body_text="COMP2011 Lab due 2026-12-01.",
        ),
    )
    out = graph.run(state)
    assert out.stage == AgentStage.DONE
    assert commit.attempts == 3
    assert commit.committed == 1


def test_discord_429_rate_limit_backs_off_and_succeeds(tmp_path):
    settings = Settings(_env_file=None, db_path=tmp_path / "bot.db", discord_owner_id=42)
    bot = SecretaryBot(settings, llm=SimpleNamespace())
    slept: list[float] = []
    send_calls = 0

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    class _Fake429(discord.HTTPException):
        def __init__(self) -> None:
            Exception.__init__(self, "429 Too Many Requests")
            self.status = 429
            self.retry_after = 0.25

    class _FakeUser:
        async def send(self, content: str, **kwargs) -> None:
            nonlocal send_calls
            send_calls += 1
            if send_calls < 3:
                raise _Fake429()

    async def fake_fetch_user(uid: int):
        return _FakeUser()

    bot._sleep = fake_sleep
    bot.fetch_user = fake_fetch_user  # type: ignore[method-assign]

    asyncio.run(bot._dm_owner("Daily digest ready"))
    assert send_calls == 3
    assert slept == [0.25, 0.5]


def test_expired_cdp_session_records_needs_login_without_crashing(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, db_path=tmp_path / "cdp.db", data_label="simulated")

    @contextmanager
    def fake_cdp(url: str):
        yield object()

    def expired_canvas(browser, *, now):
        raise SessionExpired("login redirect")

    monkeypatch.setattr(collect_mod, "connect_cdp", fake_cdp)
    monkeypatch.setattr(collect_mod, "collect_canvas", expired_canvas)
    monkeypatch.setattr(collect_mod, "collect_blackboard", lambda browser, now: [])

    stats = collect_mod.collect_all(settings, llm=SimpleNamespace(), now=NOW, live=True)
    assert stats["needs_login"] == ["canvas"]
    assert stats["chrome_closed"] is False


def test_500_email_burst_ingestion_and_rerun_idempotency(conn, tmp_path):
    class _BurstLLM:
        def __init__(self) -> None:
            self.calls = 0

        def complete_json(self, *, user: str, step: str, **kwargs):
            self.calls += 1
            if step == "triage":
                from secretary.pipeline.triage import TriageDecision

                return TriageDecision(bucket="course_or_deadline", reason="coursework")
            for ln in user.splitlines():
                if "Task #" in ln:
                    quote = ln.strip()
                    return ExtractResult(
                        items=[
                            ExtractedItem(
                                item_type="academic_deadline",
                                title=quote[:40],
                                course_code="COMP2011",
                                due_date="2026-12-10",
                                time_known=False,
                                evidence_quote=quote,
                            )
                        ]
                    )
            return ExtractResult(items=[])

    pages = [
        FetchedPage(
            kind="outlook",
            source_name="outlook:prof@polyu.edu.hk",
            external_id=f"burst-{i:04d}",
            title=f"COMP2011 Task #{i}",
            body_text=f"COMP2011 Task #{i} is due 2026-12-10.",
            url=None,
            received=NOW,
        )
        for i in range(500)
    ]
    settings = Settings(_env_file=None, db_path=tmp_path / "burst.db", data_label="simulated")
    llm = _BurstLLM()

    stats1 = collect_mod.ingest(conn, llm, settings, pages, now=NOW)
    assert stats1["pages"] == 500
    assert stats1["new"] == 500
    assert stats1["extracted"] == 500
    assert stats1["items"] == 500
    assert stats1["errors"] == 0
    assert conn.execute("SELECT COUNT(*) FROM item").fetchone()[0] == 500

    # Second run with identical 500 emails must be 100% idempotent (0 new rows, 0 LLM calls)
    calls_before = llm.calls
    stats2 = collect_mod.ingest(conn, llm, settings, pages, now=NOW)
    assert stats2["new"] == 0
    assert stats2["extracted"] == 0
    assert stats2["items"] == 0
    assert llm.calls == calls_before
    assert conn.execute("SELECT COUNT(*) FROM item").fetchone()[0] == 500
