"""Skip, edit, notes, repeats, "is it for me" and the second look at a scam warning (pipeline/item_care.py, scam_second_look.py)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from secretary import undo
from secretary.domain import ItemRow
from secretary.pipeline import item_care, mail_warn, scam_check, scam_second_look as second
from secretary.store import repo
from secretary.store.db import connect

TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 28, 9, 0, tzinfo=TZ)


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "s.db")
    yield c
    c.close()


def _mail(conn, title, body="text", *, kind="outlook", sender="Office <office@school.example>", meta=None, n=[0]):
    n[0] += 1
    src = repo.upsert_source(conn, kind, f"{kind}:{sender}")
    return repo.insert_raw_item(conn, source_id=src, external_id=f"x{n[0]}", title=title, body_text=f"{body} {n[0]}", url=None,
                                fetched_at=NOW, label="simulated", meta_json=json.dumps(meta) if meta else None)[0]


def _item(conn, title, days=3, *, type="deadline", hour=0, course=None, raw=None, quote="q", **mail):
    due = (NOW + timedelta(days=days)).replace(hour=hour)
    raw = raw or _mail(conn, title, **mail)
    return repo.insert_item(conn, raw, ItemRow(type=type, title=title, course=course, evidence_quote=quote, due_at=due,
                                               time_known=bool(hour)), now=NOW)


class Says:
    """A stand-in for the local AI: one answer per step, or an error."""

    def __init__(self, **answers):
        self.answers, self.seen = answers, []

    def complete_json(self, *, system, user, schema, step, **_):
        self.seen.append((step, user))
        a = self.answers[step]
        if isinstance(a, Exception):
            raise a
        return schema(**a)


# ---------------------------------------------------------------- repeats

def test_the_same_deadline_from_three_messages_is_one_row(conn):
    a = _item(conn, "ELC1000 Record Removal Before Deadline")
    b = _item(conn, "[ELC1000] ELC1000 Record Removal Before Deadline")
    own = _item(conn, "ELC1000 Record Removal Before Deadline", kind="owner", sender="reminders")
    other = _item(conn, "ELC2020 LCR English Elective Registration Deadline")
    rows, also = item_care.one_each(conn, repo.items_due_between(conn, NOW, NOW + timedelta(days=7)), tz=TZ)
    assert [r["id"] for r in rows] == [a, other]
    assert sorted(also[a]) == [b, own]


def test_a_whole_day_does_not_end_up_as_one_row(conn):
    """A is like B, B is like C, but A and C are two steps: a chain is not one thing. The same words always are."""
    a = _item(conn, "LCR English Elective Registration Deadline")
    b = _item(conn, "Complete LCR English Subject Registration")
    c = _item(conn, "Select One English and One Chinese Elective Subject")
    again = _item(conn, "[ELC2020] LCR English Elective Registration Deadline")
    for x, y, same in ((a, b, 1), (b, c, 1), (a, c, 0), (c, again, 0), (b, again, 0)):
        conn.execute("INSERT OR REPLACE INTO item_pair(a_id, b_id, same) VALUES (?, ?, ?)", (min(x, y), max(x, y), same))
    rows, also = item_care.one_each(conn, repo.items_due_between(conn, NOW, NOW + timedelta(days=9)), tz=TZ)
    assert also[a] == [b, again] and also.get(c, []) == [] and len(rows) == 2


def test_another_day_time_or_number_is_never_joined(conn):
    _item(conn, "Quiz 1 on enzymes", hour=10)
    _item(conn, "Quiz 2 on enzymes", hour=10)
    _item(conn, "Quiz 1 on enzymes", hour=15)
    _item(conn, "Quiz 1 on enzymes", days=4, hour=10)
    rows, also = item_care.one_each(conn, repo.items_due_between(conn, NOW, NOW + timedelta(days=9)), tz=TZ)
    assert len(rows) == 4 and not also


def test_the_ai_is_asked_once_about_a_similar_pair_and_only_a_clear_yes_joins(conn):
    _item(conn, "Late application for government financial assistance")
    _item(conn, "Submit financial assistance forms late (TSFS)")
    llm = Says(same_item={"a_is": "aid", "b_is": "aid", "answer": "one thing"})
    assert item_care.compare_similar(conn, llm, now=NOW, tz=TZ) == 1
    assert item_care.compare_similar(conn, llm, now=NOW, tz=TZ) == 0
    assert len(item_care.one_each(conn, repo.items_due_between(conn, NOW, NOW + timedelta(days=7)), tz=TZ)[0]) == 1
    conn.execute("UPDATE item_pair SET same = 0")
    assert len(item_care.one_each(conn, repo.items_due_between(conn, NOW, NOW + timedelta(days=7)), tz=TZ)[0]) == 2


# ---------------------------------------------------------------- skip, keep away, edit

def test_skip_hides_every_copy_stays_away_and_can_be_undone(conn):
    a = _item(conn, "GUR Information Session", type="event", hour=14)
    b = _item(conn, "GUR Information Session", type="event", hour=14)
    uid = item_care.skip(conn, a, now=NOW, tz=TZ)
    assert repo.items_due_between(conn, NOW, NOW + timedelta(days=7)) == []
    again = _item(conn, "GUR Information Session", days=5, type="event", hour=14)
    assert item_care.keep_away(conn, now=NOW, tz=TZ) == 1
    assert conn.execute("SELECT status FROM item WHERE id = ?", (again,)).fetchone()[0] == "superseded"
    assert undo.undo(conn, uid, now=NOW).ok
    assert {r["id"] for r in repo.items_due_between(conn, NOW, NOW + timedelta(days=7))} == {a, b}


def test_a_finished_weekly_quiz_does_not_hide_next_weeks(conn):
    a = _item(conn, "Weekly quiz on enzymes")
    repo.mark_done(conn, a)
    _item(conn, "Weekly quiz on enzymes", days=10)
    assert item_care.keep_away(conn, now=NOW, tz=TZ) == 0
    _item(conn, "Weekly quiz on enzymes")
    assert item_care.keep_away(conn, now=NOW, tz=TZ) == 1


def test_edit_title_and_note_with_undo(conn):
    a = _item(conn, "Hall fee")
    uid = item_care.edit(conn, a, title="Pay the hall fee", note="ask mum first", now=NOW)
    assert item_care.extra(conn, a)["note"] == "ask mum first"
    assert item_care.edit(conn, a, title="Pay the hall fee", note="ask mum first", now=NOW) is None
    assert undo.undo(conn, uid, now=NOW).ok
    assert item_care.extra(conn, a)["note"] == ""
    assert conn.execute("SELECT title FROM item WHERE id = ?", (a,)).fetchone()[0] == "Hall fee"


def test_a_typed_reminder_is_never_read_as_a_message(conn):
    raw = _mail(conn, "Buy milk", kind="owner", sender="reminders")
    first = _item(conn, "Buy milk", raw=raw)
    copy = _item(conn, "Buy milk", days=9, raw=raw)
    assert repo.pending_raw_items(conn) == [] and repo.count_pending_raw_items(conn) == 0
    assert repo.drop_reread_reminders(conn) == 1
    states = dict(conn.execute("SELECT id, status FROM item").fetchall())
    assert states[first] == "active" and states[copy] == "superseded"


# ---------------------------------------------------------------- is it for me

NO = {"who_it_is_for": "4-year undergraduates", "match": "the person is not one of them", "why": "You are in a 2-year programme.",
      "fact": "Their programme: 2-year senior year entry."}


def _with_profile(conn):
    repo.set_profile(conn, {"programme": "2-year senior year entry"})
    repo.set_setting(conn, "user_kind", "student")


def test_a_no_needs_a_fact_and_is_set_aside_not_deleted(conn):
    _with_profile(conn)
    a = _item(conn, "Information session for 4-year undergraduates", type="event", hour=14)
    llm = Says(item_for_you=NO)
    assert item_care.judge(conn, llm, now=NOW)["not_for_you"] == 1
    assert repo.items_due_between(conn, NOW, NOW + timedelta(days=7)) == []
    assert item_care.not_for_you(conn, now=NOW)[0]["item_id"] == a
    assert item_care.judge(conn, llm, now=NOW)["judged"] == 0  # not asked again
    item_care.is_for_me(conn, a, now=NOW)
    repo.set_profile(conn, {"year": "3"})
    assert item_care.judge(conn, llm, now=NOW)["judged"] == 0  # the owner has decided
    assert len(repo.items_due_between(conn, NOW, NOW + timedelta(days=7))) == 1


@pytest.mark.parametrize("answer", [{**NO, "fact": "none"}, {**NO, "fact": "They are: student."}, {**NO, "fact": "They are 90 years old"}, {**NO, "match": "the facts do not say"},
                                    RuntimeError("offline")])
def test_without_a_real_fact_it_stays(conn, answer):
    _with_profile(conn)
    _item(conn, "Information session", type="event", hour=14)
    item_care.judge(conn, Says(item_for_you=answer), now=NOW)
    assert item_care.not_for_you(conn, now=NOW) == []


def test_own_course_and_empty_profile_are_not_judged(conn):
    _item(conn, "Lab report", course="ABC1234", kind="canvas", sender="school")
    llm = Says()
    item_care.judge(conn, llm, now=NOW)
    _with_profile(conn)
    _item(conn, "Reminder: lab report", course="ABC1234")
    item_care.judge(conn, llm, now=NOW)
    assert llm.seen == []


# ---------------------------------------------------------------- the second look at a warning

def _warned(verdict="careful", wants="login", raised=()):
    return scam_check.ScamCheckResult(status="checked", verdict=verdict, pretends_to_be="none", wants=wants, reason="r", quote="", raised_by=raised)


def _look(known, res=None, **answer):
    base = {"what_it_is": "x", "gives_away": "nothing", "to_whom": "nobody", "call": "ordinary"}
    return second.look_again(Says(scam_second_look={**base, **answer}), res or _warned(), sender="a", subject="b", body="c", known=known)


def test_what_a_warning_needs_to_go():
    school = second.Known(sender_is_known=True)
    assert _look(school) is True
    assert _look(second.Known()) is False                                          # nothing speaks for it
    assert _look(school, _warned(raised=("mismatched_link",))) is False            # a hard sign always stays
    assert _look(school, call="warn") is False
    other = second.Known(sender_is_known=True, other_links=("odd.example",))       # a stolen school account
    assert _look(other, gives_away="password or code", to_whom="the organisation or person the facts support") is False
    assert _look(other, _warned("scam", "money")) is False
    safe = second.Known(known_links=("canvas.school.example",))
    assert _look(safe, gives_away="password or code", to_whom="the organisation or person the facts support") is True
    assert _look(safe, gives_away="money", to_whom="someone else or unknown") is False
    assert second.look_again(None, _warned(), sender="", subject="", body="", known=school) is None


def test_facts_come_from_the_owners_own_data(conn):
    conn.execute("INSERT INTO site(name, start_url, kind, enabled, created_at) VALUES ('My school', 'https://canvas.school.example/', 'canvas', 1, '2026-01-01')")
    first = _mail(conn, "Study task", sender="Ann <ann@other.example>", meta={"links": [{"host": "docs.share.example"}]})
    _mail(conn, "Re: Study task", sender="Me <me@home.example>")
    last = _mail(conn, "RE: Study task", sender="Ann <ann@other.example>",
                 meta={"links": [{"host": "docs.share.example"}, {"host": "new.example"}, {"host": "learn.school.example"}]})
    k = second.known_facts(conn, last, repo.raw_item_mail(conn, last), own_addresses=frozenset({"me@home.example"}))
    assert k.owner_replied and not k.own_message and k.other_mails == 1
    assert set(k.known_links) == {"docs.share.example", "learn.school.example"} and k.other_links == ("new.example",)
    assert first < last


def test_old_warnings_get_the_second_look_once_and_let_their_items_go(conn, monkeypatch):
    rid = _mail(conn, "Grades are out", sender="School <no-reply@school.example>")
    iid = _item(conn, "Grades are out", raw=rid)
    repo.upsert_scam_check(conn, rid, status="checked", verdict="scam", wants="login", now=NOW)
    repo.add_mail_warnings(conn, rid, [("ai_scam", "high")], now=NOW)
    mail_warn.apply_to_items(conn, rid)
    monkeypatch.setattr(scam_check, "check_message", lambda *a, **k: _warned("scam"))
    monkeypatch.setattr(second, "look_again", lambda *a, **k: None)
    assert mail_warn.look_at_open_warnings(conn, object(), now=NOW) == 0           # no answer: asked again next time
    monkeypatch.setattr(second, "look_again", lambda *a, **k: True)
    assert mail_warn.look_at_open_warnings(conn, object(), now=NOW) == 1
    assert mail_warn.open_questions(conn) == []
    assert conn.execute("SELECT suspicious FROM item WHERE id = ?", (iid,)).fetchone()[0] == 0


def test_the_ai_being_off_never_wipes_a_stored_verdict(conn, monkeypatch):
    rid = _mail(conn, "Grades are out")
    repo.upsert_scam_check(conn, rid, status="checked", verdict="scam", now=NOW)
    monkeypatch.setattr(scam_check, "check_message", lambda *a, **k: scam_check.ScamCheckResult(
        status="not_checked", verdict="not_checked", pretends_to_be="none", wants="nothing", reason="", quote=""))
    mail_warn.run_ai_scam_check(conn, None, rid, now=NOW, force=True)
    assert repo.get_scam_check(conn, rid)["verdict"] == "scam"


# ---------------------------------------------------------------- nobody waits for the AI with the database locked

class NoAnswer:
    """An AI that does not answer. While the app waits for it, another part of the app saves something."""

    def __init__(self, db, answers=None):
        self.db, self.answers, self.asked = db, answers or {}, []

    def complete_json(self, *, schema, step, **_):
        self.asked.append(step)
        other = sqlite3.connect(self.db, timeout=0)
        try:
            other.execute("INSERT INTO setting(key, value) VALUES ('saved', '1') ON CONFLICT(key) DO UPDATE SET value = '1'")
            other.commit()
        finally:
            other.close()
        if step in self.answers:
            return schema(**self.answers[step])
        raise TimeoutError("no answer")


SAME = {"a_is": "x", "b_is": "y", "answer": "one thing"}


@pytest.mark.parametrize("answers", [{}, {"same_item": SAME, "item_for_you": NO}])
def test_saving_works_while_the_app_waits_for_the_ai(conn, tmp_path, answers):
    repo.set_profile_value(conn, "programme", "2-year senior year entry") if hasattr(repo, "set_profile_value") else None
    for t in ("Register for the science talk", "Science talk sign up form", "Science talk registration closes", "Talk about science careers"):
        _item(conn, t)
    conn.execute("UPDATE item SET status = status")  # a write someone forgot to finish
    ai = NoAnswer(tmp_path / "s.db", answers)
    item_care.after_reading(conn, ai, now=NOW, tz=TZ)
    assert ai.asked and not conn.in_transaction
    if not answers:
        assert ai.asked.count("same_item") <= item_care.MAX_FAILED and ai.asked.count("item_for_you") <= item_care.MAX_FAILED


def test_old_warnings_are_looked_at_without_a_lock(conn, tmp_path):
    for n in range(4):
        raw = _mail(conn, f"Notice {n}")
        repo.upsert_scam_check(conn, raw, status="checked", verdict="careful", now=NOW)
        repo.add_mail_warnings(conn, raw, [(mail_warn.AI_CAREFUL_CODE, "medium")], now=NOW)
    conn.execute("UPDATE item SET status = status")
    ai = NoAnswer(tmp_path / "s.db")
    assert mail_warn.look_at_open_warnings(conn, ai, now=NOW) == 0
    assert ai.asked and not conn.in_transaction


def test_keep_it_hidden_closes_every_kind_of_held_warning(conn):
    raw = _mail(conn, "Pay now")
    repo.add_mail_warnings(conn, raw, [("link_mismatch", "high")], now=NOW)
    assert mail_warn.keep_hidden(conn, raw, now=NOW) and not mail_warn.warned_mails(conn)
