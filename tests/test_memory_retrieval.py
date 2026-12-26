"""Offline tests for selective retrieval of local owner_note.* memory in runner._workspace_context."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from secretary.agent_loop.runner import _select_relevant_notes, _workspace_context
from secretary.store import repo
from secretary.store.db import connect


def _rows(items: list[tuple[str, str]]) -> list[dict[str, str]]:
    return [{"key": f"owner_note.{k}", "value": v} for k, v in items]


def test_select_relevant_notes_keeps_all_when_small():
    rows = _rows([("a", "alpha"), ("b", "beta"), ("c", "gamma")])
    assert _select_relevant_notes(rows, "completely unrelated", limit=3) == rows


def test_select_relevant_notes_filters_english_and_cjk_and_caps_at_limit():
    rows = _rows([
        ("hall", "Stays at Homantin hall"),
        ("coffee", "Prefers iced latte"),
        ("comp1011_lab", "COMP1011 lab reports use APA style"),
        ("timetable", "Friday morning is free"),
        ("gym", "Works out on Tuesday"),
        ("zh_sleep", "平日晚上十二點前瞓覺"),
    ])

    en = _select_relevant_notes(rows, "Check my COMP1011 lab report format", limit=3)
    assert [r["key"] for r in en] == ["owner_note.comp1011_lab"]

    zh = _select_relevant_notes(rows, "我平日幾點瞓覺好？", limit=3)
    assert [r["key"] for r in zh] == ["owner_note.zh_sleep"]

    assert _select_relevant_notes(rows, "Check weather in Tokyo", limit=3) == []

    many = _rows([(f"n{i}", f"COMP1011 lab note {i}") for i in range(6)])
    top = _select_relevant_notes(many, "COMP1011 lab", limit=3)
    assert len(top) == 3


def test_workspace_context_only_includes_matching_notes(tmp_path: Path):
    db = tmp_path / "sec.db"
    conn = connect(db)
    try:
        for k, v in [
            ("hall", "Homantin hall"),
            ("coffee", "Iced latte"),
            ("comp1011", "COMP1011 tutor is Dr Chan"),
            ("gym", "Tuesday 18:00"),
            ("music", "Cantopop"),
        ]:
            repo.set_setting(conn, f"owner_note.{k}", v)
    finally:
        conn.close()

    ctx = SimpleNamespace(
        db_path=db,
        owner_request="Who is my COMP1011 tutor?",
        desktop_surface=None,
    )
    out = _workspace_context(ctx, computer_use=False)
    assert "COMP1011 tutor is Dr Chan" in out
    assert "Iced latte" not in out
    assert "Cantopop" not in out

    ctx_other = SimpleNamespace(
        db_path=db,
        owner_request="Something unrelated about astronomy",
        desktop_surface=None,
    )
    out_other = _workspace_context(ctx_other, computer_use=False)
    assert "Saved owner preferences/notes:" not in out_other
