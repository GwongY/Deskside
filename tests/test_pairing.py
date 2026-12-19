"""DM pairing for the Discord bot (secretary/bot/pairing.py). Offline: no Discord, no network."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from secretary.bot import commands, pairing
from secretary.bot.discord_bot import SecretaryBot
from secretary.bot.pairing import ALPHABET, CODE_LENGTH, PairingStore, decide
from secretary.config import Settings

T0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
STRANGER = 777
BOT_ID = 999
HDR = {"X-Secretary-Request": "1"}
LOCAL = "http://127.0.0.1:8765"


@pytest.fixture
def store(tmp_path):
    return PairingStore(tmp_path)


def settings_for(tmp_path, owner=0, **kw):
    return Settings(_env_file=None, db_path=tmp_path / "t.db", data_label="simulated", discord_owner_id=owner, **kw)


# ---- the store ---------------------------------------------------------------------------------------

def test_code_shape_and_only_a_keyed_hash_is_stored(store, tmp_path):
    code = store.request_code(STRANGER, "chan", now=T0)
    assert code and len(code) == CODE_LENGTH and set(code) <= set(ALPHABET)
    assert not set(code) & set("0O1IL")
    for f in (tmp_path / "pairing").iterdir():
        assert code not in f.read_text(encoding="utf-8")
    assert (tmp_path / ".pairing_key").exists() and not (tmp_path / "pairing" / ".pairing_key").exists()


def test_approve_then_revoke(store):
    code = store.request_code(STRANGER, "chan", now=T0)
    got = store.approve(code.lower(), now=T0 + timedelta(minutes=1))  # typed in lower case still works
    assert got and got.user_id == STRANGER and store.is_approved(STRANGER)
    assert store.approve(code, now=T0 + timedelta(minutes=2)) is None  # single use
    assert store.revoke(STRANGER) and not store.is_approved(STRANGER)


def test_code_expires_after_15_minutes(store):
    code = store.request_code(STRANGER, now=T0)
    assert store.approve(code, now=T0 + timedelta(minutes=16)) is None
    assert not store.is_approved(STRANGER)


def test_one_code_per_account_per_15_minutes(store):
    assert store.request_code(STRANGER, now=T0)
    assert store.request_code(STRANGER, now=T0 + timedelta(minutes=5)) is None
    assert store.request_code(STRANGER, now=T0 + timedelta(minutes=16))
    assert len(store.list_pending(now=T0 + timedelta(minutes=16))) == 1  # the new code replaced the old one


def test_at_most_two_pending(store):
    assert store.request_code(1, now=T0) and store.request_code(2, now=T0)
    assert store.request_code(3, now=T0) is None


def test_three_wrong_codes_lock_approval_for_30_minutes(store):
    code = store.request_code(STRANGER, now=T0)
    for _ in range(3):
        assert store.approve("WRONGCDE", now=T0) is None
    assert store.locked_until(now=T0) is not None
    t_code_ok = T0 + timedelta(minutes=10)
    assert store.approve(code, now=t_code_ok) is None  # even the right code waits out the lock
    later = T0 + timedelta(minutes=31)
    fresh = store.request_code(STRANGER, now=later)
    assert store.approve(fresh, now=later)


def test_revoke_drops_a_code_still_waiting(store):
    code = store.request_code(STRANGER, now=T0)
    store.revoke(STRANGER)
    assert store.approve(code, now=T0) is None


def test_decline_once_a_day(store):
    assert store.should_decline(STRANGER, now=T0)
    assert not store.should_decline(STRANGER, now=T0 + timedelta(hours=2))
    assert store.should_decline(STRANGER, now=T0 + timedelta(hours=25))


# ---- who is allowed --------------------------------------------------------------------------------------

def test_decide_modes(tmp_path):
    s = settings_for(tmp_path)
    assert decide(s, STRANGER, is_dm=True) == "pair"  # no owner yet: the owner pairs this way
    assert decide(s, STRANGER, is_dm=False) == "ignore"  # never answer a stranger in a server channel
    owner = settings_for(tmp_path, owner=42)
    assert decide(owner, 42, is_dm=True) == "allow"
    assert decide(owner, STRANGER, is_dm=True) == "decline"
    assert decide(settings_for(tmp_path, owner=42, discord_unknown_dm="ignore"), STRANGER, is_dm=True) == "ignore"
    assert decide(settings_for(tmp_path, owner=42, discord_unknown_dm="pair"), STRANGER, is_dm=True) == "pair"


def test_approved_account_is_owner_and_gets_the_dms(tmp_path):
    s = settings_for(tmp_path)
    assert not commands.is_owner(STRANGER, s) and commands.owner_id(s) == 0
    store = PairingStore.for_settings(s)
    store.approve(store.request_code(STRANGER, "me"))
    assert commands.is_owner(STRANGER, s) and commands.owner_id(s) == STRANGER
    assert commands.owner_id(settings_for(tmp_path, owner=42)) == 42  # .env still wins


# ---- the bot -----------------------------------------------------------------------------------------

class Sink:
    def __init__(self):
        self.sent = []

    async def send(self, text=None, **kwargs):
        self.sent.append(text)
        return SimpleNamespace()


class NoModel:
    def complete_json(self, **kwargs):
        raise AssertionError("a stranger's text must never reach the model")


def _msg(content, author_id, guild=None, mentions=()):
    author = Sink()
    author.id, author.bot, author.name = author_id, False, "stranger"
    return SimpleNamespace(author=author, guild=guild, channel=Sink(), content=content, mentions=list(mentions))


def _bot(settings):
    async def build():
        bot = SecretaryBot(settings, NoModel())
        bot._connection.user = SimpleNamespace(id=BOT_ID)
        return bot
    return asyncio.new_event_loop().run_until_complete(build())


def test_stranger_gets_a_code_and_no_data_until_approved(tmp_path):
    s = settings_for(tmp_path)
    bot = _bot(s)
    m = _msg("what's due today", STRANGER)
    asyncio.run(bot.on_message(m))
    (text,) = m.channel.sent
    code = next(w.rstrip(".") for w in text.split() if len(w.rstrip(".")) == CODE_LENGTH and w.rstrip(".").isupper())
    again = _msg("hello?", STRANGER)
    asyncio.run(bot.on_message(again))
    assert again.channel.sent == []  # one code per 15 minutes, nothing else
    assert PairingStore.for_settings(s).approve(code)
    assert commands.is_owner(STRANGER, s)


def test_stranger_in_a_server_channel_is_ignored(tmp_path):
    bot = _bot(settings_for(tmp_path))
    m = _msg(f"<@{BOT_ID}> what's due", STRANGER, guild=object(), mentions=[SimpleNamespace(id=BOT_ID)])
    asyncio.run(bot.on_message(m))
    assert m.channel.sent == [] and m.author.sent == []


def test_stranger_is_declined_once_when_an_owner_exists(tmp_path):
    bot = _bot(settings_for(tmp_path, owner=42))
    first, second = _msg("hi", STRANGER), _msg("hi again", STRANGER)
    asyncio.run(bot.on_message(first))
    asyncio.run(bot.on_message(second))
    assert len(first.channel.sent) == 1 and "only chat with my owner" in first.channel.sent[0]
    assert second.channel.sent == []


# ---- CLI and dashboard -------------------------------------------------------------------------------------

def test_cli_approve_list_revoke(tmp_path):
    from secretary.__main__ import run_pairing

    s = settings_for(tmp_path)
    code = PairingStore.for_settings(s).request_code(STRANGER, "chan")
    lines: list[str] = []
    assert run_pairing(s, "approve", "WRONGCDE", out=lines.append) == 1
    assert run_pairing(s, "approve", code, out=lines.append) == 0
    run_pairing(s, "list", None, out=lines.append)
    assert any(str(STRANGER) in ln for ln in lines) and not any(code in ln for ln in lines[2:])
    assert run_pairing(s, "revoke", str(STRANGER), out=lines.append) == 0
    assert not commands.is_owner(STRANGER, s)


@pytest.mark.raw_client  # checks the cross-site guard: sends the header itself
def test_dashboard_pairing_endpoints(tmp_path):
    from secretary.dashboard.app import create_dashboard_app

    s = settings_for(tmp_path)
    app = create_dashboard_app(s.db_path, settings=s, telemetry_interval=0.05)
    c = TestClient(app, base_url=LOCAL, client=("127.0.0.1", 50000))
    code = PairingStore.for_settings(s).request_code(STRANGER, "chan")
    view = c.get("/api/pairing").json()
    assert [p["name"] for p in view["pending"]] == ["chan"] and code not in json.dumps(view)
    assert c.post("/api/pairing/approve", json={"code": code}).status_code == 403  # no request header: refused
    r = c.post("/api/pairing/approve", json={"code": code}, headers=HDR).json()
    assert r["ok"] and c.get("/api/pairing").json()["approved"][0]["user_id"] == str(STRANGER)
    assert c.post("/api/pairing/revoke", json={"user_id": STRANGER}, headers=HDR).json()["removed"]
    assert not pairing.PairingStore.for_settings(s).is_approved(STRANGER)
