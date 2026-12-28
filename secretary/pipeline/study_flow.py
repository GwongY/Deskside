"""Study plan flow: database -> scheduler -> stored proposal -> T2 approval -> calendar file.

The scheduler (`study_plan.py`) is pure. This module loads its inputs from SQLite, keeps calendar
UIDs stable across re-plans, and approves a plan only if its inputs are still exactly the ones the
owner saw (docs/STUDY_PLAN_SPEC.md §7). Nothing here calls a model or the network.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from secretary.config import Settings
from secretary.pipeline.deadlines import is_hk_public_holiday
from secretary.pipeline.plan import parse_timetable_ics
from secretary.pipeline.study_plan import (
    Block,
    IcsEntry,
    PlanResult,
    Task,
    build_plan,
    estimate_effort,
    round_up_to_slot,
    study_plan_ics,
)
from secretary.prefs import StudyPrefs, describe_study_prefs, load_study_prefs
from secretary.store import repo

DEFAULT_DAYS = 7
MAX_DAYS = 30
PROPOSAL_MAX_AGE = timedelta(hours=6)


class StudyPlanError(Exception):
    """The plan can't be approved (out of date, already approved, or missing). Message is for the owner."""


@dataclass(frozen=True)
class Inputs:
    tasks: list[Task]
    busy: list[tuple[datetime, datetime]]
    locked: list[Block]
    prefs: StudyPrefs


def uid_for(item_id: int, seq: int) -> str:
    return f"study-{item_id}-{seq}@campus-secretary.local"


def _dt(iso: str, settings: Settings) -> datetime:
    return datetime.fromisoformat(iso).astimezone(settings.tz)


def timetable_slots(conn: sqlite3.Connection, *, start: datetime, end: datetime) -> list[tuple[datetime, datetime, str]]:
    """When the owner is busy: classes and the calendar together."""
    from secretary.pipeline import calendar_book

    return sorted(class_slots(conn, start=start, end=end) + calendar_book.busy_slots(conn, start=start, end=end))


def class_slots(conn: sqlite3.Connection, *, start: datetime, end: datetime) -> list[tuple[datetime, datetime, str]]:
    row = repo.get_timetable(conn)
    if row is None:
        return []
    days = max(1, math.ceil((end - start).total_seconds() / 86400))
    return [(s, e, label) for s, e, label in parse_timetable_ics(bytes(row["ics"]), start_dt=start, days=days)
            if e > start and s < end]


def load_inputs(conn: sqlite3.Connection, settings: Settings, *, start: datetime, end: datetime) -> Inputs:
    from secretary.pipeline.proactive import is_errand

    prefs = load_study_prefs(conn)
    done = repo.item_done_study_hours(conn)
    tasks: list[Task] = []
    for r in repo.items_due_between(conn, start=start, end=end + timedelta(seconds=1)):
        estimate, is_exam = estimate_effort(r["title"], r["weight"])
        if r["type"] == "event" and not is_exam:
            continue  # a lecture, lab or tutorial is not homework; only exam-like events get study time
        if is_errand(r):
            continue
        effort = float(r["effort_hours"]) if r["effort_hours"] is not None else estimate
        tasks.append(Task(
            item_id=int(r["id"]), title=r["title"], course=r["course"], due_at=_dt(r["due_at"], settings),
            time_known=bool(r["time_known"]), weight=r["weight"], effort_hours=effort,
            done_hours=done.get(int(r["id"]), 0.0), is_exam=is_exam,
        ))
    task_ids = {t.item_id for t in tasks}
    busy = [(s, e) for s, e, _ in timetable_slots(conn, start=start, end=end)]
    locked: list[Block] = []
    plan = repo.approved_study_plan(conn)
    if plan is not None:
        stale_items = {int(r["id"]) for r in repo.stale_study_items(conn)}
        for b in repo.study_blocks(conn, int(plan["id"])):
            s, e = _dt(b["start_at"], settings), _dt(b["end_at"], settings)
            if (b["status"] == "planned" and e > start and int(b["item_id"]) in task_ids
                    and int(b["item_id"]) not in stale_items):
                locked.append(Block(item_id=int(b["item_id"]), start=s, end=e, seq=int(b["seq"]), uid=b["uid"]))
    return Inputs(tasks=tasks, busy=busy, locked=locked, prefs=prefs)


def compute(conn: sqlite3.Connection, settings: Settings, *, start: datetime, end: datetime) -> tuple[PlanResult, Inputs]:
    inp = load_inputs(conn, settings, start=start, end=end)
    holiday = is_hk_public_holiday if inp.prefs.skip_public_holidays else None
    result = build_plan(inp.tasks, now=start, start=start, horizon_end=end, busy=inp.busy,
                        prefs=inp.prefs, locked=inp.locked, is_holiday=holiday)
    return result, inp


def _reconcile(conn: sqlite3.Connection, settings: Settings, result: PlanResult,
               start: datetime) -> list[dict[str, Any]]:
    """Give every block a calendar uid. A re-planned item reuses its earlier future uids in time
    order (SEQUENCE bumped if the time changed), so calendar apps move the event instead of adding a
    copy; earlier future uids nobody reuses are sent as cancelled."""
    previous: dict[int, list[sqlite3.Row]] = {}
    plan = repo.approved_study_plan(conn)
    if plan is not None:
        for b in repo.study_blocks(conn, int(plan["id"])):
            if b["status"] in ("planned", "stale") and _dt(b["end_at"], settings) > start:
                previous.setdefault(int(b["item_id"]), []).append(b)
    locked_uids = {b.uid for b in result.blocks if b.uid}
    rows: list[dict[str, Any]] = []
    next_seq: dict[int, int] = {}
    by_item: dict[int, list[Block]] = {}
    for b in result.blocks:
        if b.uid:
            old = next((p for p in previous.get(b.item_id, []) if p["uid"] == b.uid), None)
            rows.append({"item_id": b.item_id, "seq": b.seq, "uid": b.uid,
                         "ics_sequence": int(old["ics_sequence"]) if old else 0,
                         "start": b.start, "end": b.end, "status": "planned"})
        else:
            by_item.setdefault(b.item_id, []).append(b)
    for item_id in sorted(set(by_item) | set(previous)):
        reusable = sorted((p for p in previous.get(item_id, []) if p["uid"] not in locked_uids),
                          key=lambda p: (p["start_at"], p["id"]))
        for b in sorted(by_item.get(item_id, []), key=lambda b: b.start):
            if reusable:
                old = reusable.pop(0)
                moved = (_dt(old["start_at"], settings), _dt(old["end_at"], settings)) != (b.start, b.end)
                rows.append({"item_id": item_id, "seq": int(old["seq"]), "uid": old["uid"],
                             "ics_sequence": int(old["ics_sequence"]) + (1 if moved else 0),
                             "start": b.start, "end": b.end, "status": "planned"})
            else:
                if item_id not in next_seq:
                    next_seq[item_id] = repo.max_study_seq(conn, item_id)
                next_seq[item_id] += 1
                seq = next_seq[item_id]
                rows.append({"item_id": item_id, "seq": seq, "uid": uid_for(item_id, seq), "ics_sequence": 0,
                             "start": b.start, "end": b.end, "status": "planned"})
        for old in reusable:
            rows.append({"item_id": item_id, "seq": int(old["seq"]), "uid": old["uid"],
                         "ics_sequence": int(old["ics_sequence"]) + 1,
                         "start": _dt(old["start_at"], settings), "end": _dt(old["end_at"], settings),
                         "status": "cancelled"})
    rows.sort(key=lambda r: (r["start"], r["item_id"], r["seq"]))
    return rows


def propose(conn: sqlite3.Connection, settings: Settings, *, now: datetime, days: int = DEFAULT_DAYS) -> int:
    """Build and store a proposed plan (T0: nothing leaves the PC). Returns the plan id."""
    days = max(1, min(MAX_DAYS, int(days)))
    start = round_up_to_slot(now.astimezone(settings.tz))
    end = start + timedelta(days=days)
    result, _ = compute(conn, settings, start=start, end=end)
    rows = _reconcile(conn, settings, result, start)
    return repo.insert_study_plan(conn, horizon_start=start, horizon_end=end,
                                  inputs_hash=result.inputs_hash, blocks=rows, now=now)


def latest_proposed_plan_id(conn: sqlite3.Connection, *, now: datetime) -> int | None:
    row = conn.execute("SELECT id, created_at FROM study_plan WHERE status = 'proposed' "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    if row is None or datetime.fromisoformat(row["created_at"].replace("Z", "+00:00")) < now - PROPOSAL_MAX_AGE:
        return None
    return int(row["id"])


def _summary(row: sqlite3.Row | dict) -> str:
    course = f"[{row['course']}] " if row["course"] else ""
    return f"Study: {course}{row['title']}"


def plan_view(conn: sqlite3.Connection, settings: Settings, plan_id: int) -> dict[str, Any]:
    """JSON for the chat card, the Schedule view and Discord text. Titles are untrusted display text."""
    plan = repo.get_study_plan(conn, plan_id)
    if plan is None:
        raise StudyPlanError(f"Study plan #{plan_id} not found.")
    start, end = _dt(plan["horizon_start"], settings), _dt(plan["horizon_end"], settings)
    rows = repo.study_blocks(conn, plan_id)
    inp = load_inputs(conn, settings, start=start, end=end)
    tasks = {t.item_id: t for t in inp.tasks}
    blocks, cancelled = [], 0
    planned: dict[int, float] = {}
    for b in rows:
        if b["status"] == "cancelled":
            cancelled += 1
            continue
        s, e = _dt(b["start_at"], settings), _dt(b["end_at"], settings)
        hours = (e - s).total_seconds() / 3600
        planned[int(b["item_id"])] = planned.get(int(b["item_id"]), 0.0) + (hours if b["status"] != "skipped" else 0)
        blocks.append({"id": int(b["id"]), "item_id": int(b["item_id"]), "seq": int(b["seq"]),
                       "start": s.isoformat(), "end": e.isoformat(), "status": b["status"],
                       "title": b["title"], "course": b["course"], "hours": round(hours, 2)})
    items = []
    for t in sorted(tasks.values(), key=lambda t: (t.due_at, t.item_id)):
        need = max(t.effort_hours - t.done_hours, 0.0)
        got = planned.get(t.item_id, 0.0)
        items.append({"item_id": t.item_id, "title": t.title, "course": t.course,
                      "due_at": t.due_at.isoformat(), "time_known": t.time_known, "is_exam": t.is_exam,
                      "effort_hours": t.effort_hours, "done_hours": t.done_hours,
                      "planned_hours": round(got, 2), "shortfall_hours": round(max(need - got, 0.0), 2)})
    classes = [{"start": s.isoformat(), "end": e.isoformat(), "label": label[:80]}
               for s, e, label in timetable_slots(conn, start=start, end=end)]
    day_load: dict[str, float] = {}
    d = start.date()
    while d <= end.date():
        day_load[d.isoformat()] = 0.0
        d += timedelta(days=1)
    for b in blocks:
        if b["status"] in ("planned", "stale", "done"):
            key = b["start"][:10]
            day_load[key] = round(day_load.get(key, 0.0) + b["hours"], 2)
    return {
        "plan_id": plan_id, "status": plan["status"], "inputs_hash": plan["inputs_hash"],
        "horizon_start": start.isoformat(), "horizon_end": end.isoformat(),
        "horizon_days": max(1, round((end - start).total_seconds() / 86400)),
        "blocks": blocks, "items": items, "classes": classes, "day_load": day_load,
        "cancelled_blocks": cancelled, "max_hours_per_day": inp.prefs.max_hours_per_day,
        "prefs_text": describe_study_prefs(inp.prefs),
        "total_hours": round(sum(b["hours"] for b in blocks if b["status"] in ("planned", "stale")), 2),
    }


def plan_text(view: dict[str, Any]) -> str:
    """Plain-text plan for Discord and the chat fallback (times are already local ISO strings)."""
    lines = [f"Study plan #{view['plan_id']} ({view['status']}), {view['total_hours']:g} h over "
             f"{view['horizon_days']} days."]
    cur_day = None
    for b in view["blocks"]:
        if b["status"] in ("cancelled", "skipped"):
            continue
        s, e = datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])
        day = s.strftime("%a %d %b")
        if day != cur_day:
            lines.append(day)
            cur_day = day
        course = f"[{b['course']}] " if b["course"] else ""
        mark = {"done": " (done)", "stale": " (out of date)"}.get(b["status"], "")
        lines.append(f"  {s:%H:%M}–{e:%H:%M} {course}{b['title']}{mark}")
    short = [i for i in view["items"] if i["shortfall_hours"] > 0]
    for i in short:
        course = f"[{i['course']}] " if i["course"] else ""
        lines.append(f"Not enough time: {course}{i['title']} needs {i['shortfall_hours']:g} h more before "
                     f"{datetime.fromisoformat(i['due_at']):%a %d %b %H:%M}.")
    if not view["blocks"] and not short:
        lines.append("Nothing to plan: no deadlines in this window.")
    if view["cancelled_blocks"]:
        lines.append(f"Removes {view['cancelled_blocks']} earlier block(s) from your calendar.")
    return "\n".join(lines)


def describe_for_approval(conn: sqlite3.Connection, settings: Settings, plan_id: int) -> str:
    view = plan_view(conn, settings, plan_id)
    n = sum(1 for b in view["blocks"] if b["status"] == "planned")
    text = f"Add study plan #{plan_id} to your calendar: {n} study block(s), {view['total_hours']:g} h"
    if view["cancelled_blocks"]:
        text += f", and remove {view['cancelled_blocks']} earlier block(s)"
    return text + " (.ics file, nothing is sent)"


def approve(conn: sqlite3.Connection, settings: Settings, *, plan_id: int, signed_hash: str,
            now: datetime, approval_token_id: str = "") -> tuple[str, bytes]:
    """Run only after the T2 token was verified. Recompute the plan's inputs from the current
    database; if anything changed since the owner saw the card, refuse. Returns (filename, ics)."""
    plan = repo.get_study_plan(conn, plan_id)
    if plan is None:
        raise StudyPlanError(f"Study plan #{plan_id} not found.")
    if plan["status"] != "proposed":
        raise StudyPlanError(f"Study plan #{plan_id} is already {plan['status']}. Ask me for a new plan.")
    start, end = _dt(plan["horizon_start"], settings), _dt(plan["horizon_end"], settings)
    result, _ = compute(conn, settings, start=start, end=end)
    if not signed_hash or signed_hash != plan["inputs_hash"] or result.inputs_hash != plan["inputs_hash"]:
        raise StudyPlanError("Your plan is out of date: a deadline, a finished block, your timetable or your "
                             "study settings changed. Ask me to plan again.")
    rows = repo.study_blocks(conn, plan_id)
    counts: dict[int, int] = {}
    for r in rows:
        if r["status"] != "cancelled":
            counts[int(r["item_id"])] = counts.get(int(r["item_id"]), 0) + 1
    entries = []
    index: dict[int, int] = {}
    for r in rows:
        cancelled = r["status"] == "cancelled"
        desc = ""
        if not cancelled:
            index[int(r["item_id"])] = index.get(int(r["item_id"]), 0) + 1
            due = _dt(r["due_at"], settings) if r["due_at"] else None
            due_text = (due.strftime("%a %d %b %H:%M") if r["time_known"] else due.strftime("%a %d %b")) if due else "?"
            desc = (f"Planned by Campus Secretary for the deadline on {due_text}. "
                    f"Block {index[int(r['item_id'])]} of {counts[int(r['item_id'])]}.")
        entries.append(IcsEntry(uid=r["uid"], sequence=int(r["ics_sequence"]),
                                start=_dt(r["start_at"], settings), end=_dt(r["end_at"], settings),
                                summary=_summary(r), description=desc, cancelled=cancelled))
    ics = study_plan_ics(entries, now=now)
    action_id = repo.create_action(conn, kind="export_study_plan", payload={
        "plan_id": plan_id, "inputs_hash": plan["inputs_hash"], "blocks": len(entries),
        "approval_token_id": approval_token_id}, proposed_at=now)
    if not repo.approve_study_plan(conn, plan_id, action_id=action_id, now=now):
        raise StudyPlanError(f"Study plan #{plan_id} was approved elsewhere already.")
    repo.decide_action(conn, action_id, "approved", decided_at=now, result="study plan .ics sent to owner")
    repo.append_audit_chain(conn, run_id=approval_token_id or f"action-{action_id}", node_name="export_study_plan",
                            tier="T2", now=now)
    conn.commit()
    return f"study-plan-{plan_id}.ics", ics


def today_blocks(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> list[dict[str, Any]]:
    """Blocks of the approved plan that start today (local), for the digest and check-off."""
    plan = repo.approved_study_plan(conn)
    if plan is None:
        return []
    local = now.astimezone(settings.tz)
    out = []
    for b in repo.study_blocks(conn, int(plan["id"])):
        s = _dt(b["start_at"], settings)
        if s.date() == local.date() and b["status"] in ("planned", "stale", "done"):
            out.append({"id": int(b["id"]), "start": s, "end": _dt(b["end_at"], settings),
                        "title": b["title"], "course": b["course"], "status": b["status"]})
    return out


def today_lines(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> list[str]:
    lines = []
    for b in today_blocks(conn, settings, now=now):
        course = f"[{b['course']}] " if b["course"] else ""
        tail = " (done)" if b["status"] == "done" else ""
        lines.append(f"{b['start']:%H:%M}–{b['end']:%H:%M} {course}{b['title']}{tail} (block #{b['id']})")
    return lines


def replan_notice(conn: sqlite3.Connection) -> str | None:
    rows = repo.stale_study_items(conn)
    if not rows:
        return None
    names = ", ".join((f"[{r['course']}] " if r["course"] else "") + r["title"] for r in rows[:3])
    more = f" and {len(rows) - 3} more" if len(rows) > 3 else ""
    return f"Your study plan changed ({names}{more}). Say \"plan my week\" in the chat, or run /plan, to re-plan."


def save_timetable_upload(conn: sqlite3.Connection, settings: Settings, data: bytes, *, now: datetime) -> str:
    """Store the owner's class timetable (.ics). Raises ValueError with an owner-facing reason.
    Class names are display text only: they never reach the model."""
    if not data:
        raise ValueError("the file is empty")
    if len(data) > repo.TIMETABLE_MAX_BYTES:
        raise ValueError("the file is larger than 512 KB")
    text = data.decode("utf-8", errors="replace")
    if "BEGIN:VCALENDAR" not in text:
        raise ValueError("that is not a calendar (.ics) file")
    event_count = text.count("BEGIN:VEVENT")
    if event_count < 1:
        raise ValueError("the calendar has no events")
    local = now.astimezone(settings.tz)
    upcoming = parse_timetable_ics(data, start_dt=local, days=28)
    repo.save_timetable(conn, data, event_count=event_count, now=now)
    repo.mark_study_plan_stale(conn, now=now)
    if not upcoming:
        return (f"Saved {event_count} calendar event(s), but none fall in the next 4 weeks. "
                "Check that it is this term's timetable.")
    s, _, label = upcoming[0]
    return f"Saved {event_count} class event(s). Next one: {s:%a %d %b %H:%M} {label[:60]}."


def dashboard_state(conn: sqlite3.Connection, settings: Settings, *, now: datetime) -> dict[str, Any]:
    """GET /api/study-plan: the approved plan, today's blocks, the re-plan notice and the settings."""
    from dataclasses import asdict

    plan = repo.approved_study_plan(conn)
    tt = repo.get_timetable(conn)
    prefs = load_study_prefs(conn)
    p = asdict(prefs)
    p["window_start"] = prefs.window_start.strftime("%H:%M")
    p["window_end"] = prefs.window_end.strftime("%H:%M")
    p["study_days"] = list(prefs.study_days)
    return {
        "approved": plan_view(conn, settings, int(plan["id"])) if plan is not None else None,
        "today": [{**b, "start": b["start"].isoformat(), "end": b["end"].isoformat()}
                  for b in today_blocks(conn, settings, now=now)],
        "replan_notice": replan_notice(conn),
        "prefs": p,
        "prefs_text": describe_study_prefs(prefs),
        "timetable": ({"event_count": int(tt["event_count"]), "uploaded_at": tt["uploaded_at"]}
                      if tt is not None else None),
    }
