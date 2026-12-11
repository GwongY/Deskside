"""Study plan scheduler: pure, deterministic (docs/STUDY_PLAN_SPEC.md §6, §11 items 1-9)."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from secretary.pipeline.study_plan import (
    Block,
    Task,
    build_plan,
    estimate_effort,
    latest_end_for,
    round_up_to_slot,
    split_pieces,
)
from secretary.prefs import StudyPrefs

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 11, 23, 8, 10, tzinfo=HK)  # Monday
END = NOW + timedelta(days=7)
PREFS = StudyPrefs()


def at(day: int, hh: int, mm: int = 0) -> datetime:
    """Day 0 = Mon 23 Nov 2026."""
    return datetime(2026, 11, 23, hh, mm, tzinfo=HK) + timedelta(days=day)


def task(i: int, due: datetime, hours: float, **kw) -> Task:
    return Task(item_id=i, title=kw.pop("title", f"Task {i}"), course=kw.pop("course", "ABCT2326"),
                due_at=due, effort_hours=hours, **kw)


def assert_valid(result, *, busy=(), prefs=PREFS, tasks=()):
    blocks = sorted(result.blocks, key=lambda b: b.start)
    gap = timedelta(minutes=prefs.gap_minutes)
    for a, b in zip(blocks, blocks[1:]):
        assert a.end + gap <= b.start, f"blocks overlap or touch: {a} {b}"
    for blk in blocks:
        assert blk.start.date() == blk.end.date() or blk.end.time() == time(0, 0)
        assert blk.start.time() >= prefs.window_start and blk.end.time() <= prefs.window_end
        assert blk.start.weekday() in prefs.study_days
        assert blk.start >= result.horizon_start
        for bs, be in busy:
            assert blk.end + gap <= bs or blk.start >= be + gap, f"{blk} hits class {bs}-{be}"
    for d, hours in result.day_load.items():
        assert hours <= prefs.max_hours_per_day + 1e-9, (d, hours)
    by_id = {t.item_id: t for t in tasks}
    for blk in blocks:
        if blk.item_id in by_id and blk.uid is None:
            assert blk.end <= latest_end_for(by_id[blk.item_id], prefs)


# ---------- effort ----------

@pytest.mark.parametrize("title,weight,hours,exam", [
    ("ABCT2326 Final Exam", None, 10, True),
    ("Midterm test", None, 6, True),
    ("Lab report 3", None, 4, False),
    ("Group project report", None, 6, False),
    ("Week 5 quiz", None, 1.5, False),
    ("Problem set 4", None, 3, False),
    ("期末考", None, 10, True),
    ("實驗報告", None, 4, False),
    ("小測 2", None, 1.5, False),
    ("Something else", None, 2, False),
    ("Prep for tutorial", None, 2, False),        # "pre" matches whole words only
    ("Assignment 1", "10%", 2.5, False),           # 3 * 0.75 = 2.25 -> 2.5 (nearest half hour, up)
    ("Assignment 1", "20%", 3, False),
    ("Assignment 1", "40%", 4.5, False),
    ("Assignment 1", "70%", 6, False),             # capped at x2.0
    ("Quiz", "5%", 1, False),                       # 1.5 * 0.75 = 1.125 -> 1.0
])
def test_estimate_effort(title, weight, hours, exam):
    assert estimate_effort(title, weight) == (hours, exam)


def test_split_pieces():
    assert split_pieces(4.5, PREFS) == [90, 90, 90]
    assert split_pieces(4.0, PREFS) == [90, 90, 60]
    assert split_pieces(0.2, PREFS) == [30]
    assert split_pieces(1.0, replace(PREFS, min_block_minutes=60)) == [60]


def test_round_up_to_slot():
    assert round_up_to_slot(at(0, 8, 10)) == at(0, 8, 30)
    assert round_up_to_slot(at(0, 8, 30)) == at(0, 8, 30)
    assert round_up_to_slot(at(0, 8, 30).replace(second=1)) == at(0, 9, 0)
    assert round_up_to_slot(at(0, 23, 50)) == at(1, 0, 0)


# ---------- scheduler ----------

def test_same_inputs_same_plan():
    tasks = [task(1, at(4, 23, 59), 4.5), task(2, at(2, 12), 3), task(3, at(6, 9), 6, is_exam=True)]
    busy = [(at(d, 10, 30), at(d, 12, 20)) for d in range(5)]
    a = build_plan(tasks, now=NOW, horizon_end=END, busy=busy, prefs=PREFS)
    b = build_plan(list(reversed(tasks)), now=NOW, horizon_end=END, busy=list(reversed(busy)), prefs=PREFS)
    assert a == b
    assert len(a.inputs_hash) == 64


def test_no_overlap_window_and_daily_cap():
    tasks = [task(i, at(3 + i % 3, 18), 5) for i in range(1, 7)]
    busy = [(at(d, 9, 30), at(d, 11, 20)) for d in range(7)] + [(at(d, 14), at(d, 15, 50)) for d in range(7)]
    prefs = replace(PREFS, study_days=(0, 1, 2, 3, 4, 5))  # no Sundays
    r = build_plan(tasks, now=NOW, horizon_end=END, busy=busy, prefs=prefs)
    assert r.blocks
    assert_valid(r, busy=busy, prefs=prefs, tasks=tasks)


def test_finishes_before_buffer_and_exam_night_before():
    t1 = task(1, at(3, 18), 3)
    exam = task(2, at(5, 9, 30), 6, title="Midterm", is_exam=True)
    r = build_plan([t1, exam], now=NOW, horizon_end=END, busy=[], prefs=PREFS)
    for b in r.blocks:
        if b.item_id == 1:
            assert b.end <= at(3, 6)            # 18:00 - 12 h
        else:
            assert b.end <= at(4, 22)           # 22:00 the day before the exam
    assert not r.shortfalls


def test_spreads_work_across_days():
    r = build_plan([task(1, at(6, 23, 59), 4.5)], now=NOW, horizon_end=END, busy=[], prefs=PREFS)
    days = {b.start.date() for b in r.blocks}
    assert len(r.blocks) == 3 and len(days) == 3
    assert [b.seq for b in sorted(r.blocks, key=lambda b: b.start)] == [1, 2, 3]


def test_shortfall_when_time_runs_out():
    # due tomorrow 09:00, finish by 21:00 today; today has 08:30-21:00 minus... capped at 4 h a day
    r = build_plan([task(1, at(1, 9), 6)], now=NOW, horizon_end=END, busy=[], prefs=PREFS)
    assert r.planned_hours[1] == pytest.approx(4.0)
    assert r.shortfalls == [(1, pytest.approx(2.0))]
    assert all(b.end <= at(0, 21) for b in r.blocks)


def test_deadline_already_too_close_is_all_shortfall():
    r = build_plan([task(1, at(0, 12), 2)], now=NOW, horizon_end=END, busy=[], prefs=PREFS)
    assert r.blocks == [] and r.shortfalls == [(1, 2.0)]


def test_done_hours_reduce_remaining():
    r = build_plan([task(1, at(5, 12), 3, done_hours=2)], now=NOW, horizon_end=END, busy=[], prefs=PREFS)
    assert sum(b.hours for b in r.blocks) == pytest.approx(1.0)
    r2 = build_plan([task(1, at(5, 12), 3, done_hours=3)], now=NOW, horizon_end=END, busy=[], prefs=PREFS)
    assert r2.blocks == []


def test_earliest_deadline_gets_the_scarce_slot():
    # only one 90-minute slot exists before both deadlines
    prefs = replace(PREFS, window_start=time(9), window_end=time(10, 30), study_days=(0,))
    late = task(1, at(1, 23), 1.5)
    soon = task(2, at(1, 22), 1.5)
    r = build_plan([late, soon], now=NOW, horizon_end=END, busy=[], prefs=prefs)
    assert [b.item_id for b in r.blocks] == [2]
    assert r.shortfalls == [(1, 1.5)]


def test_locked_blocks_are_kept_and_counted():
    lock = Block(item_id=1, start=at(2, 14), end=at(2, 15, 30), seq=1, uid="study-1-1@campus-secretary.local")
    r = build_plan([task(1, at(5, 12), 3)], now=NOW, horizon_end=END, busy=[], prefs=PREFS, locked=[lock])
    assert lock in r.blocks
    assert r.planned_hours[1] == pytest.approx(3.0)
    assert_valid(r, prefs=PREFS)


def test_time_unknown_deadline_counts_from_midnight():
    t = task(1, at(3, 23, 59), 2, time_known=False)
    r = build_plan([t], now=NOW, horizon_end=END, busy=[], prefs=PREFS)
    assert all(b.end <= at(3, 0) - timedelta(hours=12) for b in r.blocks)


def test_late_night_now_and_holiday_skip():
    late = datetime(2026, 12, 24, 23, 50, tzinfo=HK)          # Christmas Day next
    prefs = replace(PREFS, skip_public_holidays=True)
    from secretary.pipeline.deadlines import is_hk_public_holiday
    r = build_plan([Task(item_id=1, title="Essay", course=None, due_at=late + timedelta(days=4),
                         effort_hours=3)],
                   now=late, horizon_end=late + timedelta(days=7), busy=[], prefs=prefs,
                   is_holiday=is_hk_public_holiday)
    assert r.horizon_start == datetime(2026, 12, 25, 0, 0, tzinfo=HK)
    assert all(not is_hk_public_holiday(b.start.date()) for b in r.blocks)
    assert r.blocks


def test_preference_orders_start_times():
    t = [task(1, at(1, 23), 1.5)]
    p = replace(PREFS, finish_buffer_hours=0)  # latest end 23:00 on day 1, so day 1 is tried first
    morning = build_plan(t, now=NOW, horizon_end=END, busy=[], prefs=replace(p, prefer="morning"))
    evening = build_plan(t, now=NOW, horizon_end=END, busy=[], prefs=replace(p, prefer="evening"))
    afternoon = build_plan(t, now=NOW, horizon_end=END, busy=[], prefs=p)
    assert morning.blocks[0].start == at(1, 9)
    assert evening.blocks[0].start == at(1, 20, 30)
    assert afternoon.blocks[0].start == at(1, 14)


def test_hash_changes_with_inputs():
    t = [task(1, at(4, 12), 3)]
    base = build_plan(t, now=NOW, horizon_end=END, busy=[], prefs=PREFS).inputs_hash
    moved = build_plan([replace(t[0], due_at=at(5, 12))], now=NOW, horizon_end=END, busy=[], prefs=PREFS)
    capped = build_plan(t, now=NOW, horizon_end=END, busy=[], prefs=replace(PREFS, max_hours_per_day=3))
    assert len({base, moved.inputs_hash, capped.inputs_hash}) == 3
