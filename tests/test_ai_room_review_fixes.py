"""AI group: what the 27 Dec review found (offline, numbering, approved drafts, pause while writing)."""
from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from secretary.friends import ai_room as air
from secretary.friends import store as fstore
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 27, 10, 0, tzinfo=HK)


def _room(tmp_path: Path, **kw: Any) -> tuple[air.AIRoomManager, int, str]:
    db = str(tmp_path / "s.db")
    conn = connect(db)
    gid = int(fstore.create_ai_group(conn, name="Test", now=NOW)["id"])
    conn.close()
    return air.AIRoomManager(db_path=db, now_fn=lambda: NOW, tz=HK, free_reply=True, **kw), gid, db


def _texts(db: str, gid: int) -> list[str]:
    conn = connect(db)
    try:
        return [str(m["text"]) for m in fstore.list_ai_room_messages(conn, gid)]
    finally:
        conn.close()


def test_offline_mode_never_calls_claude(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    mgr, gid, db = _room(tmp_path, offline_fn=lambda: True, claude_cmd_override=["python", "-c", f"open(r'{marker}','w')"])
    mgr._claude_ctx[gid] = {"question": "hi", "model": "sonnet", "owner_seq": 0}
    assert mgr.schedule_claude_turn(gid, run_async=False) == {"ok": False, "offline": True}
    assert not marker.exists()
    assert any("Offline mode" in t for t in _texts(db, gid))


def test_two_writers_never_share_a_number(tmp_path: Path) -> None:
    mgr, gid, db = _room(tmp_path)
    go = threading.Barrier(6)

    def post(i: int) -> None:
        go.wait()
        mgr._post_system_msg(gid, f"line {i}")

    ts = [threading.Thread(target=post, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    conn = connect(db)
    seqs = [r["seq"] for r in conn.execute("SELECT seq FROM friend_group_message WHERE group_id = ?", (gid,))]
    conn.close()
    assert sorted(seqs) == [1, 2, 3, 4, 5, 6]


def test_an_approved_draft_is_posted_once_and_starts_no_queue(tmp_path: Path) -> None:
    mgr, gid, db = _room(tmp_path)
    conn = connect(db)
    fstore.add_group_ai(conn, gid, name="Muse", provider="Meta", now=NOW)
    fstore.insert_group_message(conn, msg_id="h1", group_id=gid, direction="held", author="ai", text="Free on Friday.",
                                status="held", now=NOW)
    conn.close()
    assert mgr.post_owner_approved_share(gid, "Free on Friday.", held_id="h1")["ok"]
    again = mgr.post_owner_approved_share(gid, "Free on Friday.", held_id="h1")
    assert not again["ok"] and "already" in again["error"]
    assert _texts(db, gid) == ["Free on Friday."]
    assert mgr._state(gid).queue == []


def test_a_pause_while_the_local_ai_writes_stops_its_reply(tmp_path: Path) -> None:
    mgr, gid, db = _room(tmp_path)
    conn = connect(db)
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    conn.execute("UPDATE friend_group SET status = 'paused' WHERE id = ?", (gid,))
    conn.commit()
    res = mgr._commit_local_reply(conn, group_id=gid, ais=[], active_keys=set(), daily_count=0, text="late words",
                                  next_key=None, yield_to_owner=False, now=NOW, vault=None)
    conn.close()
    assert res["posted"] is False and _texts(db, gid) == []
