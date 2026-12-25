"""SQLite operations for owner-approved skills (SKILL.md).

Database is the only source: the app never loads skills from a folder.
Every save/edit verifies the full SKILL.md text and its sha256 against `parse_skill_md`.
All changes record audit, audit_chain, and 7-day undo entries.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from secretary import undo
from secretary.skills.format import (
    MAX_ACTIVE_SKILLS,
    SkillFormatError,
    format_skill_md,
    parse_skill_md,
    skill_sha256,
)
from secretary.store import repo


def list_skills(conn: sqlite3.Connection, *, enabled_only: bool = False) -> list[dict[str, Any]]:
    try:
        rows = repo.list_skills(conn, enabled_only=enabled_only)
    except sqlite3.OperationalError:  # older DB opened before table exists
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["enabled"] = bool(d["enabled"])
        d["full_text"] = format_skill_md(d["name"], d["description"], d["body"])
        out.append(d)
    return out


def get_skill(conn: sqlite3.Connection, skill_id: int) -> dict[str, Any] | None:
    r = repo.get_skill(conn, int(skill_id))
    if r is None or r["removed_at"] is not None:
        return None
    d = dict(r)
    d["enabled"] = bool(d["enabled"])
    d["full_text"] = format_skill_md(d["name"], d["description"], d["body"])
    return d


def find_active_by_name(conn: sqlite3.Connection, name: str) -> dict[str, Any] | None:
    r = repo.get_active_skill_by_name(conn, name.strip().lower())
    if r is None:
        return None
    d = dict(r)
    d["enabled"] = bool(d["enabled"])
    d["full_text"] = format_skill_md(d["name"], d["description"], d["body"])
    return d


def save_approved_skill(
    conn: sqlite3.Connection,
    *,
    skill_text: str,
    expected_sha256: str,
    now: datetime,
    skill_id: int | None = None,
) -> tuple[bool, int | None, str]:
    """Save or update a skill only when `skill_text` is valid and matches `expected_sha256`."""
    if not isinstance(skill_text, str) or not isinstance(expected_sha256, str):
        return False, None, "Invalid skill payload."
    actual_sha = skill_sha256(skill_text)
    if actual_sha != expected_sha256:
        return False, None, "The skill text no longer matches what was signed, so I did not save it."
    try:
        parsed = parse_skill_md(skill_text)
    except SkillFormatError as exc:
        return False, None, str(exc)

    if skill_id is not None:
        existing = repo.get_skill(conn, int(skill_id))
        if existing is None or existing["removed_at"] is not None:
            return False, None, "That skill no longer exists."
        conflict = repo.get_active_skill_by_name(conn, parsed.name)
        if conflict is not None and int(conflict["id"]) != int(skill_id):
            return False, None, f"Another active skill is already named '{parsed.name}'."
        tr = undo.begin(conn, "skill_change", {"skill_id": int(skill_id)})
        repo.update_skill(
            conn, int(skill_id), name=parsed.name, description=parsed.description,
            body=parsed.body, sha256=actual_sha,
        )
        conn.commit()
        repo.audit(conn, "owner", "skill_updated",
                   {"skill_id": int(skill_id), "name": parsed.name, "sha256": actual_sha}, now=now)
        undo.finish(tr, conn, now=now)
        repo.append_audit_chain(conn, run_id=f"skill-{skill_id}", node_name="skill_updated", tier="T2", status="ok", now=now)
        return True, int(skill_id), f"Updated skill '{parsed.name}'. It stays on this PC."

    if repo.get_active_skill_by_name(conn, parsed.name) is not None:
        return False, None, f"An active skill named '{parsed.name}' already exists."
    if repo.count_active_skills(conn) >= MAX_ACTIVE_SKILLS:
        return False, None, f"You already have {MAX_ACTIVE_SKILLS} active skills. Remove one before adding another."

    sid = repo.insert_skill(
        conn, name=parsed.name, description=parsed.description, body=parsed.body,
        sha256=actual_sha, now=now, origin="own", source_url="",
    )
    conn.commit()
    repo.audit(conn, "owner", "skill_saved", {"skill_id": sid, "name": parsed.name, "sha256": actual_sha}, now=now)
    after = undo.read_state(conn, "skill_change", {"skill_id": sid})
    before = {"skill_id": sid, "exists": False}
    last = conn.execute("SELECT MAX(id) AS m FROM audit").fetchone()
    if after is not None:
        undo.record(conn, "skill_change", before, after, audit_id=last["m"] if last else None, now=now)
    repo.append_audit_chain(conn, run_id=f"skill-{sid}", node_name="skill_saved", tier="T2", status="ok", now=now)
    return True, sid, f"Saved skill '{parsed.name}'. It stays on this PC."


def set_enabled(conn: sqlite3.Connection, skill_id: int, enabled: bool, *, now: datetime) -> bool:
    row = repo.get_skill(conn, int(skill_id))
    if row is None or row["removed_at"] is not None:
        return False
    tr = undo.begin(conn, "skill_change", {"skill_id": int(skill_id)})
    repo.set_skill_enabled(conn, int(skill_id), enabled)
    conn.commit()
    repo.audit(conn, "owner", "skill_toggled",
               {"skill_id": int(skill_id), "name": row["name"], "enabled": bool(enabled)}, now=now)
    undo.finish(tr, conn, now=now)
    repo.append_audit_chain(conn, run_id=f"skill-{skill_id}", node_name="skill_toggled", tier="T1", status="ok", now=now)
    return True


def remove_skill(conn: sqlite3.Connection, skill_id: int, *, now: datetime) -> bool:
    row = repo.get_skill(conn, int(skill_id))
    if row is None or row["removed_at"] is not None:
        return False
    tr = undo.begin(conn, "skill_change", {"skill_id": int(skill_id)})
    repo.remove_skill(conn, int(skill_id), now=now)
    conn.commit()
    repo.audit(conn, "owner", "skill_removed", {"skill_id": int(skill_id), "name": row["name"]}, now=now)
    undo.finish(tr, conn, now=now)
    repo.append_audit_chain(conn, run_id=f"skill-{skill_id}", node_name="skill_removed", tier="T1", status="ok", now=now)
    return True


def list_text(conn: sqlite3.Connection, lang: str = "en", *, minimal: bool = False) -> str:
    rows = list_skills(conn)
    if minimal:
        n = len(rows)
        return f"已儲存 {n} 個技能。" if lang == "zh-HK" else f"{n} saved skill{'s' if n != 1 else ''}."
    if not rows:
        return ("你而家未有儲存任何 skill。喺電腦版講「整個 skill：…」就可以建立。" if lang == "zh-HK" else
                'No skills saved yet. Say "make a skill: ..." in the desktop app to create one.')
    head = "你儲存嘅 skill：" if lang == "zh-HK" else "Your skills:"
    lines = [head]
    for r in rows:
        state = ("開" if r["enabled"] else "關") if lang == "zh-HK" else ("on" if r["enabled"] else "off")
        lines.append(f"- {r['name']} ({state}): {r['description']}")
    return "\n".join(lines)
