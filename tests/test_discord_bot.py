"""No network: the client is never started and no interaction touches Discord."""
import asyncio
import datetime as dt
from types import SimpleNamespace

import pytest

from helpers import NOW
from secretary.bot import discord_bot
from secretary.bot.discord_bot import COMMAND_NAMES, NOT_AUTHORISED, SecretaryBot, run_bot
from secretary.config import Settings
from secretary.store import repo
from secretary.store.db import connect

OWNER = 4242


class FakeLLM:
    def complete_json(self, **kwargs):  # never called in these tests
        raise AssertionError("LLM must not be called")


class FakeInteraction:
    def __init__(self, user_id):
        self.user = SimpleNamespace(id=user_id)
        self.sent = []       # immediate responses
        self.followups = []  # followup messages
        self.deferred = []   # defer(ephemeral=...) calls
        self.response = SimpleNamespace(send_message=self._send, defer=self._defer)
        self.followup = SimpleNamespace(send=self._followup)

    async def _send(self, content, *, ephemeral=False):
        self.sent.append((content, ephemeral))

    async def _defer(self, *, ephemeral=False):
        self.deferred.append(ephemeral)

    async def _followup(self, content, *, ephemeral=False):
        self.followups.append((content, ephemeral))


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "t.db", data_label="simulated",
                    discord_owner_id=OWNER)


@pytest.fixture
def bot(settings):
    return SecretaryBot(settings, FakeLLM(), now_fn=lambda: NOW)


def test_command_tree_has_all_registered_commands(bot):
    assert {c.name for c in bot.tree.get_commands()} == set(COMMAND_NAMES)
    assert len(COMMAND_NAMES) == 18


def test_commands_allowed_in_dms_and_installable_by_users(bot):
    for c in bot.tree.get_commands():
        assert c.allowed_contexts.dm_channel and c.allowed_contexts.guild
        assert c.allowed_installs.user


def test_intents_have_nothing_privileged(bot):
    assert not (bot.intents.members or bot.intents.message_content or bot.intents.presences)


def test_loops_configured(bot, settings):
    assert bot.collect_loop.minutes == settings.collect_interval_min
    assert bot.digest_loop.minutes == 1  # reads the stored routine every minute


def test_non_owner_rejected_and_nothing_runs(bot, settings, monkeypatch, caplog):
    called = []
    monkeypatch.setattr(discord_bot.commands, "cmd_pause", lambda *a, **k: called.append("pause"))
    monkeypatch.setattr(discord_bot, "connect", lambda *a, **k: called.append("connect"))
    inter = FakeInteraction(999)
    with caplog.at_level("WARNING", logger="secretary.bot"):
        asyncio.run(bot.tree.get_command("pause").callback(inter))
    assert inter.sent == [(NOT_AUTHORISED, True)]
    assert inter.deferred == [] and inter.followups == []
    assert called == []
    assert "999" in caplog.text


def test_unset_owner_means_nobody_is_authorised(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "t.db", discord_owner_id=0)
    b = SecretaryBot(s, FakeLLM(), now_fn=lambda: NOW)
    inter = FakeInteraction(0)
    asyncio.run(b.tree.get_command("status").callback(inter))
    assert inter.sent == [(NOT_AUTHORISED, True)]


def test_owner_gets_command_text_ephemeral(bot, settings):
    inter = FakeInteraction(OWNER)
    asyncio.run(bot.tree.get_command("pause").callback(inter))
    assert inter.deferred == [True] and inter.sent == []
    text, ephemeral = inter.followups[0]
    assert "Paused" in text and ephemeral is True
    conn = connect(settings.db_path)
    try:
        assert repo.is_paused(conn)
    finally:
        conn.close()


def test_owner_done_with_argument(bot):
    inter = FakeInteraction(OWNER)
    asyncio.run(bot.tree.get_command("done").callback(inter, item_id=123))
    assert inter.followups == [("No active item #123.", True)]


def test_owner_status_and_digest(bot):
    for name in ("status", "digest", "today", "week"):
        inter = FakeInteraction(OWNER)
        asyncio.run(bot.tree.get_command(name).callback(inter))
        assert inter.deferred == [True]
        assert inter.followups and inter.followups[0][1] is True


def test_run_bot_refuses_empty_token(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "t.db", discord_bot_token="")
    with pytest.raises(RuntimeError, match="DISCORD_BOT_TOKEN"):
        run_bot(s)


def _bot_with_urgent_item(settings, monkeypatch):
    from helpers import make_adder
    monkeypatch.setattr(discord_bot, "collect_all", lambda *a, **k: {})
    conn = connect(settings.db_path)
    try:
        make_adder(conn)(title="Lab report", due=NOW + dt.timedelta(hours=20))
    finally:
        conn.close()
    return SecretaryBot(settings, FakeLLM(), now_fn=lambda: NOW)


def _unalerted(settings):
    conn = connect(settings.db_path)
    try:
        return len(repo.urgent_unalerted(conn, now=NOW, within=dt.timedelta(hours=48)))
    finally:
        conn.close()


def test_collect_tick_dms_then_marks_alerted(settings, monkeypatch):
    bot = _bot_with_urgent_item(settings, monkeypatch)
    sent = []

    async def dm(text, view=None):
        sent.append(text)

    bot._dm_owner = dm
    asyncio.run(bot._collect_tick())
    assert len(sent) == 1 and "Lab report" in sent[0]
    assert _unalerted(settings) == 0


def test_collect_tick_leaves_unalerted_when_send_fails(settings, monkeypatch):
    bot = _bot_with_urgent_item(settings, monkeypatch)

    async def dm(text, view=None):
        raise RuntimeError("discord down")

    bot._dm_owner = dm
    with pytest.raises(RuntimeError):
        asyncio.run(bot._collect_tick())
    assert _unalerted(settings) == 1


def test_collect_tick_sends_nothing_and_marks_nothing_while_paused(settings, monkeypatch):
    bot = _bot_with_urgent_item(settings, monkeypatch)
    conn = connect(settings.db_path)
    try:
        repo.set_paused(conn, True)
    finally:
        conn.close()
    sent = []

    async def dm(text, view=None):
        sent.append(text)

    bot._dm_owner = dm
    asyncio.run(bot._collect_tick())
    assert sent == []
    assert _unalerted(settings) == 1


def test_collect_tick_delivers_every_urgent_item_in_order_and_marks_per_message(settings, monkeypatch):
    from helpers import make_adder
    monkeypatch.setattr(discord_bot, "collect_all", lambda *a, **k: {})
    conn = connect(settings.db_path)
    try:
        add = make_adder(conn)
        for n in range(40):
            add(title=f"Deadline {n:02d} " + "x" * 60, due=NOW + dt.timedelta(hours=1 + n))
    finally:
        conn.close()
    bot = SecretaryBot(settings, FakeLLM(), now_fn=lambda: NOW)
    sent = []

    async def dm(text, view=None):
        assert len(text) <= 2000
        sent.append(text)

    bot._dm_owner = dm
    asyncio.run(bot._collect_tick())
    assert len(sent) > 1
    joined = "\n".join(sent)
    for n in range(40):
        assert f"Deadline {n:02d}" in joined
    assert _unalerted(settings) == 0


def test_collect_tick_marks_only_sent_chunks_when_a_later_send_fails(settings, monkeypatch):
    from helpers import make_adder
    monkeypatch.setattr(discord_bot, "collect_all", lambda *a, **k: {})
    conn = connect(settings.db_path)
    try:
        add = make_adder(conn)
        for n in range(40):
            add(title=f"Deadline {n:02d} " + "x" * 60, due=NOW + dt.timedelta(hours=1 + n))
    finally:
        conn.close()
    bot = SecretaryBot(settings, FakeLLM(), now_fn=lambda: NOW)
    calls = []

    async def dm(text, view=None):
        calls.append(text)
        if len(calls) == 2:
            raise RuntimeError("discord down")

    bot._dm_owner = dm
    with pytest.raises(RuntimeError):
        asyncio.run(bot._collect_tick())
    remaining = _unalerted(settings)
    assert 0 < remaining < 40


def test_command_error_replies_generic_message_and_logs_only_exception_type(bot, monkeypatch, caplog):
    def boom(*a, **k):
        raise ValueError("secret email body leaked")

    monkeypatch.setattr(discord_bot.commands, "cmd_status", boom)
    inter = FakeInteraction(OWNER)
    with caplog.at_level("INFO", logger="secretary.bot"):
        asyncio.run(bot.tree.get_command("status").callback(inter))
    assert inter.deferred == [True]
    assert inter.followups == [("Something went wrong; check the console.", True)]
    assert "ValueError" in caplog.text
    assert "secret email body" not in caplog.text
