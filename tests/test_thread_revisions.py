"""Phase 1 tests: thread revisions, source authority hierarchy, and HK public holiday working days."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from secretary.domain import ItemRow
from secretary.pipeline.deadlines import (
    AUTHORITY_COORDINATOR,
    AUTHORITY_DEPARTMENT,
    AUTHORITY_LMS,
    AUTHORITY_STUDENT_ORG,
    add_hk_working_days,
    classify_source_authority,
    is_hk_public_holiday,
    is_hk_working_day,
    record_move_if_any,
    resolve_relative_working_days,
)
from secretary.store import repo

TZ = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 11, 18, 9, 0, tzinfo=TZ)


def test_source_authority_ranking():
    assert classify_source_authority("canvas", "Canvas ABCT2326") == AUTHORITY_LMS
    assert classify_source_authority("blackboard", "Blackboard RS1010") == AUTHORITY_LMS
    assert classify_source_authority("outlook", "Course Coordinator <coord@polyu.edu.hk>") == AUTHORITY_COORDINATOR
    assert classify_source_authority("outlook", "Academic Registry <ar.dept@polyu.edu.hk>") == AUTHORITY_DEPARTMENT
    assert classify_source_authority("outlook", "Computing Society <club@external.org>") == AUTHORITY_STUDENT_ORG
    assert AUTHORITY_LMS > AUTHORITY_COORDINATOR > AUTHORITY_DEPARTMENT > AUTHORITY_STUDENT_ORG


def test_lower_authority_cannot_overwrite_lms_deadline_and_logs_conflict(conn):
    lms_src = repo.upsert_source(conn, "canvas", "Canvas ABCT2326")
    lms_raw, _ = repo.insert_raw_item(
        conn, source_id=lms_src, external_id="lms-1", title="Lab 2",
        body_text="Lab 2 due 2026-12-01 23:59", url=None, fetched_at=NOW, label="simulated",
    )
    lms_item = ItemRow(
        type="deadline", title="Lab 2", course="ABCT2326",
        due_at=datetime(2026, 12, 1, 23, 59, tzinfo=TZ), time_known=True,
        evidence_quote="Lab 2 due 2026-12-01 23:59",
    )
    lms_id = repo.insert_item(conn, lms_raw, lms_item, now=NOW)

    org_src = repo.upsert_source(conn, "outlook", "outlook:student-club@external.org")
    org_raw, _ = repo.insert_raw_item(
        conn, source_id=org_src, external_id="org-1", title="Lab 2 moved",
        body_text="Lab 2 moved to 2026-12-05", url=None, fetched_at=NOW, label="simulated",
    )
    org_item = ItemRow(
        type="deadline", title="Lab 2", course="ABCT2326",
        due_at=datetime(2026, 12, 5, 0, 0, tzinfo=TZ), time_known=False,
        evidence_quote="Lab 2 moved to 2026-12-05",
    )
    org_id = repo.insert_item(conn, org_raw, org_item, now=NOW)

    moved = record_move_if_any(conn, raw_item_id=org_raw, new_item_id=org_id, item=org_item, now=NOW)
    conn.commit()
    assert moved is False

    lms_row = conn.execute("SELECT status FROM item WHERE id = ?", (lms_id,)).fetchone()
    assert lms_row["status"] == "active"
    assert repo.list_item_revisions(conn, org_id) == []
    conflict = conn.execute("SELECT detail FROM audit WHERE event = 'authority_conflict_with_lms'").fetchone()
    assert conflict is not None


def test_equal_or_higher_authority_records_item_revision_with_split_date_time(conn):
    coord_src = repo.upsert_source(conn, "outlook", "outlook:coordinator@polyu.edu.hk")
    raw1, _ = repo.insert_raw_item(
        conn, source_id=coord_src, external_id="c-1", title="Essay",
        body_text="Essay due 2026-12-01", url=None, fetched_at=NOW, label="simulated",
    )
    old_item = ItemRow(
        type="deadline", title="Essay", course="RS1010",
        due_at=datetime(2026, 12, 1, 0, 0, tzinfo=TZ), time_known=False,
        evidence_quote="Essay due 2026-12-01",
    )
    old_id = repo.insert_item(conn, raw1, old_item, now=NOW)

    lms_src = repo.upsert_source(conn, "canvas", "Canvas RS1010")
    raw2, _ = repo.insert_raw_item(
        conn, source_id=lms_src, external_id="c-2", title="Essay extended",
        body_text="Essay extended to 2026-12-08 23:59", url=None, fetched_at=NOW, label="simulated",
    )
    new_item = ItemRow(
        type="deadline", title="Essay", course="RS1010",
        due_at=datetime(2026, 12, 8, 23, 59, tzinfo=TZ), time_known=True,
        evidence_quote="Essay extended to 2026-12-08 23:59",
    )
    new_id = repo.insert_item(conn, raw2, new_item, now=NOW)

    moved = record_move_if_any(conn, raw_item_id=raw2, new_item_id=new_id, item=new_item, now=NOW)
    conn.commit()
    assert moved is True

    revs = repo.list_item_revisions(conn, new_id)
    assert len(revs) == 1
    rev = revs[0]
    assert rev["prev_due_date"] == "2026-12-01"
    assert rev["prev_due_time"] is None  # time_known was False
    assert rev["new_due_date"] == "2026-12-08"
    assert rev["new_due_time"] == "23:59"
    assert rev["source_authority"] == AUTHORITY_LMS
    assert conn.execute("SELECT status FROM item WHERE id = ?", (old_id,)).fetchone()["status"] == "superseded"


def test_hk_public_holidays_and_working_day_calculations():
    # 2026-04-03 Good Friday, 2026-04-04 Sat, 2026-04-05 Ching Ming, 2026-04-06 Easter Mon, 2026-04-07 Ching Ming observed
    assert is_hk_public_holiday(date(2026, 4, 3)) is True
    assert is_hk_public_holiday(date(2026, 4, 6)) is True
    assert is_hk_public_holiday(date(2026, 4, 7)) is True
    assert is_hk_working_day(date(2026, 4, 3)) is False
    assert is_hk_working_day(date(2026, 4, 8)) is True

    # Starting Thu 2026-04-02, +1 HK working day skips Apr 3-7 -> Wed 2026-04-08
    assert add_hk_working_days(date(2026, 4, 2), 1) == date(2026, 4, 8)
    assert resolve_relative_working_days("Please submit within 3 working days.", date(2026, 4, 2)) == date(2026, 4, 10)
    assert resolve_relative_working_days("請於2個工作天內遞交表格", date(2026, 4, 2)) == date(2026, 4, 9)
