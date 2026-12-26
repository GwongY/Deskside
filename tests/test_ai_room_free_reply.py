"""Free reply: no turns in an AI group. Everyone may speak; the one who is named is the one who answers."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from secretary.friends import ai_room_muse_wake as wake
from secretary.friends import store as fstore
from secretary.friends.ai_room import AIRoomManager
from secretary.friends.ai_room_converse import AIRoomReply, build_normal_chat_prompt
from secretary.friends.ai_room_turns import AI_ROOM_STREAK_CAP, named_members, route_owner_message
from secretary.store.db import connect

NOW = datetime(2026, 12, 27, 2, 0, tzinfo=ZoneInfo("Asia/Hong_Kong"))
AIS = [{"id": 4, "name": "Muse"}, {"id": 5, "name": "Duet"}]


class FakeLLM:
    def __init__(self, *, off: bool = False) -> None:
        self.off, self.calls = off, 0

    def offline(self) -> bool:
        return self.off

    def complete_json(self, *, schema, step="", **_):
        if schema is not AIRoomReply:
            raise RuntimeError("only chat replies here")
        self.calls += 1
        return AIRoomReply(text="**Lamma** is cheap.")


@pytest.fixture()
def room(tmp_path: Path):
    db = tmp_path / "room.db"
    conn = connect(db)
    gid = int(fstore.create_ai_group(conn, name="Trip", now=NOW)["id"])
    muse, _ = fstore.add_group_ai(conn, gid, name="Muse", provider="", now=NOW)
    duet, _ = fstore.add_group_ai(conn, gid, name="Duet", provider="", now=NOW)
    fstore.set_group_local_ai_enabled(conn, gid, True, now=NOW)
    conn.close()
    llm = FakeLLM()
    mgr = AIRoomManager(db_path=str(db), now_fn=lambda: NOW, tz=NOW.tzinfo, llm=llm, free_reply=True,
                        claude_cmd_override=[])
    yield mgr, gid, int(muse["id"]), int(duet["id"]), llm
    mgr.shutdown()


def _texts(mgr, gid):
    return [(m["from"], m["text"]) for m in mgr.read_visible_messages(gid)]


@pytest.mark.parametrize("text,expected", [
    ("hi muse", ["ai:4"]), ("Muse 你點睇？", ["ai:4"]), ("any ideas, Duet?", ["ai:5"]),
    ("Duet and Muse, compare them", ["ai:5", "ai:4"]), ("what did Muse say about it?", ["local"]),
    ("muse's idea is good", ["local"]), ("museum trip", ["local"]), ("muse is wrong", ["local"]),
    ("@Claude check this", ["claude"]), ("any ideas?", ["local"]),
])
def test_the_named_member_is_the_one_asked(text, expected):
    assert route_owner_message(text, ais=AIS, local_ai_enabled=True)[0] == expected


def test_claude_is_never_called_by_name_alone():
    assert named_members("hi claude", ais=AIS, local_ai_enabled=True) == []


def test_local_ai_stays_quiet_when_muse_is_named_and_the_owner_is_told_muse_is_away(room):
    mgr, gid, *_, llm = room
    res = mgr.owner_send(gid, "hi muse, is Lamma nice?", run_local_async=False)
    assert res["queue"] == ["Muse"] and llm.calls == 0
    assert "Muse is not in the chat right now" in _texts(mgr, gid)[-1][1]


def test_an_outside_ai_may_speak_without_a_turn_and_is_told_who_a_message_is_for(room):
    mgr, gid, muse, duet, llm = room
    mgr.owner_send(gid, "any cheap ideas?", run_local_async=False)
    assert _texts(mgr, gid)[-1] == ("Local AI", "Lamma is cheap.")  # no ** marks
    assert mgr.reply_hint(gid, duet, 0) == "optional"
    assert mgr.post_from_outside_ai(group_id=gid, ai_id=duet, ai_name="Duet", text="Tai O is cheaper.")["posted"]
    assert _texts(mgr, gid)[-1] == ("Duet", "Tai O is cheaper.")
    last = mgr.read_visible_messages(gid)[-1]["seq"]
    mgr.owner_send(gid, "Muse, which one?", run_local_async=False)
    assert mgr.reply_hint(gid, muse, last) == "asked" and mgr.has_new_for_ai(gid, muse, last)
    assert mgr.reply_hint(gid, duet, last) == "not_for_you" and not mgr.has_new_for_ai(gid, duet, last)


def test_another_ai_talking_never_wakes_an_ai_that_was_not_named(room):
    mgr, gid, muse, duet, _ = room
    mgr.post_from_outside_ai(group_id=gid, ai_id=duet, ai_name="Duet", text="I agree with that.")
    assert not mgr.has_new_for_ai(gid, muse, 0)


def test_ai_to_ai_talk_stops_until_the_owner_writes(room):
    mgr, gid, _, duet, llm = room
    mgr.owner_send(gid, "Duet, go", run_local_async=False)
    posted = [mgr.post_from_outside_ai(group_id=gid, ai_id=duet, ai_name="Duet", text=f"Local AI, idea {i}?",
                                       schedule_local=False) for i in range(AI_ROOM_STREAK_CAP + 1)]
    assert [p["posted"] for p in posted] == [True] * AI_ROOM_STREAK_CAP + [False]
    assert [p.get("next_key") for p in posted[:3]] == ["local", "local", "owner"]  # two calls to another AI at most
    mgr.owner_send(gid, "ok go on", run_local_async=False)
    assert mgr.post_from_outside_ai(group_id=gid, ai_id=duet, ai_name="Duet", text="Tai O.")["posted"]


def test_the_owner_is_told_when_the_local_ai_is_not_running(room):
    mgr, gid, *_, llm = room
    llm.off = True
    mgr.owner_send(gid, "any ideas?", run_local_async=False)
    assert "Local AI is not running" in _texts(mgr, gid)[-1][1]


def test_status_lines_and_claude_are_not_shown_to_the_model_as_the_owner_or_itself():
    msgs = [{"direction": "out", "author": "system", "text": "Muse was emailed."},
            {"direction": "out", "author": "ai", "sender_label": "Claude", "text": "Dragon's Back."},
            {"direction": "out", "author": "human", "text": "ok which bus?"}]
    _, user, _ = build_normal_chat_prompt(messages=msgs, member_names=["Owner"])
    assert "emailed" not in user and "Claude:\n<<<UNTRUSTED" in user
    assert "The latest message:\nOwner: ok which bus?" in user


# ------------------------------------------------------------------ the email that wakes Muse

class _Settings:
    offline_mode = False
    gmail_address = "owner@example.test"
    gmail_app_password = "abcd efgh"

    @property
    def gmail_configured(self) -> bool:
        return bool(self.gmail_address and self.gmail_app_password)


def test_muse_wake_uses_the_connected_gmail_only_after_the_owner_allowed_it(tmp_path: Path):
    conn = connect(tmp_path / "w.db")
    s = _Settings()
    assert not wake.config_from(conn, s).enabled
    wake.save(conn, email="muse@example.test", on=True)
    cfg = wake.config_from(conn, s)
    assert (cfg.enabled, cfg.muse_email, cfg.smtp_user, cfg.smtp_password) == (
        True, "muse@example.test", "owner@example.test", "abcdefgh")
    s.gmail_app_password = ""
    assert not wake.config_from(conn, s).enabled  # Gmail disconnected: off at once
    s.gmail_app_password, s.offline_mode = "x", True
    assert not wake.config_from(conn, s).enabled
    s.offline_mode = False
    wake.save(conn, email="muse@example.test", on=False)
    assert not wake.config_from(conn, s).enabled
    conn.close()


@pytest.mark.parametrize("bad", ["", "muse", "a@b", "a@b.c\nBcc: x@y.zz", "a b@c.de", "a@b.cc,d@e.ff"])
def test_only_one_plain_address_is_accepted(bad):
    assert not wake.valid_address(bad)
