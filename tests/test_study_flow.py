"""Study plan flow: storage, stable calendar uids, stale-plan refusal, check-off (spec §11 items 10-16)."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from helpers import NOW
from secretary.config import Settings
from secretary.pipeline import study_flow
from secretary.pipeline.study_plan import fold_ics_line
from secretary.prefs import update_study_prefs
from secretary.store import repo

TIMETABLE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
    "BEGIN:VEVENT\r\nSUMMARY:ABCT2326 Lecture\r\nDTSTART:20261116T143000\r\nDTEND:20261116T162000\r\n"
    "RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
).encode()


@pytest.fixture
def settings():
    return Settings(_env_file=None)


def approve(conn, settings, plan_id, *, now=NOW):
    plan = repo.get_study_plan(conn, plan_id)
    return study_flow.approve(conn, settings, plan_id=plan_id, signed_hash=plan["inputs_hash"], now=now)


def vevents(ics: bytes) -> list[str]:
    text = ics.decode().replace("\r\n ", "")
    return [chunk.split("END:VEVENT")[0] for chunk in text.split("BEGIN:VEVENT")[1:]]


def test_propose_stores_blocks_with_stable_uids(conn, add_item, settings):
    a = add_item(title="Lab report 3", course="ABCT2326", due=NOW + timedelta(days=3))
    b = add_item(title="Week 5 quiz", course="AMA1110", due=NOW + timedelta(days=2))
    pid = study_flow.propose(conn, settings, now=NOW)
    rows = repo.study_blocks(conn, pid)
    assert {r["item_id"] for r in rows} == {a, b}
    assert sum(1 for r in rows if r["item_id"] == a) == 3            # 4 h -> 90 + 90 + 60
    assert all(r["uid"] == f"study-{r['item_id']}-{r['seq']}@campus-secretary.local" for r in rows)
    assert repo.get_study_plan(conn, pid)["status"] == "proposed"


def test_suspicious_and_done_items_are_never_planned(conn, add_item, settings):
    add_item(title="Essay", due=NOW + timedelta(days=4), suspicious=True)
    done = add_item(title="Report", due=NOW + timedelta(days=4))
    repo.mark_done(conn, done)
    pid = study_flow.propose(conn, settings, now=NOW)
    assert repo.study_blocks(conn, pid) == []


def test_timetable_classes_are_avoided(conn, add_item, settings):
    repo.save_timetable(conn, TIMETABLE, event_count=1, now=NOW)
    add_item(title="Final exam", due=NOW + timedelta(days=6))
    pid = study_flow.propose(conn, settings, now=NOW)
    view = study_flow.plan_view(conn, settings, pid)
    assert view["classes"]
    from datetime import datetime
    for blk in view["blocks"]:
        s, e = datetime.fromisoformat(blk["start"]), datetime.fromisoformat(blk["end"])
        for c in view["classes"]:
            cs, ce = datetime.fromisoformat(c["start"]), datetime.fromisoformat(c["end"])
            assert e <= cs or s >= ce


def test_approve_writes_action_audit_and_ics(conn, add_item, settings):
    add_item(title="Lab report", course="ABCT2326", due=NOW + timedelta(days=3))
    pid = study_flow.propose(conn, settings, now=NOW)
    name, ics = approve(conn, settings, pid)
    assert name == f"study-plan-{pid}.ics"
    events = vevents(ics)
    assert len(events) == 3 and all("STATUS:CONFIRMED" in e and "SEQUENCE:0" in e for e in events)
    assert "quote" not in ics.decode()                       # never the evidence quote
    assert repo.get_study_plan(conn, pid)["status"] == "approved"
    assert conn.execute("SELECT kind, decision FROM action").fetchall()[-1][:] == ("export_study_plan", "approved")
    assert conn.execute("SELECT node_name, tier FROM audit_chain").fetchall()[-1][:] == ("export_study_plan", "T2")
    with pytest.raises(study_flow.StudyPlanError, match="already approved"):
        approve(conn, settings, pid)


def test_changed_deadline_between_propose_and_confirm_is_refused(conn, add_item, settings):
    iid = add_item(title="Lab report", due=NOW + timedelta(days=3))
    pid = study_flow.propose(conn, settings, now=NOW)
    conn.execute("UPDATE item SET due_at = ? WHERE id = ?",
                 (repo.utc_iso(NOW + timedelta(days=4)), iid))
    conn.commit()
    with pytest.raises(study_flow.StudyPlanError, match="out of date"):
        approve(conn, settings, pid)
    update_study_prefs(conn, max_hours_per_day=3)
    pid2 = study_flow.propose(conn, settings, now=NOW)
    update_study_prefs(conn, max_hours_per_day=2)
    with pytest.raises(study_flow.StudyPlanError, match="out of date"):
        approve(conn, settings, pid2)
    with pytest.raises(study_flow.StudyPlanError, match="out of date"):
        study_flow.approve(conn, settings, plan_id=pid2, signed_hash="0" * 64, now=NOW)


def test_replan_reuses_uids_bumps_sequence_and_cancels_leftovers(conn, add_item, settings):
    a = add_item(title="Lab report", due=NOW + timedelta(days=4))
    pid = study_flow.propose(conn, settings, now=NOW)
    approve(conn, settings, pid)
    first = {r["uid"]: r for r in repo.study_blocks(conn, pid)}

    later = NOW + timedelta(hours=1)
    repo.set_item_effort(conn, a, 1.5)                           # owner: only needs 1.5 h now
    repo.mark_study_plan_stale(conn, now=later, item_id=a)
    pid2 = study_flow.propose(conn, settings, now=later)
    rows = repo.study_blocks(conn, pid2)
    planned = [r for r in rows if r["status"] == "planned"]
    cancelled = [r for r in rows if r["status"] == "cancelled"]
    assert len(planned) == 1 and len(cancelled) == 2
    assert {r["uid"] for r in rows} == set(first)                # same uids, nothing new
    for r in cancelled:
        assert r["ics_sequence"] == first[r["uid"]]["ics_sequence"] + 1
    _, ics = approve(conn, settings, pid2, now=later)
    events = vevents(ics)
    assert sum("STATUS:CANCELLED" in e for e in events) == 2
    assert repo.get_study_plan(conn, pid)["status"] == "superseded"
    assert repo.stale_study_items(conn) == []


def test_unchanged_approved_blocks_are_locked_on_replan(conn, add_item, settings):
    add_item(title="Lab report", due=NOW + timedelta(days=4))
    pid = study_flow.propose(conn, settings, now=NOW)
    approve(conn, settings, pid)
    add_item(title="Quiz", due=NOW + timedelta(days=5))
    pid2 = study_flow.propose(conn, settings, now=NOW + timedelta(minutes=5))
    old = {(r["uid"], r["start_at"]) for r in repo.study_blocks(conn, pid)}
    new = {(r["uid"], r["start_at"]) for r in repo.study_blocks(conn, pid2)}
    assert old <= new                                            # kept exactly where they were


def test_done_and_skip_checkoff(conn, add_item, settings):
    iid = add_item(title="Lab report", due=NOW + timedelta(days=4))
    pid = study_flow.propose(conn, settings, now=NOW)
    approve(conn, settings, pid)
    blocks = repo.study_blocks(conn, pid)
    assert repo.set_study_block_status(conn, blocks[0]["id"], "done", now=NOW)
    assert not repo.set_study_block_status(conn, blocks[0]["id"], "done", now=NOW)   # once only
    first_hours = (datetime.fromisoformat(blocks[0]["end_at"]) - datetime.fromisoformat(blocks[0]["start_at"]))
    assert repo.item_done_study_hours(conn)[iid] == pytest.approx(first_hours.total_seconds() / 3600)
    assert repo.set_study_block_status(conn, blocks[1]["id"], "skipped", now=NOW)
    assert [r["id"] for r in repo.stale_study_items(conn)] == [iid]
    assert "Lab report" in study_flow.replan_notice(conn)
    with pytest.raises(ValueError):
        repo.set_study_block_status(conn, blocks[2]["id"], "deleted", now=NOW)


def test_skipping_the_last_planned_block_still_offers_a_replan(conn, add_item, settings):
    iid = add_item(title="Lab report", due=NOW + timedelta(days=4))
    pid = study_flow.propose(conn, settings, now=NOW)
    approve(conn, settings, pid)
    blocks = repo.study_blocks(conn, pid)
    for b in blocks[:-1]:
        assert repo.set_study_block_status(conn, b["id"], "done", now=NOW)
    assert repo.stale_study_items(conn) == []
    assert repo.set_study_block_status(conn, blocks[-1]["id"], "skipped", now=NOW)   # nothing else planned is left
    assert [r["id"] for r in repo.stale_study_items(conn)] == [iid]
    assert "Lab report" in study_flow.replan_notice(conn)


def test_marking_item_done_makes_plan_stale(conn, add_item, settings):
    iid = add_item(title="Lab report", due=NOW + timedelta(days=4))
    approve(conn, settings, study_flow.propose(conn, settings, now=NOW))
    repo.mark_done(conn, iid, now=NOW)
    assert [r["id"] for r in repo.stale_study_items(conn)] == [iid]


def test_ics_escapes_injected_titles_and_folds(conn, add_item, settings):
    add_item(title="Essay\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nSUMMARY:pwned; a,b \\ c", due=NOW + timedelta(days=4))
    pid = study_flow.propose(conn, settings, now=NOW)
    _, ics = approve(conn, settings, pid)
    text = ics.decode()
    lines = text.split("\r\n")
    assert lines.count("BEGIN:VEVENT") == len(repo.study_blocks(conn, pid))   # the title text cannot add one
    assert not any(ln.startswith("SUMMARY:pwned") for ln in lines)
    assert "\\;" in text and "\\," in text and "\\\\" in text and "\\n" in text
    for line in text.split("\r\n"):
        assert len(line.encode()) <= 75
    assert fold_ics_line("x" * 200)[1].startswith(" ")


def test_ics_round_trips_through_timetable_parser(conn, add_item, settings):
    from secretary.pipeline.plan import parse_timetable_ics
    add_item(title="Lab report", due=NOW + timedelta(days=4))
    pid = study_flow.propose(conn, settings, now=NOW)
    _, ics = approve(conn, settings, pid)
    slots = parse_timetable_ics(ics, start_dt=NOW, days=7)
    assert len(slots) == 3


def test_icalendar_library_parses_it_if_installed(conn, add_item, settings):
    icalendar = pytest.importorskip("icalendar")
    add_item(title="Lab report, part 2; draft", due=NOW + timedelta(days=4))
    _, ics = approve(conn, settings, study_flow.propose(conn, settings, now=NOW))
    cal = icalendar.Calendar.from_ical(ics)
    titles = [str(e.get("summary")) for e in cal.walk("VEVENT")]
    assert titles and all(t == "Study: Lab report, part 2; draft" for t in titles)


def test_today_lines_and_plan_text(conn, add_item, settings):
    add_item(title="Lab report", course="ABCT2326", due=NOW + timedelta(days=1, hours=12))
    pid = study_flow.propose(conn, settings, now=NOW)
    approve(conn, settings, pid)
    view = study_flow.plan_view(conn, settings, pid)
    text = study_flow.plan_text(view)
    assert "[ABCT2326] Lab report" in text
    first_day = view["blocks"][0]["start"][:10]
    from datetime import datetime
    lines = study_flow.today_lines(conn, settings, now=datetime.fromisoformat(first_day + "T08:00:00+08:00"))
    assert lines and "ABCT2326" in lines[0]


def test_shortfall_shows_in_view(conn, add_item, settings):
    add_item(title="Final exam", due=NOW + timedelta(days=1, hours=1))  # 10 h, one evening left
    view = study_flow.plan_view(conn, settings, study_flow.propose(conn, settings, now=NOW))
    item = view["items"][0]
    assert item["shortfall_hours"] > 0
    assert "Not enough time" in study_flow.plan_text(view)


def test_events_get_study_time_only_when_they_look_like_exams(conn, add_item, settings):
    add_item(title="SIM3003 Lab session", type_="event", due=NOW + timedelta(days=3))
    exam = add_item(title="Midterm test", type_="event", due=NOW + timedelta(days=5))
    pid = study_flow.propose(conn, settings, now=NOW)
    assert {r["item_id"] for r in repo.study_blocks(conn, pid)} == {exam}


def test_timetable_upload_validation(conn, settings):
    with pytest.raises(ValueError, match="empty"):
        study_flow.save_timetable_upload(conn, settings, b"", now=NOW)
    with pytest.raises(ValueError, match="not a calendar"):
        study_flow.save_timetable_upload(conn, settings, b"hello", now=NOW)
    with pytest.raises(ValueError, match="no events"):
        study_flow.save_timetable_upload(conn, settings, b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n", now=NOW)
    with pytest.raises(ValueError, match="512 KB"):
        study_flow.save_timetable_upload(conn, settings, b"BEGIN:VCALENDAR" + b"x" * 600_000, now=NOW)
    msg = study_flow.save_timetable_upload(conn, settings, TIMETABLE, now=NOW)
    assert msg.startswith("Saved 1 class event(s). Next one:") and "ABCT2326 Lecture" in msg
    assert repo.get_timetable(conn)["event_count"] == 1


def test_digest_lists_todays_study_and_replan_notice(conn, add_item, settings):
    from secretary.bot import commands
    iid = add_item(title="Lab report", course="ABCT2326", due=NOW + timedelta(days=1, hours=12))
    pid = study_flow.propose(conn, settings, now=NOW)
    approve(conn, settings, pid)
    first = datetime.fromisoformat(repo.study_blocks(conn, pid)[0]["start_at"])
    morning = first.replace(hour=7, minute=0)
    text = commands.cmd_digest(conn, settings, now=morning)
    assert "Today's study" in text and "ABCT2326" in text and "/studydone" in text
    repo.set_item_effort(conn, iid, 1)
    repo.mark_study_plan_stale(conn, now=morning, item_id=iid)
    digest = commands.cmd_digest(conn, settings, now=morning)
    assert "Your study plan changed" in digest and "Lab report" in digest and "/plan" in digest
