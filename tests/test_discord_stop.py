"""Stopping a running task from Discord: a bare "stop" reaches the task while it runs."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from helpers import NOW
from test_discord_nl import make_bot, make_message
from test_discord_nl import settings  # noqa: F401 - fixture

from secretary.agent_loop.runner import OWNER_STOP, run_agent_loop
from secretary.agent_loop.schemas import PlannerCall
from secretary.agent_loop.tools import ToolContext
from secretary.bot import natural
from secretary.chat.portal_answers import _portal_reply


@pytest.mark.parametrize("text", ["stop", "Stop!", "STOP IT.", "cancel", "停", "停止。", "取消", " please  stop "])
def test_stop_words(text):
    assert natural.is_stop_word(text)


@pytest.mark.parametrize("text", ["stop reminding me about the quiz", "cancel sign in", "where is the bus stop",
                                  "停課未", "", "don't stop"])
def test_other_messages_are_not_a_stop(text):
    assert not natural.is_stop_word(text)


def _slow_bot(settings):  # noqa: F811
    """A bot whose reply runs until its stop flag is set, like a loop that checks between steps."""
    bot, seen = make_bot(settings), []

    async def slow(text):
        seen.append(text)
        token = OWNER_STOP.get()
        for _ in range(500):
            if token.is_cancelled():
                return natural.Reply("Stopped as requested. Found so far: one page.")
            await asyncio.sleep(0.01)
        return natural.Reply("never stopped")

    bot.natural._respond = slow
    return bot, seen


@pytest.mark.parametrize("word,said", [("stop", "Stopping."), ("停", "停緊。")])
def test_stop_reaches_the_running_task(settings, word, said):  # noqa: F811
    bot, seen = _slow_bot(settings)
    task_msg, stop_msg = make_message("check my Canvas for the lab"), make_message(word)

    async def go():
        running = asyncio.create_task(bot.on_message(task_msg))
        while not bot.natural._running:
            await asyncio.sleep(0.005)
        await bot.on_message(stop_msg)
        await running

    asyncio.run(go())
    assert seen == ["check my Canvas for the lab"]  # the stop word was never sent to the model as a request
    assert stop_msg.channel.sent[0][0].startswith(said)
    assert task_msg.channel.sent[0][0].startswith("Stopped as requested.")
    assert not bot.natural._running


def test_stop_works_past_the_rate_limit(settings):  # noqa: F811
    bot, _ = _slow_bot(settings)
    bot._rate.limit = 1
    task_msg, stop_msg = make_message("check my Canvas"), make_message("stop")

    async def go():
        running = asyncio.create_task(bot.on_message(task_msg))
        while not bot.natural._running:
            await asyncio.sleep(0.005)
        await bot.on_message(stop_msg)
        await running

    asyncio.run(go())
    assert stop_msg.channel.sent[0][0].startswith("Stopping.")


def test_a_stranger_cannot_stop_a_task(settings):  # noqa: F811
    bot, _ = _slow_bot(settings)
    task_msg, stranger = make_message("check my Canvas"), make_message("stop", author_id=1)

    async def go():
        running = asyncio.create_task(bot.on_message(task_msg))
        while not bot.natural._running:
            await asyncio.sleep(0.005)
        await bot.on_message(stranger)
        assert not any(t.is_cancelled() for t in bot.natural._running)
        await bot.on_message(make_message("stop"))
        await running

    asyncio.run(go())


def test_stop_with_nothing_running_is_an_ordinary_message(settings):  # noqa: F811
    bot, seen = make_bot(settings), []

    async def answer(text):
        seen.append(text)
        return natural.Reply("ok")

    bot.natural._respond = answer
    msg = make_message("stop")
    asyncio.run(bot.on_message(msg))
    assert seen == ["stop"] and msg.channel.sent[0][0] == "ok"


def test_any_loop_started_by_the_reply_sees_the_stop(settings):  # noqa: F811
    """A school-site run gets no token of its own: the flag set around the reply still stops it, also in a thread."""
    handler, steps = make_bot(settings).natural, []

    def planner(messages, step):
        steps.append(step)
        handler.stop_running()  # the owner says stop while the first step is being chosen
        return PlannerCall(tool="tell_user", args={"message": f"step {step}"}, reason="x"), None

    ctx = ToolContext(db_path=settings.db_path, settings=settings, llm=None, now_fn=lambda: NOW,
                      owner_request="look at my lab page")

    async def go():
        with handler.stoppable():
            return await asyncio.to_thread(
                run_agent_loop, "look at my lab page", ctx,
                planner=planner)

    res = asyncio.run(go())
    assert res.status == "cancelled" and len(steps) == 1
    assert OWNER_STOP.get() is None


def test_a_stopped_site_run_says_it_was_stopped():
    res = SimpleNamespace(status="stuck", reason="cancelled", steps=[], extracted={}, answer="", suspicious=0)
    assert _portal_reply(res, zh=False, card=False) == "Stopped as you asked."
    assert _portal_reply(res, zh=True, card=False) == "已按你要求停止。"
