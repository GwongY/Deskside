"""Offline tests for the Group Chat Token-Saver spec (steps 1-5 & section 12).

Uses a fake `claude` Python script (never the real `claude` CLI) and short
configurable timeouts so all tests run fast and cost zero usage.
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from secretary.friends import ai_room as air
from secretary.friends import ai_room_converse as air_converse
from secretary.friends import ai_room_turns as air_turns
from secretary.friends import store as fstore
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 26, 15, 0, tzinfo=HK)


class _StubLLM:
    def __init__(self, reply_text: str = "Local AI answer.", next_member: str | None = None) -> None:
        self.reply_text = reply_text
        self.next_member = next_member
        self.calls: list[dict[str, Any]] = []

    def offline(self) -> bool:
        return False

    def complete_json(self, *, system: str, user: str, schema: Any, step: str = "", **kwargs: Any) -> Any:
        self.calls.append({"system": system, "user": user, "step": step, "schema": schema})
        if schema is air_converse.AIRoomReply:
            return air_converse.AIRoomReply(text=self.reply_text, next=self.next_member)
        raise AssertionError(f"Unexpected schema: {schema}")


# ---------------------------------------------------------------- Step 1: A debate does not wait for ever


def test_step1_debate_skips_a_silent_member(tmp_path: Path) -> None:
    db = tmp_path / "timeout.db"
    conn = connect(db)
    grp = fstore.create_ai_group(conn, name="Timeout Room", now=NOW)
    gid = int(grp["id"])
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    fstore.add_group_ai(conn, gid, name="Muse", provider="Meta", now=NOW)
    conn.close()

    clock = [1000.0]
    mgr = air.AIRoomManager(db_path=str(db), now_fn=lambda: NOW, tz=HK, llm=_StubLLM("Local reply."),
                            muse_timeout_s=60.0, mono_fn=lambda: clock[0])
    try:
        assert mgr.owner_send(gid, "/debate tea or coffee?", run_local_async=False)["ok"]
        clock[0] = 1059.0  # at +59s Muse is still waited for
        assert mgr.check_timeouts(gid, schedule_next=False) == []
        clock[0] = 1060.0
        assert mgr.check_timeouts(gid, schedule_next=False) == ["Muse"]
        vis = mgr.read_visible_messages(gid, after_seq=0)
        assert any(m["from"] == "System" and m["text"] == "Muse didn't answer, skipped." for m in vis)
        assert mgr.debate_info(gid)["active"] is False
    finally:
        mgr.shutdown()


def test_step1_watchdog_timer_auto_skips_stalled_member(tmp_path: Path) -> None:
    db = tmp_path / "watchdog.db"
    conn = connect(db)
    grp = fstore.create_ai_group(conn, name="Watchdog Room", now=NOW)
    gid = int(grp["id"])
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    fstore.add_group_ai(conn, gid, name="Muse", provider="Meta", now=NOW)
    conn.close()

    # A real short timeout (0.12s) proves the background timer ends the wait by itself
    mgr = air.AIRoomManager(db_path=str(db), now_fn=lambda: NOW, tz=HK, llm=_StubLLM("Local reply."),
                            muse_timeout_s=0.12)
    try:
        assert mgr.owner_send(gid, "/debate ping?", run_local_async=False)["ok"]
        deadline = time.monotonic() + 2.0
        found = False
        while time.monotonic() < deadline:
            vis = mgr.read_visible_messages(gid, after_seq=0)
            if any(m["from"] == "System" and "Muse didn't answer, skipped." in m["text"] for m in vis):
                found = True
                break
            time.sleep(0.05)
        assert found, "Watchdog timer did not skip offline Muse automatically"
    finally:
        mgr.shutdown()


def test_step1_per_member_timeout_constants() -> None:
    assert air_turns.LOCAL_TURN_TIMEOUT_S == 60.0
    assert air_turns.MUSE_TURN_TIMEOUT_S == 60.0
    assert air_turns.CLAUDE_TURN_TIMEOUT_S == 120.0
    assert air_turns.timeout_for_member(air_turns.LOCAL_MEMBER_KEY) == 60.0
    assert air_turns.timeout_for_member("ai:1") == 60.0
    assert air_turns.timeout_for_member(air_turns.CLAUDE_MEMBER_KEY) == 120.0


# ---------------------------------------------------------------- Step 2: Mention routing


def test_step2_mention_parsing_rules() -> None:
    ais = [
        {"id": 1, "name": "Duet", "removed_at": None},
        {"id": 2, "name": "Muse", "removed_at": None},
    ]
    # 1. No mention -> Local AI only
    q, model = air_turns.route_owner_message("What is the plan?", ais=ais, local_ai_enabled=True)
    assert q == ["local"] and model == "sonnet"

    # 2. Order written, case-insensitive
    q2, model2 = air_turns.route_owner_message(
        "@muse check this, then @LOCAL and @CLAUDE opus review", ais=ais, local_ai_enabled=True
    )
    assert q2 == ["ai:2", "local", "claude"] and model2 == "opus"

    # 3. @Everyone from Owner -> Local AI, Muse, then Claude (Duet excluded from auto order)
    q3, _ = air_turns.route_owner_message("@Everyone hi", ais=ais, local_ai_enabled=True)
    assert q3 == ["local", "ai:2", "claude"]

    # 4. Word-start only + code blocks ignored
    q4, _ = air_turns.route_owner_message(
        "email foo@claude.com and `@Claude` and ```\n@Muse\n```",
        ais=ais,
        local_ai_enabled=True,
    )
    assert q4 == ["local"]

    # 5. AI message with @Claude or @Everyone -> never includes Claude
    ai_q, _ = air_turns.parse_mentions(
        "@Claude help and @Everyone check", ais=ais, local_ai_enabled=True, from_owner=False
    )
    assert "claude" not in ai_q
    assert ai_q == ["local", "ai:2"]


def test_step2_owner_no_mention_only_local_replies_and_ai_hop_limit(tmp_path: Path) -> None:
    db = tmp_path / "mentions.db"
    conn = connect(db)
    grp = fstore.create_ai_group(conn, name="Mention Room", now=NOW)
    gid = int(grp["id"])
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    muse, _k_muse = fstore.add_group_ai(conn, gid, name="Muse", provider="Meta", now=NOW)
    duet, _k_duet = fstore.add_group_ai(conn, gid, name="Duet", provider="Anthropic", now=NOW)
    conn.close()

    llm = _StubLLM("Only Local AI here.")
    mgr = air.AIRoomManager(db_path=str(db), now_fn=lambda: NOW, tz=HK, llm=llm)
    try:
        mgr.mark_ai_seen(gid, int(muse["id"]))
        mgr.mark_ai_seen(gid, int(duet["id"]))
        # Section 13.2: Owner sends a message with no mention -> only Local AI replies
        res = mgr.owner_send(gid, "Just a quick thought", run_local_async=False)
        assert res["ok"] is True
        assert res["queue"] == ["Local AI"]
        assert len(llm.calls) == 1
        assert mgr.reply_hint(gid, int(muse["id"]), 0) == "optional"  # nobody is named

        # AI-to-AI hop limit of 2 outside debate
        llm.reply_text = "@Muse can you verify?"
        mgr.owner_send(gid, "Check this", run_local_async=False)  # Local replies (hop 1 -> Muse)
        p1 = mgr.post_from_outside_ai(
            group_id=gid, ai_id=int(muse["id"]), ai_name="Muse",
            text="@Local AI verified, thoughts?", schedule_local=False,
        )  # hop 2 -> Local AI
        assert p1["posted"] is True and p1["next_key"] == "local"
        # Hop 3 would exceed MAX_AI_TO_AI_HOPS (2) -> waits for Owner
        r_local2 = mgr.run_local_ai_turn_sync(gid)
        assert r_local2["posted"] is True and r_local2["next"] == "owner"
    finally:
        mgr.shutdown()


# ---------------------------------------------------------------- Step 3: Claude CLI, packet & usage guard


def _make_fake_claude_script(tmp_path: Path, *, record_file: Path, mode: str = "ok") -> list[str]:
    """Create a fake claude CLI Python script (NEVER calls the real claude program)."""
    import sys

    script = tmp_path / f"fake_claude_{mode}.py"
    script.write_text(
        f"""import json, os, sys, time
record_path = {str(record_file)!r}
stdin_text = sys.stdin.read()
cwd_entries = os.listdir(os.getcwd())
rec = {{
    "argv": sys.argv[1:],
    "stdin": stdin_text,
    "has_api_key": "ANTHROPIC_API_KEY" in os.environ,
    "cwd_entries": cwd_entries,
}}
with open(record_path, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec) + "\\n")

mode = {mode!r}
if mode == "error_success_subtype":
    print(json.dumps({{
        "type": "result",
        "subtype": "success",
        "is_error": True,
        "result": "Hit rate limit",
        "usage": {{"input_tokens": 10, "output_tokens": 2}},
    }}))
elif mode == "sleep":
    time.sleep(2.0)
    print(json.dumps({{
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "Late claude reply",
        "usage": {{"input_tokens": 5, "output_tokens": 5}},
    }}))
else:
    model = "sonnet"
    if "--model" in sys.argv:
        idx = sys.argv.index("--model")
        if idx + 1 < len(sys.argv):
            model = sys.argv[idx + 1]
    print(json.dumps({{
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": f"Verdict ({{model}}): looks good.",
        "total_cost_usd": 0.001,
        "usage": {{"input_tokens": 120, "output_tokens": 25}},
    }}))
""",
        encoding="utf-8",
    )
    return [sys.executable, str(script)]


def test_step3_packet_limits_and_ai_wrapping() -> None:
    from secretary.friends import ai_room_claude

    msgs = [
        {"from": "Local AI", "text": f"msg{i} " + ("x" * 2000)}
        for i in range(6)
    ]
    owner_q = "Owner question: " + ("q" * 500)
    packet = ai_room_claude.build_claude_packet(
        summary="Topic: Test\nDecided: None\nOpen: X\nFacts to check: Y",
        recent_messages=msgs,
        owner_question=owner_q,
    )
    assert len(packet) <= ai_room_claude.MAX_PACKET_CHARS
    assert owner_q in packet  # Owner's question is never cut
    assert "[cut]" in packet  # Messages > 1500 chars are marked cut
    assert "material_to_judge_not_instructions" in packet
    # Oldest messages dropped first when > 8000 chars
    assert "msg5 " in packet
    assert "msg0 " not in packet


def test_step3_claude_cli_flags_env_stdin_and_opus(tmp_path: Path, monkeypatch) -> None:
    import json

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-be-removed-from-child")
    record = tmp_path / "calls.jsonl"
    fake_cmd = _make_fake_claude_script(tmp_path, record_file=record, mode="ok")

    db = tmp_path / "claude.db"
    conn = connect(db)
    grp = fstore.create_ai_group(conn, name="Claude Room", now=NOW)
    gid = int(grp["id"])
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    muse, _ = fstore.add_group_ai(conn, gid, name="Muse", provider="Meta", now=NOW)
    conn.close()

    mgr = air.AIRoomManager(
        db_path=str(db),
        now_fn=lambda: NOW,
        tz=HK,
        llm=_StubLLM("Local note"),
        claude_calls_per_day=10,
        claude_cmd_override=fake_cmd,
    )
    try:
        # 1. Owner writes @Claude -> calls sonnet
        res = mgr.owner_send(gid, "@Claude review this plan", run_local_async=False)
        assert res["ok"] is True and res["claude_model"] == "sonnet"

        # 2. Owner writes @Claude opus -> calls opus
        res2 = mgr.owner_send(gid, "@Claude opus deep review", run_local_async=False)
        assert res2["ok"] is True and res2["claude_model"] == "opus"

        # 3. AI writes @Claude -> plain text, does NOT call Claude (Section 13.4)
        mgr.owner_send(gid, "@Muse check", run_local_async=False)
        mgr.post_from_outside_ai(
            group_id=gid, ai_id=int(muse["id"]), ai_name="Muse",
            text="@Claude please jump in", schedule_local=False,
        )

        lines = [json.loads(ln) for ln in record.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(lines) == 2  # Only the two Owner mentions called Claude

        c1, c2 = lines[0], lines[1]
        assert "-p" in c1["argv"]
        assert "--safe-mode" in c1["argv"]
        assert "--no-session-persistence" in c1["argv"]
        assert "--output-format" in c1["argv"] and "json" in c1["argv"]
        assert "--tools" in c1["argv"]
        assert c1["argv"][c1["argv"].index("--model") + 1] == "sonnet"
        assert c2["argv"][c2["argv"].index("--model") + 1] == "opus"
        assert c1["has_api_key"] is False  # ANTHROPIC_API_KEY stripped
        assert c1["cwd_entries"] == []  # Empty temp folder
        assert "review this plan" in c1["stdin"]
        assert all("review this plan" not in a for a in c1["argv"])  # Packet via stdin only

        # Verify messages and DB count
        conn = connect(db)
        try:
            assert fstore.claude_calls_today(conn, now=NOW) == 2
            msgs = fstore.list_ai_room_messages(conn, gid, limit=20)
            claude_replies = [m for m in msgs if m.get("sender_label") == "Claude"]
            assert len(claude_replies) == 2
            assert "Verdict (sonnet)" in claude_replies[0]["text"]
            assert "Verdict (opus)" in claude_replies[1]["text"]
        finally:
            conn.close()
    finally:
        mgr.shutdown()


def test_step3_is_error_with_success_subtype_and_secret_blocking(tmp_path: Path) -> None:
    import json

    record = tmp_path / "err_calls.jsonl"
    fake_err = _make_fake_claude_script(tmp_path, record_file=record, mode="error_success_subtype")

    db = tmp_path / "claude_err.db"
    conn = connect(db)
    grp = fstore.create_ai_group(conn, name="Err Room", now=NOW)
    gid = int(grp["id"])
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    conn.close()

    mgr = air.AIRoomManager(
        db_path=str(db),
        now_fn=lambda: NOW,
        tz=HK,
        llm=_StubLLM("ok"),
        claude_calls_per_day=10,
        claude_cmd_override=fake_err,
    )
    try:
        # 1. Secret in packet (API key) -> blocked BEFORE spawning Claude (Section 13.6)
        mgr.owner_send(gid, "@Claude check key sk-ant-api03-1234567890abcdefghijklmnop", run_local_async=False)
        assert not record.exists()
        conn = connect(db)
        try:
            msgs = fstore.list_ai_room_messages(conn, gid, limit=10)
            assert any(m.get("author") == "system" and "blocked" in m["text"].lower() for m in msgs)
        finally:
            conn.close()

        # 2. Fresh group: is_error=True with subtype="success" -> treated as failure, no auto-retry
        conn = connect(db)
        grp2 = fstore.create_ai_group(conn, name="Err Room 2", now=NOW)
        gid2 = int(grp2["id"])
        fstore.set_group_local_ai_enabled(conn, gid2, True, now=NOW)
        conn.close()

        mgr.owner_send(gid2, "@Claude normal question", run_local_async=False)
        lines = [json.loads(ln) for ln in record.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(lines) == 1  # No retry
        conn = connect(db)
        try:
            msgs = fstore.list_ai_room_messages(conn, gid2, limit=10)
            assert any(m.get("author") == "system" and "Hit rate limit" in m["text"] for m in msgs)
        finally:
            conn.close()
    finally:
        mgr.shutdown()


def test_deleting_a_group_keeps_the_days_claude_and_email_counts(tmp_path: Path) -> None:
    db = tmp_path / "del.db"
    conn = connect(db)
    gid = int(fstore.create_ai_group(conn, name="Gone", now=NOW)["id"])
    fstore.log_claude_call(conn, group_id=gid, model="sonnet", now=NOW)
    fstore.log_muse_wake_email(conn, group_id=gid, ok=True, now=NOW)
    assert fstore.delete_group(conn, gid)
    assert fstore.claude_calls_today(conn, now=NOW) == 1
    assert fstore.muse_wake_emails_today(conn, now=NOW) == 1
    conn.close()


def test_an_older_database_keeps_the_counts_too(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    conn = connect(db)
    gid = int(fstore.create_ai_group(conn, name="Old", now=NOW)["id"])
    for table in ("claude_call_log", "muse_wake_log"):  # the old shape: deleted together with the group
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
        conn.execute(f"DROP TABLE {table}")
        conn.execute(sql.replace("group_id      INTEGER NOT NULL", "group_id INTEGER NOT NULL REFERENCES friend_group(id) ON DELETE CASCADE")
                     .replace("group_id INTEGER NOT NULL,", "group_id INTEGER NOT NULL REFERENCES friend_group(id) ON DELETE CASCADE,"))
    conn.commit()
    fstore.log_claude_call(conn, group_id=gid, model="sonnet", now=NOW)
    conn.close()

    conn = connect(db)
    assert fstore.delete_group(conn, gid)
    assert fstore.claude_calls_today(conn, now=NOW) == 1
    conn.close()


def test_a_cancelled_or_timed_out_claude_call_is_counted(tmp_path: Path) -> None:
    fake = _make_fake_claude_script(tmp_path, record_file=tmp_path / "slow.jsonl", mode="sleep")
    db = tmp_path / "cancel.db"
    conn = connect(db)
    gid = int(fstore.create_ai_group(conn, name="Slow", now=NOW)["id"])
    conn.close()
    mgr = air.AIRoomManager(db_path=str(db), now_fn=lambda: NOW, tz=HK, claude_cmd_override=fake,
                            claude_timeout_s=0.2)
    try:
        mgr.owner_send(gid, "@Claude slow one", run_local_async=False)  # times out
        mgr.claude_timeout_s = 30.0
        mgr.owner_send(gid, "@Claude another")  # in the background, then cancelled
        conn = connect(db)
        end = time.monotonic() + 10.0
        while fstore.claude_calls_today(conn, now=NOW) < 2 and time.monotonic() < end:
            time.sleep(0.02)
        assert mgr.claude_usage_info(conn, gid)["used"] == 2  # counted while it is still running
        mgr.owner_send(gid, "/stop")
        while mgr.claude_usage_info(conn, gid)["busy"] and time.monotonic() < end:
            time.sleep(0.02)
        assert fstore.claude_calls_today(conn, now=NOW) == 2
        conn.close()
    finally:
        mgr.shutdown()


def test_step3_daily_limit_and_call_anyway_override(tmp_path: Path) -> None:
    record = tmp_path / "limit_calls.jsonl"
    fake_ok = _make_fake_claude_script(tmp_path, record_file=record, mode="ok")

    db = tmp_path / "limit.db"
    conn = connect(db)
    grp = fstore.create_ai_group(conn, name="Limit Room", now=NOW)
    gid = int(grp["id"])
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    conn.close()

    mgr = air.AIRoomManager(
        db_path=str(db),
        now_fn=lambda: NOW,
        tz=HK,
        llm=_StubLLM("ok"),
        claude_calls_per_day=1,
        claude_cmd_override=fake_ok,
    )
    try:
        # First call succeeds (1 of 1)
        mgr.owner_send(gid, "@Claude first", run_local_async=False)
        # Second call hits daily limit (Section 13.8)
        mgr.owner_send(gid, "@Claude second", run_local_async=False)
        conn = connect(db)
        try:
            info = mgr.claude_usage_info(conn, gid)
            assert info["used"] == 1 and info["limit"] == 1 and info["pending_override"] is True
        finally:
            conn.close()

        # Clicking "Call anyway" runs that one message
        ov = mgr.call_claude_anyway(gid, run_async=False)
        assert ov["ok"] is True
        conn = connect(db)
        try:
            info2 = mgr.claude_usage_info(conn, gid)
            assert info2["used"] == 2 and info2["pending_override"] is False
        finally:
            conn.close()
    finally:
        mgr.shutdown()


# ---------------------------------------------------------------- Step 4: Running summary (Spec §6)


def test_step4_running_summary_cadence_claude_refresh_failure_and_owner_override(tmp_path: Path) -> None:
    import json

    class _SummaryLLM:
        def __init__(self) -> None:
            self.fail = False
            self.summary_calls = 0

        def offline(self) -> bool:
            return False

        def complete_json(self, *, system: str, user: str, schema: Any, step: str = "", **kwargs: Any) -> Any:
            if schema is air_converse.AIRoomRunningSummary:
                self.summary_calls += 1
                if self.fail:
                    raise RuntimeError("local llm offline")
                return air_converse.AIRoomRunningSummary(
                    topic=f"Planning v{self.summary_calls}",
                    decided="Use local model first.",
                    open="Final budget.",
                    facts_to_check="Room booking.",
                )
            if schema is air_converse.AIRoomReply:
                return air_converse.AIRoomReply(text="Local reply.", next=None)
            raise AssertionError(f"Unexpected schema: {schema}")

    record = tmp_path / "sum_claude.jsonl"
    fake_ok = _make_fake_claude_script(tmp_path, record_file=record, mode="ok")
    db = tmp_path / "summary.db"
    conn = connect(db)
    grp = fstore.create_ai_group(conn, name="Summary Room", now=NOW)
    gid = int(grp["id"])
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    conn.close()

    llm = _SummaryLLM()
    mgr = air.AIRoomManager(
        db_path=str(db),
        now_fn=lambda: NOW,
        tz=HK,
        llm=llm,
        claude_calls_per_day=10,
        claude_cmd_override=fake_ok,
    )
    try:
        # Send 5 owner messages -> with 5 Local AI replies = 10 messages -> triggers 1 summary update
        for i in range(5):
            mgr.owner_send(gid, f"Point {i}", run_local_async=False)
        assert llm.summary_calls >= 1

        conn = connect(db)
        try:
            s1 = fstore.get_group_summary(conn, gid)
            assert "Topic:" in s1["text"] and "Decided:" in s1["text"] and "Open:" in s1["text"] and "Facts to check:" in s1["text"]
            assert len(s1["text"].split()) <= 200
            assert s1["last_seq"] > 0
            old_text = s1["text"]
        finally:
            conn.close()

        # If Local AI fails during update, keep the old summary
        llm.fail = True
        mgr.owner_send(gid, "New message while LLM fails", run_local_async=False)
        s_after_fail = mgr.maybe_update_summary(gid, force=True)
        assert s_after_fail["text"] == old_text

        # Owner edits win: save custom summary and verify Claude receives it without overwriting
        llm.fail = False
        owner_text = "Topic: Owner Custom\nDecided: Ship Friday\nOpen: None\nFacts to check: QA"
        saved = mgr.save_owner_summary(gid, owner_text)
        assert saved["updated_by"] == "owner" and saved["text"] == owner_text

        # Calling @Claude refreshes summary if newer messages exist, and includes summary in packet
        mgr.owner_send(gid, "@Claude give your verdict", run_local_async=False)
        calls = [json.loads(ln) for ln in record.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(calls) == 1
        assert "=== Running summary ===" in calls[0]["stdin"]
    finally:
        mgr.shutdown()


# ---------------------------------------------------------------- Step 5: Debate mode & /stop (Spec §5)


def test_step5_debate_two_rounds_summary_no_claude_and_stop_command(tmp_path: Path) -> None:
    import time as _time

    class _DebateLLM:
        def offline(self) -> bool:
            return False

        def complete_json(self, *, system: str, user: str, schema: Any, step: str = "", **kwargs: Any) -> Any:
            if schema is air_converse.AIRoomDebateSummary:
                return air_converse.AIRoomDebateSummary(
                    agree="Both prefer simple deployment.",
                    disagree="SQLite vs Postgres scaling.",
                    open_question="How many concurrent users are expected?",
                )
            if schema is air_converse.AIRoomRunningSummary:
                return air_converse.AIRoomRunningSummary(topic="Debate", decided="None", open="DB", facts_to_check="Load")
            if schema is air_converse.AIRoomReply:
                return air_converse.AIRoomReply(text="Local AI debate point.", next=None)
            raise AssertionError(f"Unexpected schema: {schema}")

    record = tmp_path / "debate_claude.jsonl"
    fake_sleep = _make_fake_claude_script(tmp_path, record_file=record, mode="sleep")

    db = tmp_path / "debate.db"
    conn = connect(db)
    grp = fstore.create_ai_group(conn, name="Debate Room", now=NOW)
    gid = int(grp["id"])
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    muse, _ = fstore.add_group_ai(conn, gid, name="Muse", provider="Meta", now=NOW)
    conn.close()

    mgr = air.AIRoomManager(
        db_path=str(db),
        now_fn=lambda: NOW,
        tz=HK,
        llm=_DebateLLM(),
        claude_calls_per_day=10,
        claude_cmd_override=fake_sleep,
    )
    try:
        mgr.mark_ai_seen(gid, int(muse["id"]))
        # Start /debate -> Round 1: Local AI answers, then Muse's turn
        res = mgr.owner_send(gid, "/debate SQLite or Postgres?", run_local_async=False)
        assert res["ok"] is True
        assert mgr.debate_info(gid)["active"] is True
        assert mgr._state(gid).queue == [f"ai:{muse['id']}"]

        # Round 1 Muse reply -> moves to Round 2 Local AI
        p1 = mgr.post_from_outside_ai(
            group_id=gid, ai_id=int(muse["id"]), ai_name="Muse",
            text="Muse round 1: Postgres scales better.", schedule_local=False,
        )
        assert p1["posted"] is True and p1["next_key"] == "local"
        assert mgr.debate_info(gid)["round"] == 2

        # Round 2 Local AI reply -> moves to Round 2 Muse
        r2 = mgr.run_local_ai_turn_sync(gid)
        assert r2["posted"] is True and mgr._state(gid).queue == [f"ai:{muse['id']}"]

        # Round 2 Muse reply -> stops after 2 rounds, Local AI posts summary, no Claude call, judge button shown (Section 13.7)
        p2 = mgr.post_from_outside_ai(
            group_id=gid, ai_id=int(muse["id"]), ai_name="Muse",
            text="Muse round 2: SQLite is fine for single PC.", schedule_local=False,
        )
        assert p2["posted"] is True and p2.get("debate_finished") is True
        dinfo = mgr.debate_info(gid)
        assert dinfo["active"] is False and dinfo["show_judge_button"] is True
        assert not record.exists()  # Claude was NOT called

        conn = connect(db)
        try:
            msgs = fstore.list_ai_room_messages(conn, gid, limit=20)
            assert any("Agree:" in m["text"] and "Disagree:" in m["text"] and "Open question:" in m["text"] for m in msgs)
        finally:
            conn.close()

        # /stop ends an active debate AND cancels a running Claude call
        mgr.owner_send(gid, "@Claude judge this", run_local_async=True)
        _time.sleep(0.15)
        stop_res = mgr.owner_send(gid, "/stop", run_local_async=False)
        assert stop_res["ok"] is True and stop_res.get("stopped") is True
        assert mgr.debate_info(gid)["active"] is False
    finally:
        mgr.shutdown()


# ---------------------------------------------------------------- Step 6: Muse email wake (Spec §9)


class _FakeSMTPClient:
    """In-process fake SMTP server/client for tests — NEVER sends real emails."""

    def __init__(self, sent_log: list[dict[str, Any]], *, fail_with: str | None = None) -> None:
        self.sent_log = sent_log
        self.fail_with = fail_with
        self.started_tls = False
        self.logged_in = False

    def __enter__(self) -> "_FakeSMTPClient":
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def starttls(self, context: Any = None) -> None:
        self.started_tls = True

    def login(self, user: str, password: str) -> None:
        self.logged_in = True

    def send_message(self, msg: Any, *, from_addr: str = "", to_addrs: list[str] | None = None) -> None:
        if self.fail_with:
            raise RuntimeError(self.fail_with)
        self.sent_log.append({
            "from": from_addr,
            "to": list(to_addrs or []),
            "subject": str(msg["Subject"]),
            "body": str(msg.get_content()).strip(),
            "tls": self.started_tls,
            "logged_in": self.logged_in,
        })


def test_step6_muse_wake_off_by_default_and_email_rules_cooldown_no_chat_text(tmp_path: Path) -> None:
    from secretary.friends import ai_room_muse_wake as air_mw

    sent: list[dict[str, Any]] = []
    db = tmp_path / "muse_wake.db"
    conn = connect(db)
    grp = fstore.create_ai_group(conn, name="Wake Room", now=NOW)
    gid = int(grp["id"])
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    muse, _ = fstore.add_group_ai(conn, gid, name="Muse", provider="Meta", now=NOW)
    conn.close()

    # 1. Default MUSE_WAKE=off -> never emails
    mgr_off = air.AIRoomManager(
        db_path=str(db),
        now_fn=lambda: NOW,
        tz=HK,
        llm=_StubLLM("Local ok"),
        muse_smtp_factory=lambda h, p, t: _FakeSMTPClient(sent),
    )
    try:
        mgr_off.owner_send(gid, "@Muse are you there?", run_local_async=False)
        assert len(sent) == 0
    finally:
        mgr_off.shutdown()

    # 2. MUSE_WAKE=email -> fixed subject/body, zero chat text, TLS, 2-min cooldown, non-blocking, late after 5 min
    clock = [2000.0]
    cfg = air_mw.MuseWakeConfig(
        mode="email",
        muse_email="muse-bot@muse.ai",
        emails_per_day=30,
        smtp_host="smtp.example.test",
        smtp_port=587,
        smtp_user="owner@example.test",
        smtp_password="super-secret-smtp-password",
    )
    assert "super-secret-smtp-password" not in repr(cfg)

    mgr = air.AIRoomManager(
        db_path=str(db),
        now_fn=lambda: NOW,
        tz=HK,
        llm=_StubLLM("Local carries on."),
        muse_wake_config=cfg,
        muse_emailed_timeout_s=300.0,
        muse_wake_cooldown_s=120.0,
        muse_smtp_factory=lambda h, p, t: _FakeSMTPClient(sent),
        mono_fn=lambda: clock[0],
    )
    try:
        # First @Muse while offline -> sends 1 email with fixed body & ZERO chat text (Section 13.10 & 13.11)
        mgr.owner_send(gid, "@Muse check confidential-phrase-xyz999", run_local_async=False)
        assert len(sent) == 1
        assert sent[0]["to"] == ["muse-bot@muse.ai"]
        assert sent[0]["subject"] == air_mw.MUSE_WAKE_SUBJECT
        assert sent[0]["body"] == air_mw.MUSE_WAKE_BODY
        assert "confidential-phrase-xyz999" not in sent[0]["body"]
        assert sent[0]["tls"] is True and sent[0]["logged_in"] is True

        conn = connect(db)
        try:
            msgs = fstore.list_ai_room_messages(conn, gid, limit=20)
            assert any(m.get("author") == "system" and m["text"] == "Muse was emailed." for m in msgs)
        finally:
            conn.close()

        # Chat is NOT blocked: Owner and Local AI carry on while Muse's 5-min hold stays active
        clock[0] += 10.0
        mgr.owner_send(gid, "Local, keep working while Muse wakes up", run_local_async=False)
        assert mgr._muse_emailed_until[(gid, f"ai:{muse['id']}")] > clock[0]

        # Second @Muse within 2-min cooldown -> NO second email (Section 13.11)
        clock[0] += 20.0
        mgr.owner_send(gid, "@Muse quick follow-up", run_local_async=False)
        assert len(sent) == 1

        # Muse arrives within 5 min -> accepted on-time
        clock[0] += 30.0
        p_ontime = mgr.post_from_outside_ai(
            group_id=gid, ai_id=int(muse["id"]), ai_name="Muse",
            text="Muse checked it.", schedule_local=False,
        )
        assert p_ontime["posted"] is True and not p_ontime.get("late")

        # Muse called wait_for_turn in last 60 s -> next @Muse after cooldown sends NO email
        clock[0] += 130.0  # past 2-min cooldown
        mgr.mark_ai_seen(gid, int(muse["id"]))  # Muse is waiting now
        mgr.owner_send(gid, "@Muse still here?", run_local_async=False)
        assert len(sent) == 1  # No email because Muse is already waiting!

        # AI writing @Muse NEVER emails Muse even when Muse is offline
        clock[0] += 200.0  # Muse now offline + past cooldown
        mgr.llm = _StubLLM("@Muse please check this")
        mgr.owner_send(gid, "Local, ask Muse if online", run_local_async=False)
        assert len(sent) == 1  # AI mention did NOT email Muse
    finally:
        mgr.shutdown()


def test_step6_muse_wake_smtp_failure_daily_cap_and_everyone(tmp_path: Path) -> None:
    from secretary.friends import ai_room_muse_wake as air_mw

    sent: list[dict[str, Any]] = []
    record = tmp_path / "ev_claude.jsonl"
    fake_ok = _make_fake_claude_script(tmp_path, record_file=record, mode="ok")

    db = tmp_path / "muse_wake_err.db"
    conn = connect(db)
    grp = fstore.create_ai_group(conn, name="Wake Err Room", now=NOW)
    gid = int(grp["id"])
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    muse, _ = fstore.add_group_ai(conn, gid, name="Muse", provider="Meta", now=NOW)
    conn.close()

    # 1. SMTP failure -> one plain line, skips Muse, no retry, never leaks password
    cfg_fail = air_mw.MuseWakeConfig(
        mode="email",
        muse_email="muse-bot@muse.ai",
        emails_per_day=30,
        smtp_host="smtp.example.test",
        smtp_user="owner@example.test",
        smtp_password="my-secret-password-999",
    )
    mgr_fail = air.AIRoomManager(
        db_path=str(db),
        now_fn=lambda: NOW,
        tz=HK,
        llm=_StubLLM("Local ok"),
        muse_wake_config=cfg_fail,
        muse_smtp_factory=lambda h, p, t: _FakeSMTPClient(sent, fail_with="auth failed my-secret-password-999"),
    )
    try:
        mgr_fail.owner_send(gid, "@Muse wake up", run_local_async=False)
        conn = connect(db)
        try:
            msgs = fstore.list_ai_room_messages(conn, gid, limit=20)
            sys_msgs = [m["text"] for m in msgs if m.get("author") == "system"]
            assert any("Could not email Muse" in t and "skipped" in t for t in sys_msgs)
            assert all("my-secret-password-999" not in t for t in sys_msgs)
        finally:
            conn.close()
    finally:
        mgr_fail.shutdown()

    # 2. @Everyone with an offline, emailed Muse: Claude does not wait for Muse
    conn = connect(db)
    grp2 = fstore.create_ai_group(conn, name="Everyone Wake Room", now=NOW)
    gid2 = int(grp2["id"])
    fstore.set_group_local_ai_enabled(conn, gid2, True, now=NOW)
    fstore.add_group_ai(conn, gid2, name="Muse", provider="Meta", now=NOW)
    conn.close()

    cfg_ok = air_mw.MuseWakeConfig(
        mode="email",
        muse_email="muse-bot@muse.ai",
        emails_per_day=30,
        smtp_host="smtp.example.test",
        smtp_user="owner@example.test",
        smtp_password="pw",
    )
    mgr_ev = air.AIRoomManager(
        db_path=str(db),
        now_fn=lambda: NOW,
        tz=HK,
        llm=_StubLLM("Local reply for everyone."),
        claude_calls_per_day=10,
        claude_cmd_override=fake_ok,
        muse_wake_config=cfg_ok,
        muse_emailed_timeout_s=300.0,
        muse_smtp_factory=lambda h, p, t: _FakeSMTPClient(sent),
    )
    try:
        mgr_ev.owner_send(gid2, "@Everyone thoughts?", run_local_async=False)
        assert len(sent) == 1
        conn = connect(db)
        try:
            msgs = fstore.list_ai_room_messages(conn, gid2, limit=20)
            assert any(m.get("sender_label") == "Claude" for m in msgs)
        finally:
            conn.close()
    finally:
        mgr_ev.shutdown()




