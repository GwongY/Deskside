"""Chat search_memory over the notes index (plain data only; asyncio needs sockets, so not in test_private_cortex)."""
from __future__ import annotations

from secretary.collectors import notes_cortex


def test_chat_search_memory_notes_returns_plain_hits(tmp_path):
    import asyncio
    from secretary.chat.intents import SearchMemoryIntent
    from secretary.chat.service import UnifiedChatService
    from secretary.config import Settings
    from secretary.store.db import connect

    notes = tmp_path / "vault"
    (notes / "sub").mkdir(parents=True)
    (notes / "sub" / "plan.md").write_text("# Thesis plan\nFinish the quokka chapter", encoding="utf-8")
    db = tmp_path / "s.db"
    conn = connect(db)
    notes_cortex.index_notes(conn, notes)
    conn.close()
    intent = SearchMemoryIntent(query="quokka", sources=["mail", "notes"])
    on = UnifiedChatService(db, Settings(_env_file=None, db_path=db, notes_dir=notes), llm=None)
    res = asyncio.run(on.execute_safe_intent(intent))
    hit = res.card_payload["notes"][0]
    assert hit["title"] == "Thesis plan" and hit["name"] == "plan.md" and "quokka" in hit["snippet"]
    assert str(tmp_path) not in str(res.card_payload)
    off = UnifiedChatService(db, Settings(_env_file=None, db_path=db), llm=None)
    assert "notes" not in asyncio.run(off.execute_safe_intent(intent)).card_payload
