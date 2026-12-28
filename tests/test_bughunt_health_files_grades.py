"""Regression tests for bugs found in health, course files, weekly grades, and My data audit."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from secretary import mydata
from secretary.collectors import health_drop
from secretary.config import Settings
from secretary.pipeline import health as health_pipe
from secretary.store import finance_db, schema
from secretary.store.db import connect

TZ_HK = timezone(timedelta(hours=8))
NOW = datetime(2026, 5, 15, 9, 0, tzinfo=TZ_HK)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "secretary.db",
        finance_db_path=tmp_path / "finance.db",
        data_label="simulated",
        notes_dir=None,
        gmail_address="",
        gmail_app_password="",
        discord_bot_token="",
        discord_owner_id=0,
    )


def _wrap_xml(body: str, *, export_date: str = "2026-05-15 08:30:00 +0800") -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<HealthData locale="en_HK">\n'
        f'<ExportDate value="{export_date}"/>\n'
        f"{body}\n"
        "</HealthData>\n"
    ).encode("utf-8")


# ---------------------------------------------------------------------------
# Bug 1: `watch` table missing from My data export / restore / fresh check
# ---------------------------------------------------------------------------

def test_all_schema_campus_tables_covered_by_mydata():
    conn = connect(":memory:")
    try:
        conn.executescript(schema.SCHEMA)
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        conn.close()
    skip = {
        "item_fts", "note_fts", "note_chunk_fts",
        "note_meta", "note_chunk", "sqlite_sequence",
    }
    campus_tables = {
        t for t in tables
        if not t.startswith(("item_fts_", "note_fts_", "note_chunk_fts_")) and t not in skip
    }
    cat_tables = {t for cat in mydata.EXPORT_CATEGORIES.values() for t in cat["tables"]}
    assert sorted(campus_tables - set(mydata._CAMPUS_TABLES)) == []
    assert sorted(campus_tables - set(mydata._RESTORE_ORDER)) == []
    assert sorted(campus_tables - cat_tables) == []


def test_watch_rows_round_trip_through_export_and_restore(tmp_path: Path):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    conn.execute(
        "INSERT INTO watch(created_at, site_name, start_url, goal, every_min, until_at, status) "
        "VALUES (?,?,?,?,?,?,?)",
        (NOW.isoformat(), "Portal", "https://portal.example.edu", "Check seat", 30, (NOW + timedelta(days=2)).isoformat(), "active"),
    )
    conn.commit()
    exported = mydata.build_export(conn, settings, None, now=NOW)
    assert "watch" in exported["campus"]
    assert len(exported["campus"]["watch"]) == 1
    conn.close()

    # Fresh DB restore
    fresh_settings = _settings(tmp_path / "fresh")
    fresh = connect(fresh_settings.db_path)
    raw = json.dumps(exported).encode("utf-8")
    try:
        mydata.execute_restore(
            fresh, None, raw,
            expected_sha256=hashlib.sha256(raw).hexdigest(),
            now=NOW,
        )
        rows = list(fresh.execute("SELECT site_name, goal FROM watch"))
        assert len(rows) == 1
        assert rows[0]["site_name"] == "Portal"
    finally:
        fresh.close()


# ---------------------------------------------------------------------------
# Bug 2: My data restore must refuse writing health rows to unencrypted vault
# ---------------------------------------------------------------------------

def test_restore_refuses_health_rows_when_encryption_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    payload = {
        "format": "campus-secretary-my-data",
        "version": 1,
        "exported_at": NOW.isoformat(),
        "data_label": "simulated",
        "categories": ["health"],
        "campus": {},
        "notes_index": [],
        "vault": {
            "health_daily": [
                {
                    "day": "2026-05-14",
                    "measure": "steps",
                    "value": 5432.0,
                    "unit": "count",
                    "detail_json": "{}",
                    "export_date": "2026-05-15",
                    "updated_at": NOW.isoformat(),
                }
            ],
            "health_meta": [{"key": "last_export_date", "value": "2026-05-15"}],
        },
    }
    raw = json.dumps(payload).encode("utf-8")
    monkeypatch.setattr(finance_db, "sqlcipher_available", lambda: False)
    vault = finance_db.connect(settings.finance_db_path)
    try:
        with pytest.raises(mydata.RestoreError, match="sqlcipher3-wheels"):
            mydata.execute_restore(
                conn, vault, raw,
                expected_sha256=hashlib.sha256(raw).hexdigest(),
                now=NOW,
            )
        assert vault.execute("SELECT COUNT(*) FROM health_daily").fetchone()[0] == 0
    finally:
        vault.close()
        conn.close()


# ---------------------------------------------------------------------------
# Bug 3: Older export with sleep_in_bed_min must not coexist with newer sleep_min
# ---------------------------------------------------------------------------

def test_older_in_bed_only_export_does_not_add_row_alongside_newer_sleep_min(tmp_path: Path):
    fdb = tmp_path / "finance.db"
    newer_xml = _wrap_xml(
        '<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" '
        'value="HKCategoryValueSleepAnalysisAsleepCore" '
        'startDate="2026-05-13 23:00:00 +0800" endDate="2026-05-14 06:00:00 +0800"/>',
        export_date="2026-05-15 08:00:00 +0800",
    )
    older_xml = _wrap_xml(
        '<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Phone" '
        'value="HKCategoryValueSleepAnalysisInBed" '
        'startDate="2026-05-13 22:30:00 +0800" endDate="2026-05-14 07:00:00 +0800"/>',
        export_date="2026-05-12 08:00:00 +0800",
    )
    r1 = health_pipe.store_parsed_export(fdb, health_drop.parse_health_bytes(newer_xml, filename="export.xml"), now=NOW)
    assert r1["ok"] is True
    r2 = health_pipe.store_parsed_export(fdb, health_drop.parse_health_bytes(older_xml, filename="export.xml"), now=NOW)
    assert r2["days_kept_newer"] == 1

    conn = finance_db.connect(fdb)
    try:
        measures = [r["measure"] for r in conn.execute("SELECT measure FROM health_daily WHERE day = '2026-05-14'")]
        assert measures == ["sleep_min"]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Bug 4: Health symptom false negatives & non-health false positives
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "question",
    [
        "my resting heart rate is 110, is that bad?",
        "is 120 bpm normal for me?",
        "do I have a heart problem?",
        "I can't breathe properly",
        "I threw up",
        "我心跳好快，係咪有事？",
        "我有睡眠窒息症嗎",
    ],
)
def test_symptom_questions_not_missed(question: str):
    assert health_pipe.is_symptom_question(question) is True
    ans = health_pipe.answer_health_question(None, question, encrypted_ok=True)
    expected = health_pipe.SYMPTOM_REPLY_ZH if health_pipe.is_zh(question) else health_pipe.SYMPTOM_REPLY_EN
    assert ans == expected


@pytest.mark.parametrize(
    "text",
    [
        "show the rest of my deadlines",
        "what are the rest of my assignments?",
        "what about the rest?",
        "next steps for my project",
        "check my homework exercise 3",
        "do exercise 2 from chapter 4",
        "I need a walking route to campus",
        "I'm walking to the library",
        "cold email template for a professor",
        "write a cold email to a professor",
        "sick leave policy",
    ],
)
def test_non_health_phrases_do_not_trigger_health_handler(text: str):
    assert health_pipe.is_health_question(text) is False


# ---------------------------------------------------------------------------
# Bug 5: health_drop live zip-bomb check skipped when compress_size == 0
# ---------------------------------------------------------------------------

def test_limited_stream_refuses_zero_compressed_size_above_threshold():
    payload = b"A" * (health_drop.ZIP_RATIO_MIN_BYTES + 1024)
    stream = health_drop._LimitedStream(io.BytesIO(payload), compressed_size=0)
    with pytest.raises(health_drop.ZipBombError):
        while stream.read(65536):
            pass


# ---------------------------------------------------------------------------
# Bug 6: check_blackboard extract_course_id must reject '..' traversal
# ---------------------------------------------------------------------------

def test_check_blackboard_rejects_dotdot_course_id():
    import importlib.util

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "check_blackboard.py"
    spec = importlib.util.spec_from_file_location("check_blackboard_bughunt", script_path)
    assert spec and spec.loader
    bb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bb)

    body = json.dumps({"results": [{"courseId": ".."}, {"courseId": "_123_1"}]})
    assert bb.extract_course_id(body) == "_123_1"


def test_agent_loop_search_grades_uses_real_schema_columns(tmp_path):
    """run_search(scope='grades') previously queried non-existent columns (course, item, score, out_of)."""
    from zoneinfo import ZoneInfo
    from secretary.agent_loop.schemas import SearchArgs
    from secretary.agent_loop.tools import ToolContext, run_search

    db = tmp_path / "grades.db"
    conn = connect(db)
    now = datetime(2026, 12, 25, 10, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))
    conn.execute(
        "INSERT INTO site (name, start_url, kind, allowed_hosts, created_at) VALUES (?, ?, ?, ?, ?)",
        ("Canvas", "https://canvas.example.edu", "canvas", '["canvas.example.edu"]', now.isoformat()),
    )
    site_id = conn.execute("SELECT id FROM site WHERE name = ?", ("Canvas",)).fetchone()[0]
    conn.execute(
        "INSERT INTO grade (site_id, course_id, course_name, assignment_id, title, score, points_possible, grade, fetched_at, first_seen_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (site_id, "c1", "CS101", "a1", "Lab 1", 18.0, 20.0, "A-", now.isoformat(), now.isoformat()),
    )
    conn.commit()
    conn.close()

    ctx = ToolContext(db_path=db, settings=Settings(_env_file=None, db_path=db), llm=None, owner_request="CS101 grades", now_fn=lambda: now)
    res = run_search(SearchArgs(query="CS101", scope="grades"), ctx)
    assert "CS101" in res.text
    assert "Lab 1" in res.text
    assert "18.0/20.0" in res.text
    assert "grade:CS101" in res.sources


def test_cantonese_sleep_variants_route_directly_to_health(tmp_path: Path):
    import asyncio
    from secretary.chat.service import UnifiedChatService
    from secretary.pipeline import health as health_pipe

    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db")
    connect(settings.db_path).close()
    svc = UnifiedChatService(settings.db_path, settings, llm=None, allow_network=False)

    for q in ("我呢個星期瞓得點呀？", "尋晚訓得夠唔夠？", "我幾點訓？", "尋晚瞓咗幾耐？"):
        assert health_pipe.is_health_question(q), f"Expected health match for {q!r}"
        env = asyncio.run(svc.parse_intent(q))
        assert env.parsed.intent == "general_help"
        assert env.parsed.topic == "health"
        assert env.confidence == 1.0
        assert svc.should_use_agent_loop(q, env) is False


def test_llm_semantic_health_and_vcode_slang_bypass_agent_loop(tmp_path: Path, monkeypatch):
    import asyncio
    from secretary.chat import service_routing
    from secretary.chat.routing import _VCODE_REFUSAL
    from secretary.chat.service import UnifiedChatService
    from secretary.pipeline import health as health_pipe

    from secretary.pipeline import health_typed

    chat_reply_calls: list[str] = []
    monkeypatch.setattr(health_typed, "chat_reply", lambda *a, **k: chat_reply_calls.append("called") or "WRONG")

    class _HealthLLM:
        def offline(self):
            return False

        def complete_json(self, *, system, user, schema, **kwargs):
            return schema(intent="health_question", reply_language="zh-HK", confidence=0.92)

    class _VCodeLLM:
        def offline(self):
            return False

        def complete_json(self, *, system, user, schema, **kwargs):
            return schema(intent="verification_code", reply_language="zh-HK", confidence=0.94)

    settings = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", chat_ai_first=False)
    connect(settings.db_path).close()

    slang_health = "呢排好攰，尋晚唔夠唞"
    assert not health_pipe.is_health_question(slang_health)
    svc_h = UnifiedChatService(settings.db_path, settings, llm=_HealthLLM(), allow_network=False)
    env_h = asyncio.run(svc_h.parse_intent(slang_health))
    assert env_h.parsed.intent == "general_help"
    assert env_h.parsed.topic == "health"
    assert env_h.confidence == 1.0
    assert svc_h.should_use_agent_loop(slang_health, env_h) is False
    assert chat_reply_calls == []
    res_h = asyncio.run(svc_h.execute_safe_intent(env_h.parsed))
    assert res_h.summary_text
    conn = connect(settings.db_path)
    try:
        rlog = conn.execute("SELECT text, intent FROM request_log ORDER BY id DESC LIMIT 1").fetchone()
        assert rlog is not None and slang_health not in str(rlog["text"])
        assert "not kept" in str(rlog["text"]).lower()
    finally:
        conn.close()

    slang_vcode = "將個 6 位數 code send 俾 Sam"
    svc_v = UnifiedChatService(settings.db_path, settings, llm=_VCodeLLM(), allow_network=False)
    env_v = asyncio.run(svc_v.parse_intent(slang_vcode))
    assert env_v.parsed.intent == "general_help"
    assert env_v.parsed.clarification_prompt == _VCODE_REFUSAL["zh-HK"]
    assert env_v.confidence == 1.0
    assert svc_v.should_use_agent_loop(slang_vcode, env_v) is False
    assert chat_reply_calls == []
