"""T2 human-in-the-loop actions: `.ics` calendar export and text-only email drafts.

Safety invariants:
- T3 irreversible actions (sending mail, submitting forms, payments) are strictly forbidden.
- Every T2 action must be explicitly `approved` in the `action` table before execution.
- `.ics` export never invents a clock time: if `time_known` is False, emits an all-day DATE event.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from secretary.domain import ItemRow
from secretary.store import proactive_repo, repo

ALLOWED_T2_KINDS = frozenset({"export_ics", "draft_email"})


def _ics_escape(text: str) -> str:
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def _safe_filename(title: str, item_id: int) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", title).strip("_").lower()[:36] or "event"
    return f"item_{item_id}_{slug}.ics"


def build_ics_bytes(
    *,
    uid: str,
    title: str,
    course: str | None,
    due_at: datetime,
    time_known: bool,
    evidence_quote: str,
    now: datetime,
) -> bytes:
    """Build a valid RFC 5545 VCALENDAR file without inventing a clock time."""
    summary = f"[{course}] {title}" if course else title
    dtstamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if time_known:
        start_utc = due_at.astimezone(timezone.utc)
        end_utc = start_utc + timedelta(minutes=30)
        dt_lines = [
            f"DTSTART:{start_utc.strftime('%Y%m%dT%H%M%SZ')}",
            f"DTEND:{end_utc.strftime('%Y%m%dT%H%M%SZ')}",
        ]
    else:
        d = due_at.date()
        dt_lines = [
            f"DTSTART;VALUE=DATE:{d.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{(d + timedelta(days=1)).strftime('%Y%m%d')}",
        ]

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Campus Secretary Agent//Local T2 Export//EN",
        "BEGIN:VEVENT",
        f"UID:{uid}@campus-secretary.local",
        f"DTSTAMP:{dtstamp}",
        *dt_lines,
        f"SUMMARY:{_ics_escape(summary)}",
        f"DESCRIPTION:{_ics_escape('Evidence: ' + evidence_quote)}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def build_question_draft(
    *,
    title: str,
    course: str | None,
    due_at: str | None,
    evidence_quote: str,
    student_profile: Mapping[str, str] | None = None,
) -> str:
    """Return a text-only clarification email draft (never sent automatically)."""
    subj_prefix = f"[{course}] " if course else ""
    student_name = (student_profile or {}).get("name", "Student")
    student_id = (student_profile or {}).get("student_id", "")
    sig = f"{student_name} ({student_id})" if student_id else student_name
    due_line = f" (currently listed as {due_at})" if due_at else ""
    return (
        f"Subject: {subj_prefix}Quick question regarding {title}\n\n"
        f"Dear Instructor,\n\n"
        f"I am writing to clarify a detail about {title}{due_line}.\n"
        f"Reference from the notice: \"{evidence_quote[:180]}\"\n\n"
        f"[Insert your specific question here]\n\n"
        f"Best regards,\n"
        f"{sig}"
    )


def propose_ics_action(
    conn: sqlite3.Connection,
    *,
    item_id: int,
    item: ItemRow,
    now: datetime,
    commit: bool = False,
) -> int | None:
    """Propose a pending T2 `.ics` export action for any dated deadline or event."""
    if item.type not in ("deadline", "event") or item.due_at is None:
        return None
    payload = {
        "item_id": item_id,
        "title": item.title,
        "course": item.course,
        "due_at": item.due_at.isoformat(),
        "time_known": item.time_known,
        "evidence_quote": item.evidence_quote,
    }
    return proactive_repo.propose_action(conn, kind="export_ics", payload=payload, now=now, commit=commit)


def execute_approved_action(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    now: datetime,
    student_profile: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Execute a T2 action ONLY after explicit owner approval."""
    row = proactive_repo.get_action(conn, action_id)
    if not row:
        raise ValueError(f"Action #{action_id} not found")
    kind = str(row["kind"])
    if kind not in ALLOWED_T2_KINDS:
        raise PermissionError(f"Action kind '{kind}' is forbidden by T2 safety policy")
    if row["decision"] != "approved":
        raise PermissionError(f"Action #{action_id} is '{row['decision']}', not approved")

    payload = json.loads(row["payload_json"])
    if kind == "export_ics":
        due_at = datetime.fromisoformat(payload["due_at"])
        ics_bytes = build_ics_bytes(
            uid=f"action-{action_id}-item-{payload.get('item_id', 0)}",
            title=str(payload["title"]),
            course=payload.get("course"),
            due_at=due_at,
            time_known=bool(payload.get("time_known", False)),
            evidence_quote=str(payload.get("evidence_quote", "")),
            now=now,
        )
        filename = _safe_filename(str(payload["title"]), int(payload.get("item_id", action_id)))
        proactive_repo.mark_action_executed(conn, action_id, result=f"exported:{filename}", now=now)
        repo.audit(conn, "owner", "t2_executed", {"action_id": action_id, "kind": kind, "file": filename}, now=now)
        return {"kind": kind, "filename": filename, "ics_bytes": ics_bytes}

    draft_text = build_question_draft(
        title=str(payload["title"]),
        course=payload.get("course"),
        due_at=payload.get("due_at"),
        evidence_quote=str(payload.get("evidence_quote", "")),
        student_profile=student_profile,
    )
    proactive_repo.mark_action_executed(conn, action_id, result="draft_generated", now=now)
    repo.audit(conn, "owner", "t2_executed", {"action_id": action_id, "kind": kind}, now=now)
    return {"kind": kind, "draft_text": draft_text}
