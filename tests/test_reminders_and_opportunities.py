"""When to be reminded of a calendar event or a found item, and each opportunity shown once. No model, made-up data."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from secretary import undo
from secretary.chat import calendar_chat, remind_chat
from secretary.config import Settings
from secretary.domain import ItemRow, Opportunity
from secretary.pipeline import calendar_book, item_care, open_opportunities, proactive, reminders
from secretary.store import repo
from secretary.store.db import connect

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=HK)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "s.db")
    yield c
    c.close()


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "s.db", tz="Asia/Hong_Kong")


def _event(conn, title="Dentist", at=NOW + timedelta(days=2, hours=3), *, all_day=False, repeat="", source=None):
    eid = calendar_book.add_event(conn, calendar_book.check_fields(title=title, start=at, end=None, all_day=all_day, repeat=repeat), now=NOW)
    if source:
        conn.execute("UPDATE calendar_event SET source_id = ?, uid = 'u1', edited = 0 WHERE id = ?", (source, eid))
        conn.commit()
    return eid


def _item(conn, title, *, days=5, hour=0, kind="outlook", type="deadline", raw=None, quote="q", created=NOW, n=[0]):
    n[0] += 1
    raw = raw or repo.insert_raw_item(conn, source_id=repo.upsert_source(conn, kind, f"{kind}:Office"), external_id=f"m{n[0]}", title=title,
                                      body_text=f"text {n[0]}", url=None, fetched_at=created, label="simulated")[0]
    due = None if days is None else (NOW + timedelta(days=days)).replace(hour=hour)
    return repo.insert_item(conn, raw, ItemRow(type=type, title=title, evidence_quote=quote, due_at=due, time_known=bool(hour)), now=created)


def _opp(conn, name, *, status="new", **item):
    iid = _item(conn, name, type="opportunity", **item)
    due = conn.execute("SELECT due_at FROM item WHERE id = ?", (iid,)).fetchone()[0]
    repo.insert_opportunity(conn, Opportunity(item_id=iid, name=name, organiser="Office", deadline=datetime.fromisoformat(due) if due else None))
    oid = conn.execute("SELECT MAX(id) FROM opportunity").fetchone()[0]
    if status != "new":
        repo.update_opportunity_status(conn, oid, status)
    return iid, oid


def _said(conn, settings, at):
    return [m.plain_text for m in proactive.event_reminders(conn, settings, now=at)]


# ---------------------------------------------------------------- reminders

def test_an_event_reminds_when_the_owner_chose(conn, settings):
    at = NOW + timedelta(days=2, hours=3)
    eid = _event(conn, at=at)
    assert _said(conn, settings, at - timedelta(minutes=20)) == ["15:00 Dentist"]  # the usual half hour
    calendar_book.apply_change(conn, "remind", event_id=eid, remind=1440, now=NOW, tz=HK)
    assert _said(conn, settings, at - timedelta(days=1, minutes=5)) == []
    assert _said(conn, settings, at - timedelta(hours=23)) == ["Wed 9 Dec 15:00 Dentist"]
    calendar_book.apply_change(conn, "remind", event_id=eid, remind=-1, now=NOW, tz=HK)
    assert _said(conn, settings, at - timedelta(minutes=20)) == []


def test_a_reminder_comes_once_and_again_after_another_choice(conn, settings):
    at = NOW + timedelta(hours=2)
    eid = _event(conn, at=at)
    calendar_book.apply_change(conn, "remind", event_id=eid, remind=120, now=NOW, tz=HK)
    first = proactive.event_reminders(conn, settings, now=NOW)
    proactive.record_sent(conn, key=first[0].key, kind="event", now=NOW)
    assert _said(conn, settings, NOW + timedelta(minutes=1)) == []
    calendar_book.apply_change(conn, "remind", event_id=eid, remind=60, now=NOW, tz=HK)
    assert _said(conn, settings, at - timedelta(minutes=50)) == ["14:00 Dentist"]


def test_an_all_day_event_counts_from_nine(conn, settings):
    eid = _event(conn, "Mum's birthday", NOW + timedelta(days=1), all_day=True)
    nine = datetime(2026, 12, 8, 9, 0, tzinfo=HK)
    assert _said(conn, settings, nine) == []
    calendar_book.apply_change(conn, "remind", event_id=eid, remind=0, now=NOW, tz=HK)
    assert _said(conn, settings, nine - timedelta(minutes=5)) == [] and _said(conn, settings, nine) == ["Today Mum's birthday"]


def test_an_event_of_another_calendar_reminds_only_when_asked_and_stays_up_to_date(conn, settings):
    at = NOW + timedelta(hours=5)
    eid = _event(conn, "Flight", at, source=calendar_book.add_source(conn, name="Work", kind="link", now=NOW))
    assert _said(conn, settings, at - timedelta(minutes=10)) == []
    ev = calendar_book.get(conn, eid)
    same = calendar_book.check_fields(title="Flight", start=at, end=at + timedelta(hours=1))
    calendar_book.apply_change(conn, "move", event_id=eid, fields=same, remind=60, now=NOW, tz=HK)  # the form, only the reminder touched
    assert _said(conn, settings, at - timedelta(minutes=50)) == ["17:00 Flight"]
    after = calendar_book.get(conn, eid)
    assert not after["edited"] and after["start_at"] == ev["start_at"]


def test_a_repeating_event_reminds_every_time(conn, settings):
    at = NOW + timedelta(hours=1)
    eid = _event(conn, "Gym", at, repeat="weekly")
    calendar_book.apply_change(conn, "remind", event_id=eid, remind=60, now=NOW, tz=HK)
    for week in (0, 1, 2):
        assert _said(conn, settings, NOW + timedelta(weeks=week, minutes=1)) == ["13:00 Gym"]


def test_undo_brings_the_old_reminder_back(conn):
    eid, iid = _event(conn), _item(conn, "Essay", hour=18)
    calendar_book.apply_change(conn, "remind", event_id=eid, remind=60, now=NOW, tz=HK)
    uid = conn.execute("SELECT MAX(id) FROM undo_entry").fetchone()[0]
    assert undo.execute(conn, uid, now=NOW)["ok"] and calendar_book.get(conn, eid)["remind_min"] is None
    uid = reminders.set_item(conn, iid, 1440, now=NOW)
    assert reminders.of_item(conn, iid) == 1440
    assert undo.execute(conn, uid, now=NOW)["ok"] and reminders.of_item(conn, iid) == -1


def test_a_found_item_reminds_too_and_not_once_it_is_gone(conn, settings):
    iid = _item(conn, "Essay", days=1, hour=18)
    due = (NOW + timedelta(days=1)).replace(hour=18)
    assert _said(conn, settings, due - timedelta(minutes=50)) == []
    reminders.set_item(conn, iid, 60, now=NOW)
    assert _said(conn, settings, due - timedelta(minutes=50)) == ["18:00 Essay"]
    item_care.skip(conn, iid, now=NOW, tz=HK)
    assert _said(conn, settings, due - timedelta(minutes=50)) == []


def test_a_database_from_before_gets_the_new_columns(tmp_path):
    connect(tmp_path / "old.db").close()
    raw = sqlite3.connect(tmp_path / "old.db")
    for t in ("calendar_event", "item_extra"):
        raw.execute(f"ALTER TABLE {t} DROP COLUMN remind_min")
    raw.commit(), raw.close()
    c = connect(tmp_path / "old.db")
    assert reminders.due_now(c, now=NOW) == []
    c.close()


class Says:
    def __init__(self, **answers):
        self.answers, self.seen = answers, []

    def complete_json(self, *, user, schema, step, **_):
        self.seen.append((step, user))
        return schema(**self.answers[step])


def _wants(number, how_many, unit, wants="a reminder before a thing in the list"):
    return {"wants": wants, "number": number, "how_many": how_many, "unit": unit}


def test_a_reminder_by_chat(conn):
    eid, iid = _event(conn), _item(conn, "Essay", hour=18)
    llm = Says(remind_before=_wants(1, 1, "hours"))
    want = remind_chat.pick(conn, llm, "ping me an hour before the dentist", zh=False, now=NOW)
    assert "1. Dentist" in llm.seen[0][1] and "2. Essay" in llm.seen[0][1]
    assert remind_chat.apply(conn, want, now=NOW) == "OK. I will remind you of Dentist on Wed 9 Dec at 14:00, 1 hour before."
    assert calendar_book.get(conn, eid)["remind_min"] == 60
    want = remind_chat.pick(conn, Says(remind_before=_wants(2, 1, "days")), "交essay前一日提我", zh=True, now=NOW)
    assert "前" in remind_chat.apply(conn, want, now=NOW) and reminders.of_item(conn, iid) == 1440


def test_what_is_not_about_the_list_goes_the_usual_way(conn):
    _event(conn)
    for ask in (_wants(0, 0, "not said"), _wants(1, 0, "not said", "something else")):
        assert remind_chat.pick(conn, Says(remind_before=ask), "remind me to buy milk", zh=False, now=NOW) is None


def test_a_reminder_time_that_has_passed_sets_nothing(conn):
    eid = _event(conn, at=NOW + timedelta(hours=1))
    want = remind_chat.pick(conn, Says(remind_before=_wants(1, 1, "days")), "remind me the day before", zh=False, now=NOW)
    assert "already passed" in remind_chat.apply(conn, want, now=NOW) and calendar_book.get(conn, eid)["remind_min"] is None


def test_the_calendar_chat_sets_a_reminder(conn):
    eid = _event(conn)
    form = {"is_question": False, "action": "remind"}
    out = calendar_chat.answer(conn, Says(calendar=form, remind_before=_wants(1, 2, "hours")), "warn me 2 hours before the dentist",
                               zh=False, now=NOW, model_ready=True)
    assert out.offer is None and "13:00" in out.summary_text and calendar_book.get(conn, eid)["remind_min"] == 120


# ---------------------------------------------------------------- opportunities

def _names(conn, now=NOW):
    return [s.opp.name for s in open_opportunities.open_list(conn, now=now)]


def test_the_same_opportunity_from_two_mails_is_one_and_not_new_again(conn):
    _opp(conn, "IE Maker Lab Challenge 2026/2027", created=NOW - timedelta(days=8))
    _, newer = _opp(conn, "IE Maker Lab Challenge 2026/2027", days=20)
    [one] = open_opportunities.open_list(conn, now=NOW)
    assert one.opp.id == newer and not one.is_new and len(one.also_in) == 1


def test_one_programme_in_one_mail_is_one_but_two_scholarships_are_two(conn):
    raw = conn.execute("SELECT raw_item_id FROM item WHERE id = ?", (_opp(conn, "Invitation to enrol in GE Subject Sharing Programme Semester 2")[0],)).fetchone()[0]
    _opp(conn, "Enrol in GE Subject Sharing Programme with Hill College", raw=raw)
    raw2 = conn.execute("SELECT raw_item_id FROM item WHERE id = ?", (_opp(conn, "Harbour Hong Kong Scholarship 2026/27 Nomination")[0],)).fetchone()[0]
    _opp(conn, "Harbour Social Work Scholarship 2026/27 Nomination", raw=raw2)
    assert sorted(_names(conn)) == ["Harbour Hong Kong Scholarship 2026/27 Nomination", "Harbour Social Work Scholarship 2026/27 Nomination",
                                    "Invitation to enrol in GE Subject Sharing Programme Semester 2"]


def test_new_means_new(conn):
    _opp(conn, "Robot Competition")
    _opp(conn, "Book Writing Cafe", created=NOW - timedelta(days=10))
    assert {s.opp.name: s.is_new for s in open_opportunities.open_list(conn, now=NOW)} == {"Robot Competition": True, "Book Writing Cafe": False}


def test_skipped_closed_and_set_aside_ones_are_gone(conn):
    _opp(conn, "Closed Contest", days=-1)
    aside, _ = _opp(conn, "Trip for new arrivals")
    item_care._set(conn, aside, for_you="no")
    iid, oid = _opp(conn, "Shenzhen Trip")
    _opp(conn, "Robot Competition")
    assert _names(conn) == ["Robot Competition", "Shenzhen Trip"]
    uid = open_opportunities.skip(conn, oid, now=NOW, tz=HK)
    assert _names(conn) == ["Robot Competition"]
    _opp(conn, "Shenzhen Trip", days=9)  # the same notice again
    assert _names(conn) == ["Robot Competition"]
    assert undo.execute(conn, uid, now=NOW)["ok"] and "Shenzhen Trip" in _names(conn)
    assert conn.execute("SELECT status FROM item WHERE id = ?", (iid,)).fetchone()[0] == "active"


def test_one_the_owner_follows_stays(conn):
    _opp(conn, "Robot Competition", days=-2, status="submitted")
    assert _names(conn) == ["Robot Competition"]


def test_next_years_round_is_another_one(conn):
    _, oid = _opp(conn, "Harbour Scholarship", created=NOW - timedelta(days=300), days=-250)
    open_opportunities.skip(conn, oid, now=NOW, tz=HK)
    _opp(conn, "Harbour Scholarship")
    assert _names(conn) == ["Harbour Scholarship"]


def test_the_ai_is_asked_once_about_unclear_pairs_without_holding_the_database(conn, tmp_path):
    _opp(conn, "污名研究帖子標註工作與研究津貼")
    _opp(conn, "社交媒體污名演變研究津貼")

    class Ai:
        asked = 0

        def complete_json(self, **_):
            Ai.asked += 1
            other = sqlite3.connect(tmp_path / "s.db", timeout=0)
            other.execute("INSERT INTO setting(key, value) VALUES ('while_asking', '1')")
            other.commit(), other.close()
            return item_care.SameThing(a_is="a", b_is="b", answer="one thing")

    assert len(_names(conn)) == 2
    open_opportunities.compare(conn, Ai(), now=NOW)
    open_opportunities.compare(conn, Ai(), now=NOW)
    assert Ai.asked == 1 and len(_names(conn)) == 1
