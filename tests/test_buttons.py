"""Done / Calendar / Not relevant buttons and the sender memory behind 'Not relevant'."""
import asyncio
import datetime as dt
import re
from types import SimpleNamespace

import pytest

from helpers import NOW, make_adder
from secretary.bot import commands
from secretary.bot.buttons import ItemButton, item_view
from secretary.bot.discord_bot import NOT_AUTHORISED, SecretaryBot
from secretary.collectors.base import FetchedPage
from secretary.config import Settings
from secretary.pipeline.collect import ingest
from secretary.pipeline.extract import ExtractedItem, ExtractResult
from secretary.store import repo
from secretary.store.db import connect

OWNER = 4242


class NoLLM:
    def complete_json(self, **kw):
        raise AssertionError("no LLM in these tests")


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "b.db", data_label="simulated", discord_owner_id=OWNER)


def interaction(user_id, bot):
    sent, follow = [], []

    async def send_message(content, *, ephemeral=False):
        sent.append(content)

    async def defer(*, ephemeral=False):
        pass

    async def followup(content, *, ephemeral=False, file=None):
        follow.append((content, file))

    return SimpleNamespace(user=SimpleNamespace(id=user_id), client=bot,
                           response=SimpleNamespace(send_message=send_message, defer=defer),
                           followup=SimpleNamespace(send=followup)), sent, follow


def test_buttons_carry_action_and_item_in_a_persistent_id():
    view = item_view([7, 8])
    ids = [c.custom_id for c in view.children]
    assert ids == ["sec:done:7", "sec:cal:7", "sec:zz:7", "sec:hide:7",
                   "sec:done:8", "sec:cal:8", "sec:zz:8", "sec:hide:8"]
    assert view.timeout is None
    assert re.fullmatch(ItemButton.__discord_ui_compiled_template__, "sec:cal:12")
    assert not re.fullmatch(ItemButton.__discord_ui_compiled_template__, "sec:send:12")
    assert len(item_view(list(range(9))).children) == 20  # 5 rows at most
    assert item_view([]) is None


def test_non_owner_tap_does_nothing(settings):
    bot = SecretaryBot(settings, NoLLM(), now_fn=lambda: NOW)
    conn = connect(settings.db_path)
    item_id = make_adder(conn)(title="Quiz", due=NOW + dt.timedelta(hours=10))
    conn.close()
    inter, sent, follow = interaction(999, bot)
    asyncio.run(ItemButton("done", item_id).callback(inter))
    assert sent == [NOT_AUTHORISED] and follow == []
    conn = connect(settings.db_path)
    assert conn.execute("SELECT status FROM item WHERE id = ?", (item_id,)).fetchone()[0] == "active"
    conn.close()


def test_calendar_tap_sends_an_ics_file_and_records_an_approved_action(settings):
    bot = SecretaryBot(settings, NoLLM(), now_fn=lambda: NOW)
    conn = connect(settings.db_path)
    item_id = make_adder(conn)(title="Essay\nX-EVIL:1", due=NOW + dt.timedelta(days=3), time_known=False)
    conn.close()
    inter, sent, follow = interaction(OWNER, bot)
    asyncio.run(ItemButton("cal", item_id).callback(inter))
    ((text, file),) = follow
    assert "all-day" in text and file.filename == f"item-{item_id}.ics"
    ics = file.fp.read().decode()
    assert "DTSTART;VALUE=DATE:" in ics and "\nX-EVIL" not in ics  # no invented time, no injected field
    conn = connect(settings.db_path)
    (action,) = repo.list_actions(conn)
    assert action["kind"] == "export_ics" and action["decision"] == "approved"
    conn.close()


def test_calendar_refuses_suspicious_and_undated_items(conn, add_item):
    bad = add_item(title="Register me now", due=NOW + dt.timedelta(days=1), suspicious=True)
    undated = add_item(title="News", type_="announcement", due=None)
    assert "suspicious" in commands.cmd_add_to_calendar(conn, bad, now=NOW)[0]
    assert commands.cmd_add_to_calendar(conn, undated, now=NOW)[1] is None


class TalkLLM:
    def complete_json(self, *, user, **kw):
        m = re.search(r"Talk (\d+)", user)
        return ExtractResult(items=[ExtractedItem(type="event", title=m.group(0), course=None, due_at="2026-11-25",
                                                  weight=None, evidence_quote=m.group(0), suspicious=False)])


def _talk(n, sender="Careers Office <careers@polyu.edu.hk>", extra=""):
    return FetchedPage(kind="outlook", source_name=f"outlook:{sender}", external_id=f"t{n}",
                       title=f"Talk {n}{extra}", body_text=f"Talk {n} on Wed.", url=None, received=NOW)


def _item_ids(conn):
    return [r[0] for r in conn.execute("SELECT id FROM item WHERE status = 'active' ORDER BY id")]


def test_three_not_relevant_taps_mute_a_sender_but_keep_words_still_win(conn, settings):
    ingest(conn, TalkLLM(), settings, [_talk(1), _talk(2), _talk(3)], now=NOW)
    replies = [commands.cmd_not_relevant(conn, i, now=NOW) for i in _item_ids(conn)]
    assert "1 of 3" in replies[0] and "will now be skipped" in replies[2]
    stats = ingest(conn, TalkLLM(), settings, [_talk(4), _talk(5, extra=" on robotics")], now=NOW)
    assert stats["filtered"] == 2
    assert "this sender" in commands.cmd_skipped(conn, settings, now=NOW)
    commands.cmd_interests(conn, now=NOW, keep="robotics")  # a keep word lets that one through again
    assert ingest(conn, TalkLLM(), settings, [], now=NOW)["extracted"] == 1


def test_a_kept_item_stops_the_sender_ever_being_muted(conn, settings):
    ingest(conn, TalkLLM(), settings, [_talk(1), _talk(2), _talk(3), _talk(4)], now=NOW)
    first, *rest = _item_ids(conn)
    commands.cmd_done(conn, first, now=NOW)  # done = it was useful
    for i in rest:
        commands.cmd_not_relevant(conn, i, now=NOW)
    assert ingest(conn, TalkLLM(), settings, [_talk(9)], now=NOW)["filtered"] == 0


def test_course_pages_are_never_muted(conn, settings, add_item):
    item_id = add_item(title="Lab notes", due=NOW + dt.timedelta(days=1))  # source kind 'ics'
    assert commands.cmd_not_relevant(conn, item_id, now=NOW) == f"Hidden #{item_id}."
    assert conn.execute("SELECT COUNT(*) FROM sender_feedback").fetchone()[0] == 0


def test_alerts_are_sent_with_buttons(settings, monkeypatch):
    from secretary.bot import discord_bot
    monkeypatch.setattr(discord_bot, "collect_all", lambda *a, **k: {})
    conn = connect(settings.db_path)
    item_id = make_adder(conn)(title="Lab report", due=NOW + dt.timedelta(hours=20))
    conn.close()
    bot = SecretaryBot(settings, NoLLM(), now_fn=lambda: NOW)
    sent = []

    async def dm(text, view=None):
        sent.append((text, view))

    bot._dm_owner = dm
    asyncio.run(bot._collect_tick())
    ((text, view),) = sent
    assert "Lab report" in text
    assert [c.custom_id for c in view.children] == [f"sec:done:{item_id}", f"sec:cal:{item_id}", f"sec:zz:{item_id}",
                                                     f"sec:hide:{item_id}"]


# ---------- snooze and drafts ----------

def test_snooze_holds_the_urgent_alert_then_re_arms_it(conn):
    from secretary.bot import commands
    add = make_adder(conn)
    item_id = add(title="Quiz", due=NOW + dt.timedelta(hours=40))
    repo.mark_alerted(conn, [item_id], now=NOW)
    reply = commands.cmd_snooze(conn, item_id, now=NOW, tz=NOW.tzinfo, hours=12)
    assert "snoozed until Wed 18 Nov 21:00" in reply
    within = dt.timedelta(hours=48)
    assert repo.urgent_unalerted(conn, now=NOW + dt.timedelta(hours=11), within=within) == []
    (row,) = repo.urgent_unalerted(conn, now=NOW + dt.timedelta(hours=12), within=within)
    assert row["id"] == item_id  # alerts again after the snooze
    assert "due before then" in commands.cmd_snooze(conn, item_id, now=NOW, tz=NOW.tzinfo, hours=48)
    assert commands.cmd_snooze(conn, 999, now=NOW, tz=NOW.tzinfo) == "No open item #999."


def test_snooze_hours_are_bounded(conn):
    from secretary.bot import commands
    item_id = make_adder(conn)(title="Essay", due=NOW + dt.timedelta(days=30))
    assert "Wed 02 Dec" in commands.cmd_snooze(conn, item_id, now=NOW, tz=NOW.tzinfo, hours=10_000)


def test_draft_is_text_only_recorded_and_never_for_suspicious_items(conn):
    from secretary.bot import commands
    add = make_adder(conn)
    item_id = add(title="Lab report", course="ABCT2326", due=NOW + dt.timedelta(days=2))
    repo.set_profile(conn, {"name": "Test Student"})
    reply = commands.cmd_draft(conn, item_id, now=NOW, tz=NOW.tzinfo)
    assert "Not sent" in reply and "[ABCT2326] Question about Lab report" in reply
    assert "Test Student" in reply and "Fri 20 Nov" in reply
    (action,) = conn.execute("SELECT kind, decision FROM action").fetchall()
    assert tuple(action) == ("draft_email", "approved")
    bad = add(title="Pay now", due=NOW + dt.timedelta(days=1), suspicious=True)
    assert "suspicious" in commands.cmd_draft(conn, bad, now=NOW, tz=NOW.tzinfo)


def test_a_quote_cannot_break_out_of_the_draft_code_block(conn):
    from secretary.bot import commands
    source_id = repo.upsert_source(conn, "outlook", "outlook:staff@polyu.edu.hk")
    raw_id, _ = repo.insert_raw_item(conn, source_id=source_id, external_id="x", title="t", body_text="",
                                     url=None, fetched_at=NOW, label="simulated")
    from secretary.domain import ItemRow
    item_id = repo.insert_item(conn, raw_id, ItemRow(type="deadline", title="Form", due_at=NOW,
                                                     evidence_quote="```\n@everyone"), now=NOW)
    reply = commands.cmd_draft(conn, item_id, now=NOW, tz=NOW.tzinfo)
    assert reply.count("```") == 2 and "To: staff@polyu.edu.hk" in reply
