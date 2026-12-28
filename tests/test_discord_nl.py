"""Part B of docs/NATURAL_LANGUAGE_SPEC.md: plain-words chat in Discord. No network, no Discord."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from helpers import NOW, make_adder
from secretary.bot import natural
from secretary.bot.discord_bot import SecretaryBot
from secretary.config import Settings
from secretary.store.db import connect

OWNER = 4242
BOT_ID = 999


class FakeLLM:
    def complete_json(self, **kwargs):
        raise RuntimeError("no model in tests")  # the service falls back to the keyword router


class Sink:
    """Stands in for a DM channel or a user: records what was sent."""

    def __init__(self):
        self.sent = []

    async def send(self, text=None, **kwargs):
        self.sent.append((text, kwargs))
        return SimpleNamespace(edit=self._noop)

    async def _noop(self, **kw):
        return None

    def typing(self):
        sink = self

        class Ctx:
            async def __aenter__(self):
                return sink

            async def __aexit__(self, *a):
                return False

        return Ctx()


def make_message(content, *, author_id=OWNER, bot=False, guild=None, mentions=()):
    author = Sink()
    author.id, author.bot = author_id, bot
    return SimpleNamespace(author=author, guild=guild, channel=Sink(), content=content, mentions=list(mentions))


class FakeInteraction:
    def __init__(self, user_id=OWNER):
        self.user = SimpleNamespace(id=user_id)
        self.responses, self.followups, self.edits = [], [], []
        self.response = SimpleNamespace(send_message=self._send, edit_message=self._edit)
        self.followup = SimpleNamespace(send=self._follow)

    async def _send(self, content=None, **kw):
        self.responses.append(content)

    async def _edit(self, **kw):
        self.edits.append(kw)

    async def _follow(self, content=None, **kw):
        self.followups.append((content, kw))


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "t.db", data_label="simulated",
                    discord_owner_id=OWNER)


@pytest.fixture
def item_id(settings):
    conn = connect(settings.db_path)
    iid = make_adder(conn)(title="Lab report", course="ABCT2326",
                           due=datetime.now(settings.tz) + timedelta(days=2))
    conn.close()
    return iid


def make_bot(settings):
    async def build():
        bot = SecretaryBot(settings, FakeLLM(), now_fn=lambda: NOW)
        bot._connection.user = SimpleNamespace(id=BOT_ID)
        return bot
    return asyncio.new_event_loop().run_until_complete(build())


def test_intents_stay_unprivileged(settings):
    bot = make_bot(settings)
    assert bot.intents.dm_messages and bot.intents.guild_messages
    assert not bot.intents.message_content and not bot.intents.members and not bot.intents.presences


def test_bot_never_imports_the_sender():
    import secretary.bot.natural as n
    import secretary.bot.discord_bot as d
    for mod in (n, d):
        assert "send_mail" not in open(mod.__file__, encoding="utf-8").read()


def test_ignored_messages(settings, item_id):
    bot = make_bot(settings)

    async def go():
        stranger = make_message("what's due today", author_id=1)
        guild_plain = make_message("what's due today", guild=object())
        from_bot = make_message("what's due today", bot=True)
        from_self = make_message("what's due today", author_id=BOT_ID)
        empty = make_message("   ")
        for m in (guild_plain, from_bot, from_self, empty):
            await bot.on_message(m)
            assert m.channel.sent == [] and m.author.sent == []
        # a stranger's DM gets one decline from DM pairing, never data
        await bot.on_message(stranger)
        assert [t for t, _ in stranger.channel.sent] == ["Sorry, I only chat with my owner."]

    asyncio.run(go())


def test_owner_dm_gets_a_reply(settings, item_id):
    bot = make_bot(settings)
    m = make_message("what's due this week")
    asyncio.run(bot.on_message(m))
    assert len(m.channel.sent) == 1
    assert "Lab report" in m.channel.sent[0][0]
    assert m.channel.sent[0][1].get("view") is not None  # Done / Calendar / Snooze buttons


def test_guild_mention_is_answered_in_dm_not_in_channel(settings, item_id):
    bot = make_bot(settings)
    m = make_message(f"<@{BOT_ID}> what's due this week", guild=object(), mentions=[SimpleNamespace(id=BOT_ID)])
    asyncio.run(bot.on_message(m))
    assert "Lab report" in m.author.sent[0][0]
    assert all("Lab report" not in (t or "") for t, _ in m.channel.sent)


def test_rate_limit(settings):
    bot = make_bot(settings)

    async def go():
        msgs = [make_message("status") for _ in range(12)]
        for m in msgs:
            await bot.on_message(m)
        return msgs

    msgs = asyncio.run(go())
    assert all(len(m.channel.sent) == 1 for m in msgs[:10])
    assert "Too many" in msgs[10].channel.sent[0][0] and msgs[11].channel.sent == []


def test_input_is_capped(settings):
    bot = make_bot(settings)
    seen = []

    async def fake_respond(text):
        seen.append(text)
        return natural.Reply("ok")

    bot.natural.respond = fake_respond
    asyncio.run(bot.on_message(make_message("a" * 5000)))
    assert len(seen[0]) == natural.MAX_INPUT_CHARS


def test_t2_waits_for_approve_and_replay_is_refused(settings, item_id, monkeypatch):
    bot = make_bot(settings)
    calls = []
    real = bot.chat.execute_approved_t2

    async def counting(*a):
        calls.append(a[0])
        return await real(*a)

    monkeypatch.setattr(bot.chat, "execute_approved_t2", counting)

    async def go():
        m = make_message(f"add #{item_id} to my calendar")
        await bot.on_message(m)
        text, kw = m.channel.sent[0]
        assert "calendar file" in text.lower() and calls == []  # staged, not executed
        view = kw["view"]
        first = FakeInteraction()
        await view.on_approve(first)
        assert calls == ["export_calendar"]
        assert first.followups[0][1].get("file") is not None  # the .ics
        second = FakeInteraction()
        await view.on_approve(second)
        assert calls == ["export_calendar"]  # single use
        assert "Not done" in second.followups[0][0]

    asyncio.run(go())


def test_cancel_disables_and_blocks_approve(settings, item_id, monkeypatch):
    bot = make_bot(settings)
    monkeypatch.setattr(bot.chat, "execute_approved_t2", lambda *a: pytest.fail("must not run"))

    async def go():
        m = make_message(f"add #{item_id} to my calendar")
        await bot.on_message(m)
        view = m.channel.sent[0][1]["view"]
        await view.on_cancel(FakeInteraction())
        assert all(c.disabled for c in view.children)
        late = FakeInteraction()
        await view.on_approve(late)
        assert late.responses and "cancelled" in late.responses[0]

    asyncio.run(go())


def test_non_owner_cannot_tap_approve(settings, item_id):
    bot = make_bot(settings)

    async def go():
        m = make_message(f"add #{item_id} to my calendar")
        await bot.on_message(m)
        view = m.channel.sent[0][1]["view"]
        other = FakeInteraction(user_id=7)
        assert await view.interaction_check(other) is False
        assert await view.interaction_check(FakeInteraction()) is True

    asyncio.run(go())


def test_send_email_is_redirected_and_never_sent(settings, item_id, monkeypatch):
    import secretary.chat.service as service
    monkeypatch.setattr(service, "AutoOutlookClient", lambda *a, **k: pytest.fail("mail client touched"))
    bot = make_bot(settings)

    async def boom(*a, **k):
        pytest.fail("send was prepared")

    monkeypatch.setattr(bot.chat, "prepare_send_email", boom)
    m = make_message(f"email prof@polyu.edu.hk about #{item_id}: can I have an extension?")
    asyncio.run(bot.on_message(m))
    text, kw = m.channel.sent[0]
    assert "desktop app" in text and "draft" in text and "view" not in kw


def test_t3_is_refused(settings):
    bot = make_bot(settings)
    m = make_message("log in to Canvas with my password")
    asyncio.run(bot.on_message(m))
    assert m.channel.sent[0][0].startswith("Blocked (credential_login)")


def test_he_is_led_to_a_step_only_he_may_take(settings, monkeypatch):
    from secretary.chat.agui_stream import IntentExecutionResult

    bot = make_bot(settings)
    asked = []

    async def run(text, _run_id, *, via="", **_k):
        asked.append((text, via))
        return IntentExecutionResult('Your turn: press "Pay now".', "render_plan_progress", {"steps": []})

    monkeypatch.setattr(type(bot.natural.chat), "run_agent_loop_for_chat", lambda _self, *a, **k: run(*a, **k))
    m = make_message("pay my hall fee")
    asyncio.run(bot.on_message(m))
    assert asked == [("pay my hall fee", "discord")] and "Your turn" in m.channel.sent[0][0]


def test_pause_by_words(settings):
    bot = make_bot(settings)
    m = make_message("pause")
    asyncio.run(bot.on_message(m))
    conn = connect(settings.db_path)
    from secretary.store import repo
    assert repo.is_paused(conn)
    conn.close()


def test_mail_titles_cannot_become_links_or_pings():
    hostile = "Marked [Confirm your login](http://evil.example) done @everyone"
    out = natural.defang(hostile)
    assert "](" not in out and "@everyone" not in out
    assert "**bold** stays" == natural.defang("**bold** stays")


def test_drafts_stay_byte_exact_for_copying():
    draft = "```\nTo: tutor@polyu.edu.hk\n[see](notes)\n```"
    assert natural.outcome_reply({"ok": True, "draft": draft}).text == draft
    assert "](" not in natural.outcome_reply({"ok": True, "message": "[x](http://e.x)"}).text
