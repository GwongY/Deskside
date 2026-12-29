"""Connecting two people: one makes the invite, the other pastes it, the first confirms (offline, no network)."""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.friends import invite as finvite
from secretary.friends import listener as flistener
from secretary.friends import rules as frules
from secretary.friends import service as fservice
from secretary.friends import store as fstore
from secretary.store import repo
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 28, 20, 0, tzinfo=HK)
HDR = {"X-Secretary-Request": "1"}


def _app(tmp_path: Path, who: str, port: int) -> tuple[Path, TestClient, TestClient]:
    """One person's PC: the database, the app page and the listener their friend reaches."""
    folder = tmp_path / who
    folder.mkdir()
    db = folder / "s.db"
    conn = connect(db)
    repo.set_profile(conn, {"name": who})
    conn.close()
    settings = Settings(_env_file=None, db_path=db, finance_db_path=folder / "f.db", friends_enabled=True, friends_port=port)
    page = TestClient(create_dashboard_app(db, llm=None, settings=settings, now_fn=lambda: NOW))
    door = TestClient(flistener.build_listener_app(name=who, port=port, db_path=str(db), now_fn=lambda: NOW))
    return db, page, door


def _friend(db: Path, fid: int) -> dict[str, Any]:
    conn = connect(db)
    try:
        return dict(fstore.get_friend(conn, fid))
    finally:
        conn.close()


def test_two_apps_connect_with_one_paste_and_one_confirm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ada_db, ada, ada_door = _app(tmp_path, "Ada", 8811)
    ben_db, ben, ben_door = _app(tmp_path, "Ben", 8812)
    monkeypatch.setattr(httpx, "post", lambda url, json, **kw: ada_door.post(url.split("8811", 1)[1], json=json))

    made = ada.post("/api/friends/invite", json={"name": "Benny"}, headers=HDR).json()
    assert made["only_this_pc"] is True
    fid = made["friend_id"]
    # nobody has pasted it, so there is nobody to confirm
    assert ada.post(f"/api/friends/{fid}/confirm", json={}, headers=HDR).status_code == 400

    got = ben.post("/api/friends/accept", json={"invite": made["invite"]}, headers=HDR)
    assert got.status_code == 200, got.text
    bid = got.json()["friend_id"]
    assert _friend(ben_db, bid)["status"] == "waiting"
    assert _friend(ada_db, fid)["status"] == "waiting" and _friend(ada_db, fid)["name"] == "Benny"
    assert finvite.get_key(str(ada_db), fid, "sends") == finvite.get_key(str(ben_db), bid, "accepts")
    assert finvite.get_key(str(ada_db), fid, "accepts") == finvite.get_key(str(ben_db), bid, "sends")

    assert ada.post(f"/api/friends/{fid}/confirm", json={}, headers=HDR).status_code == 200
    assert _friend(ada_db, fid)["status"] == "active"

    async def carry(*, stored_address: str, bearer_key: str, text: str, meta: Any) -> dict[str, Any]:
        assert stored_address == "http://127.0.0.1:8812"
        r = ben_door.post("/a2a", headers={"Authorization": f"Bearer {bearer_key}", "A2A-Version": "1.0"}, json={
            "jsonrpc": "2.0", "id": "1", "method": "SendMessage",
            "params": {"message": {"messageId": meta.id, "role": "ROLE_USER",
                                   "parts": [{"text": text}, {"data": meta.model_dump(exclude_none=True)}]}}})
        assert r.status_code == 200 and "error" not in r.json(), r.text
        return r.json()

    asyncio.run(fservice.flush_and_process_tick(str(ada_db), now=NOW, tz=HK, llm=None, transport=carry))
    assert _friend(ben_db, bid)["status"] == "active"
    conn = connect(ben_db)
    assert conn.execute("SELECT COUNT(*) FROM friend_message").fetchone()[0] == 0  # not a chat message
    conn.close()

    again = ben.post("/api/friends/accept", json={"invite": made["invite"]}, headers=HDR)
    assert again.status_code == 400 and "Ask for a new one" in again.json()["detail"]


@pytest.mark.parametrize(("address", "mine", "later", "says"), [
    ("http://127.0.0.1:8811", "http://127.0.0.1:8811", 0, "your own invite"),
    ("http://127.0.0.1:8811", "http://127.0.0.1:8812", 16, "run out"),
    ("https://ada.tail1.ts.net", "http://127.0.0.1:8812", 0, "Tailscale"),
])
def test_an_invite_that_cannot_work_says_why_and_sends_nothing(tmp_path: Path, address: str, mine: str, later: int, says: str) -> None:
    conn = connect(tmp_path / "s.db")
    _fid, line = finvite.make_invite(conn, address=address, peer_name="Ada", now=NOW)

    def never(*a: Any, **k: Any) -> None:
        raise AssertionError("must not connect")

    with pytest.raises(ValueError, match=says):
        finvite.accept_invite(conn, db_key="x", line=line, my_address=mine, my_name="", name="",
                              now=NOW + timedelta(minutes=later), post=never)
    conn.close()


def test_an_invite_with_a_broken_date_says_so_in_plain_words(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    line = "campus-friend://invite?addr=http://127.0.0.1:8811&secret=abc&exp=soon"
    with pytest.raises(ValueError, match="copy it again"):
        finvite.accept_invite(conn, db_key="x", line=line, my_address="http://127.0.0.1:8812", my_name="", name="", now=NOW)
    conn.close()


def test_a_closed_app_or_a_strange_answer_adds_no_friend(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    _fid, line = finvite.make_invite(conn, address="http://127.0.0.1:8811", peer_name="Ada", now=NOW)
    before = len(fstore.list_friends(conn))

    def closed(*a: Any, **k: Any) -> None:
        raise httpx.ConnectError("no")

    for post, says in ((closed, "has to be open"), (lambda *a, **k: httpx.Response(200, json=["x"]), "do not understand")):
        with pytest.raises(ValueError, match=says):
            finvite.accept_invite(conn, db_key="x", line=line, my_address="http://127.0.0.1:8812", my_name="", name="",
                                  now=NOW, post=post)
    assert len(fstore.list_friends(conn)) == before
    conn.close()


def test_resume_never_skips_the_confirmation_and_a_group_needs_it(tmp_path: Path) -> None:
    db, page, _door = _app(tmp_path, "Ada", 8811)
    conn = connect(db)
    fid = fstore.create_friend(conn, name="Ben", address="http://127.0.0.1:8812", now=NOW, status="waiting")
    conn.close()
    page.post(f"/api/friends/{fid}/pause", json={"paused": True}, headers=HDR)
    page.post(f"/api/friends/{fid}/pause", json={"paused": False}, headers=HDR)
    assert _friend(db, fid)["status"] == "waiting"
    r = page.post("/api/friend-groups", json={"name": "qw", "member_ids": [fid]}, headers=HDR)
    assert r.status_code == 400 and "Ben is not connected yet" in r.json()["detail"]


def test_school_topics_are_gone_and_never_shared_for_someone_who_is_not_a_student(tmp_path: Path) -> None:
    db, page, _door = _app(tmp_path, "Ada", 8811)
    conn = connect(db)
    fid = fstore.create_friend(conn, name="Ben", address="http://127.0.0.1:8812", now=NOW, status="active",
                               local_confirmed=True, peer_confirmed=True)
    frules.set_rule(conn, fid, "course_deadlines", "share", now=NOW)
    assert frules.get_rules(conn, fid)["course_deadlines"] == "share"
    conn.execute("INSERT OR REPLACE INTO setting(key, value) VALUES ('user_kind', 'retired')")
    conn.commit()
    assert frules.get_rules(conn, fid)["course_deadlines"] == "never"
    assert frules.set_rule(conn, fid, "course_deadlines", "share", now=NOW)[0] is False
    conn.close()
    shown = page.get("/api/friends").json()["friends"][0]["rules"]
    assert not set(shown) & set(frules.SCHOOL_TOPICS) and "plans" in shown


def test_a_busy_database_says_so_in_plain_words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _db, page, _door = _app(tmp_path, "Ada", 8811)

    def busy(*a: Any, **k: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(fstore, "list_friends", busy)
    r = page.get("/api/friends")
    assert r.status_code == 503 and "busy saving" in r.json()["detail"]


def test_an_answer_that_waits_for_delivery_is_not_offered_again(tmp_path: Path) -> None:
    db, page, _door = _app(tmp_path, "Ada", 8811)
    conn = connect(db)
    fid = fstore.create_friend(conn, name="Ben", address="http://127.0.0.1:9", now=NOW, status="active",
                               local_confirmed=True, peer_confirmed=True)
    fstore.insert_message(conn, msg_id="h1", friend_id=fid, direction="held", author="ai", text="See you there.",
                          status="held", now=NOW)
    conn.close()
    card = page.post(f"/api/friends/{fid}/held/h1/propose", json={"text": "See you there."}, headers=HDR)
    assert card.status_code == 200, card.text
    r = page.post("/api/approvals/confirm", json={k: v for k, v in card.json().items() if k != "expires_at"}, headers=HDR)
    assert r.status_code == 200, r.text
    conn = connect(db)
    assert fstore.held_drafts(conn, fid) == []
    assert conn.execute("SELECT COUNT(*) FROM friend_message WHERE direction = 'out'").fetchone()[0] == 1
    conn.close()
