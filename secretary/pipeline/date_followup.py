"""Follow up tasks that were announced without a date ("Final quiz, see Canvas"). Code only, no model.

A task with no date is not forgotten: after every collection it is compared with the dated tasks read from the course
sites (assignments, calendar, planner, later announcements). When exactly one date fits, the dated task takes its place;
until then it is listed in the digest as still without a date. Nothing is guessed: two possible dates mean no answer yet.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta

from secretary.pipeline.deadlines import _STOP, _identifiers, _tokens, same_task
from secretary.store import repo

_GRADED_RE = re.compile(
    r"\b(?:tests?|exam\w*|quiz(?:zes)?|mid-?terms?|assessments?|presentations?|viva|orals?)\b|測驗|考試|小測|默書|匯報|口試",
    re.IGNORECASE,
)
_WORK_RE = re.compile(
    r"\b(?:reports?|assignments?|homework|projects?|essays?|papers?|worksheets?|problem\s+sets?|journals?|proposals?|drafts?|exercises?|"
    r"pre-?labs?|forms?|slides|posters?|portfolio|fees?|payments?|reflections?|logbooks?|dissertation|thesis)\b"
    r"|報告|功課|作業|習作|論文|計劃書|日誌|專題|表格|費用",
    re.IGNORECASE,
)

FOLLOW_DAYS = 120  # about one term
SHOW_DAYS = 30  # after a month without a date it leaves the digest, but is still followed up
LMS_KINDS = ("canvas", "blackboard", "moodle", "web")
_SITE_RE = re.compile(r"\b(?:canvas|blackboard|moodle|learn@\w+|brightspace)\b", re.IGNORECASE)
_CODE_RE = re.compile(r"\b[A-Z]{2,5}\s?\d{3,4}[A-Z]?\b")
_OTHER_RE = re.compile(r"\b(?:make-?up|practice|practise|mock|sample|past|trial|demo|resit|supplementary|solutions?|review)\b|補考|模擬",
                       re.IGNORECASE)
_SELECT = """SELECT i.*, r.title AS subject, COALESCE(r.received_at, r.fetched_at) AS seen_at,
                    s.id AS source_id, s.kind AS source_kind, s.name AS source_name
             FROM item i JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id
             WHERE i.status = 'active' AND i.suspicious = 0 AND s.kind != 'decoy'"""


def waiting_items(conn: sqlite3.Connection, *, now: datetime, days: int = FOLLOW_DAYS) -> list[sqlite3.Row]:
    """Active tasks with no date that come from a course site or name one, newest first."""
    rows = conn.execute(_SELECT + """ AND i.due_at IS NULL AND i.type IN ('deadline', 'event', 'announcement')
                                      AND COALESCE(r.received_at, r.fetched_at) >= ? ORDER BY i.id DESC""",
                        (repo.utc_iso(now - timedelta(days=days)),)).fetchall()
    out = []
    for r in rows:
        if r["type"] != "deadline" and not (_GRADED_RE.search(r["title"]) or _WORK_RE.search(r["title"])):
            continue  # an announcement or event counts only when it names a test or a piece of work
        if r["source_kind"] in LMS_KINDS or _SITE_RE.search(f"{r['subject']} {r['evidence_quote']}"):
            out.append(r)
    return out


def _codes(row: sqlite3.Row) -> set[str]:
    return {re.sub(r"\s", "", c) for c in _CODE_RE.findall(f"{row['course'] or ''} {row['source_name']}")}


def _same_course(a: sqlite3.Row, b: sqlite3.Row) -> bool:
    """By course code; without one on both sides, by the course page both came from (a source of Canvas, Blackboard or
    Moodle is one course, a general website is not)."""
    ca, cb = _codes(a), _codes(b)
    if ca and cb:
        return bool(ca & cb)
    return a["source_id"] == b["source_id"] and a["source_kind"] != "web" and not a["source_name"].endswith(":General")


def _bare(title: str) -> str:
    return _CODE_RE.sub(" ", title)


def _same(waiting: sqlite3.Row, dated: sqlite3.Row) -> bool:
    if not _same_course(waiting, dated):
        return False
    a, b = _bare(waiting["title"]), _bare(dated["title"])
    if bool(_OTHER_RE.search(a)) != bool(_OTHER_RE.search(b)):
        return False
    if same_task(a, "same", b, "same"):
        return True
    ta, tb = _tokens(a), _tokens(b)
    wa, wb = set(ta) - _STOP, set(tb) - _STOP
    # "Final quiz" is "Final quiz (Online, Canvas)", but one shared word is never enough
    return _identifiers(ta) == _identifiers(tb) and min(len(wa), len(wb)) >= 2 and (wa <= wb or wb <= wa)


def _other_group(waiting: sqlite3.Row, dated: sqlite3.Row) -> bool:
    """The same task with a label the waiting one lacks ("Final quiz (Group B)"): the date may differ by group."""
    ta, tb = _tokens(_bare(waiting["title"])), _tokens(_bare(dated["title"]))
    return (_same_course(waiting, dated) and set(ta) - _STOP <= set(tb) - _STOP and _identifiers(ta) < _identifiers(tb)
            and any(i.startswith(("group:", "section:")) for i in _identifiers(tb)))


def follow_up(conn: sqlite3.Connection, *, now: datetime) -> dict[str, int]:
    """Give each waiting task its date when the course sites now show exactly one. Returns counts only."""
    waiting = waiting_items(conn, now=now)
    if not waiting:
        return {"waiting": 0, "found": 0}
    dated = conn.execute(
        _SELECT + f""" AND i.due_at IS NOT NULL AND i.type IN ('deadline', 'event')
                       AND s.kind IN ({','.join('?' * len(LMS_KINDS))})""", LMS_KINDS).fetchall()
    found = 0
    for w in waiting:
        seen = datetime.fromisoformat(w["seen_at"])
        later = [d for d in dated if d["raw_item_id"] != w["raw_item_id"]
                 and datetime.fromisoformat(d["due_at"]) >= seen - timedelta(days=1)]
        fits = [d for d in later if _same(w, d)]
        if not fits or any(_other_group(w, d) for d in later) or len({d["due_at"] for d in fits}) != 1:
            continue
        conn.execute("UPDATE item SET status = 'superseded' WHERE id = ? AND status = 'active'", (w["id"],))
        conn.execute("UPDATE item SET effort_hours = COALESCE(effort_hours, ?) WHERE id = ?",
                     (w["effort_hours"], fits[0]["id"]))
        repo.audit(conn, "deadlines", "missing_date_found",
                   {"item_id": int(w["id"]), "dated_item_id": int(fits[0]["id"])}, now=now, commit=False)
        found += 1
    conn.commit()
    return {"waiting": len(waiting) - found, "found": found}
