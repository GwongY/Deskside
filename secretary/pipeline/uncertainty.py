"""When the agent is not sure about an item (docs/PRIVACY_PROOF_SPEC.md B3). Code only, no model.

`assess` reads SQLite and returns the reasons the owner should check the source. Each reason is one fixed
plain sentence, so nothing a mail says can end up in them. An item with no reason is 'sure'.

Reasons:
- relative_date: the date is not written in the evidence quote (it was worked out from words like "next Friday")
- no_time: no clock time was given, so the agent assumed the end of the day
- low_authority: the only source is a student-society or unknown sender
- low_confidence: the model's own confidence is below 0.7
- conflict: another source gives a different date
- mail_warning: the message it came from has an open medium or high warning
- moved_by_lower: the date was moved by a source of lower standing than the original
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from secretary.pipeline import deadlines
from secretary.pipeline.extract import _date_explicitly_in_text

CONFIDENCE_FLOOR = 0.7
REASONS = {
    "relative_date": "The date was worked out from words like \"next Friday\", it is not written as a date.",
    "no_time": "No time was given, so I assumed the end of the day.",
    "low_authority": "The only source is a student society or an unknown sender.",
    "low_confidence": "I was not very confident when I read it.",
    "conflict": "Another source gives a different date.",
    "mail_warning": "The message it came from has a warning.",
    "moved_by_lower": "The date was moved by a source with less standing than the original.",
}


@dataclass(frozen=True)
class Uncertainty:
    level: str  # 'sure' | 'check'
    reasons: list[str] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"level": self.level, "reasons": list(self.reasons), "codes": list(self.codes)}


SURE = Uncertainty("sure")


def _corroborated(conn: sqlite3.Connection, row: sqlite3.Row) -> bool:
    """Another message of at least department standing talks about the same task."""
    course = (row["course"] or "").strip().casefold()
    for o in conn.execute(
        """SELECT i.title, i.course, s.kind AS kind, s.name AS name FROM item i
           JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id
           WHERE i.id != ? AND i.raw_item_id != ? AND i.suspicious = 0 AND i.type != 'noise'
             AND COALESCE(LOWER(TRIM(i.course)), '') = ?""", (row["id"], row["raw_item_id"], course)):
        if (deadlines.classify_source_authority(o["kind"], o["name"]) >= deadlines.AUTHORITY_DEPARTMENT
                and deadlines.same_task(row["title"], row["course"], o["title"], o["course"])):
            return True
    return False


def assess(conn: sqlite3.Connection, item_id: int, *, tz: ZoneInfo | None = None) -> Uncertainty:
    tz = tz or deadlines._HK
    row = conn.execute(
        """SELECT i.*, s.kind AS source_kind, s.name AS source_name FROM item i
           JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id WHERE i.id = ?""",
        (item_id,)).fetchone()
    if row is None:
        return SURE
    codes: list[str] = []
    auth = deadlines.classify_source_authority(row["source_kind"], row["source_name"])
    group = repo_group(row)
    dated = row["due_at"] is not None and row["type"] in ("deadline", "event", "opportunity", "mark")

    if dated and group not in ("lms", "timetable"):
        local = datetime.fromisoformat(row["due_at"]).astimezone(tz).date()
        if not _date_explicitly_in_text(local, row["evidence_quote"] or ""):
            codes.append("relative_date")
    if dated and not row["time_known"]:
        codes.append("no_time")
    if auth < deadlines.AUTHORITY_DEPARTMENT and not _corroborated(conn, row):
        codes.append("low_authority")
    if float(row["confidence"]) < CONFIDENCE_FLOOR:
        codes.append("low_confidence")
    if deadlines.find_conflicts(conn, item_id, tz=tz):
        codes.append("conflict")
    if conn.execute("SELECT 1 FROM mail_warning WHERE raw_item_id = ? AND severity IN ('medium','high') "
                    "AND dismissed_at IS NULL LIMIT 1", (row["raw_item_id"],)).fetchone():
        codes.append("mail_warning")
    if row["previous_due_at"] and _moved_by_lower(conn, row, auth):
        codes.append("moved_by_lower")
    if not codes:
        return SURE
    return Uncertainty("check", [REASONS[c] for c in codes], codes)


def repo_group(row: sqlite3.Row) -> str:
    from secretary.store import repo  # lazy: keeps this module's import cost small

    return repo.source_display_label(row["source_kind"], row["source_name"])[1]


def _moved_by_lower(conn: sqlite3.Connection, row: sqlite3.Row, new_auth: int) -> bool:
    """The item it replaced came from a source with more standing than this one."""
    for old in conn.execute(
        """SELECT i.title, i.course, s.kind AS kind, s.name AS name FROM item i
           JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id
           WHERE i.id != ? AND i.due_at = ? AND i.status = 'superseded'""", (row["id"], row["previous_due_at"])):
        if deadlines.same_task(row["title"], row["course"], old["title"], old["course"]) \
                and deadlines.classify_source_authority(old["kind"], old["name"]) > new_auth:
            return True
    return False


def check_ids(conn: sqlite3.Connection, item_ids: list[int], *, tz: ZoneInfo | None = None) -> set[int]:
    """The ids among `item_ids` the agent is unsure about."""
    return {i for i in item_ids if assess(conn, i, tz=tz).level == "check"}
