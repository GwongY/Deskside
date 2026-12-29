"""Undo for the owner's own changes (docs/PRIVACY_PROOF_SPEC.md B2). Code only, no model.

Each undoable change stores two small JSON states: `before` (what to put back) and `after` (what the change
left). `undo` writes `before` back only if the data still equals `after`, so it can never overwrite something
that changed since. Entries older than 7 days, or already undone, are refused.

Every kind has a `ref` (which row or setting it is about, ids and field names only) and two functions:
`read_state(conn, kind, ref)` and `write_state(conn, kind, before)`. Call sites use:

    tr = undo.begin(conn, "item_done", {"item_id": 7})   # reads the state before
    ... change it, then repo.audit(...) ...
    undo.finish(tr, conn, now=now)                        # reads the state after; records only if it changed

Not undoable, by design: agent actions, and T2 / T2S results (a calendar file the owner was given, an email
that was sent). `NOT_UNDOABLE_WHY` gives the sentence the timeline shows for those.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from secretary import requestlog
from secretary.store import repo

WINDOW = timedelta(days=7)
CHAT_WINDOW = timedelta(minutes=10)
KINDS = ("item_done", "item_snooze", "conflict_resolve", "fix_date", "sender_mute", "prefs_change", "profile_edit",
         "mail_warning_dismiss", "effort", "study_block_status",
         # corrections and lessons (docs/EXPLAIN_CORRECT_SPEC.md B1, B2)
         "item_retype", "correction_skip_label", "lesson_add", "lesson_remove",
         "setting_change", "site_change", "site_add", "reminder_add", "file_download", "skill_change",
         "friend_rule_change", "calendar_change", "user_kind", "pc_change", "items_skip", "item_edit")
_SITE_COLS = ("name", "start_url", "kind", "allowed_hosts", "signin_hosts", "page_budget", "time_limit_s", "enabled")
# audit event -> why the timeline line has no Undo button
NOT_UNDOABLE_WHY = {
    "export_ics": "the file was given to you", "export_study_plan": "the file was given to you",
    "fill_form": "the file was given to you", "draft_email": "the text was shown to you",
    "stage_draft": "the text was shown to you", "send_email": "the email was sent",
    "scout_done": "the link was already checked", "action_decision": "the decision was acted on",
    "my_data_export": "the file was given to you", "my_data_delete": "the data is deleted",
    "my_data_wipe": "the data is deleted", "site_remove": "the site is removed",
}
STUDY_STATES = ("planned", "done", "skipped", "stale", "cancelled")


@dataclass
class UndoResult:
    ok: bool
    message: str
    kind: str | None = None
    undo_id: int | None = None


@dataclass
class Tracker:
    kind: str
    ref: dict[str, Any]
    before: dict[str, Any] | None


# ---------------------------------------------------------------- state readers and writers

def _item_cols(conn: sqlite3.Connection, item_id: int, cols: str) -> sqlite3.Row | None:
    return conn.execute(f"SELECT {cols} FROM item WHERE id = ?", (item_id,)).fetchone()


def read_state(conn: sqlite3.Connection, kind: str, ref: dict[str, Any]) -> dict[str, Any] | None:
    """The current state of what `ref` points at, or None when it is gone."""
    if kind == "item_done":
        r = _item_cols(conn, int(ref["item_id"]), "status")
        return None if r is None else {"item_id": ref["item_id"], "status": r["status"]}
    if kind == "item_snooze":
        r = _item_cols(conn, int(ref["item_id"]), "snoozed_until, alerted_at")
        return None if r is None else {"item_id": ref["item_id"], "snoozed_until": r["snoozed_until"],
                                       "alerted_at": r["alerted_at"]}
    if kind == "fix_date":
        r = _item_cols(conn, int(ref["item_id"]), "due_at, time_known, due_changed_at")
        return None if r is None else {"item_id": ref["item_id"], "due_at": r["due_at"],
                                       "time_known": int(r["time_known"]), "due_changed_at": r["due_changed_at"]}
    if kind == "effort":
        r = _item_cols(conn, int(ref["item_id"]), "effort_hours")
        return None if r is None else {"item_id": ref["item_id"], "effort_hours": r["effort_hours"]}
    if kind == "item_retype":
        r = _item_cols(conn, int(ref["item_id"]), "type")
        return None if r is None else {"item_id": ref["item_id"], "type": r["type"]}
    if kind == "correction_skip_label":
        rid = int(ref["raw_item_id"])
        r = conn.execute("SELECT filtered_reason, filtered_detail, extracted_at FROM raw_item WHERE id = ?", (rid,)).fetchone()
        if r is None:
            return None
        lab = conn.execute("SELECT verdict, reason, labelled_at FROM triage_label WHERE raw_item_id = ?", (rid,)).fetchone()
        return {"raw_item_id": rid, "filtered_reason": r["filtered_reason"], "filtered_detail": r["filtered_detail"],
                "extracted_at": r["extracted_at"], "verdict": lab["verdict"] if lab else None,
                "reason": lab["reason"] if lab else None, "labelled_at": lab["labelled_at"] if lab else None}
    if kind in ("lesson_add", "lesson_remove"):
        row = conn.execute("SELECT active FROM lesson WHERE id = ?", (int(ref["lesson_id"]),)).fetchone()
        replaced: dict[str, Any] = {}
        for old in ref.get("replaced_ids", []):
            r = conn.execute("SELECT active FROM lesson WHERE id = ?", (int(old),)).fetchone()
            replaced[str(int(old))] = r["active"] if r else None
        return {"lesson_id": int(ref["lesson_id"]), "active": row["active"] if row else None, "replaced": replaced,
                "interests": repo.get_setting(conn, "interests")}
    if kind == "items_skip":
        skipped: dict[str, list[Any]] = {}
        for iid in ref["item_ids"]:
            r = conn.execute("SELECT i.status, x.skipped_at FROM item i LEFT JOIN item_extra x ON x.item_id = i.id WHERE i.id = ?",
                             (int(iid),)).fetchone()
            if r is None:
                return None
            skipped[str(iid)] = [r["status"], r["skipped_at"]]
        return {"items": skipped}
    if kind == "item_edit":
        r = conn.execute("SELECT i.title, i.course, COALESCE(x.note, '') AS note, COALESCE(x.for_you, '') AS for_you, COALESCE(x.why, '') AS why, x.remind_min "
                         "FROM item i LEFT JOIN item_extra x ON x.item_id = i.id WHERE i.id = ?", (int(ref["item_id"]),)).fetchone()
        return None if r is None else {"item_id": ref["item_id"], **{k: r[k] for k in r.keys()}}
    if kind == "conflict_resolve":
        statuses: dict[str, str] = {}
        for iid in ref["item_ids"]:
            r = _item_cols(conn, int(iid), "status")
            if r is None:
                return None
            statuses[str(iid)] = r["status"]
        return {"statuses": statuses}
    if kind == "sender_mute":
        r = conn.execute("SELECT dismissed_count, kept_count FROM sender_feedback WHERE sender = ?",
                         (str(ref["sender"]).strip().casefold(),)).fetchone()
        return {"sender": str(ref["sender"]).strip().casefold(),
                "dismissed_count": r["dismissed_count"] if r else 0, "kept_count": r["kept_count"] if r else 0}
    if kind == "prefs_change":
        return {"interests": repo.get_setting(conn, "interests"), "routine": repo.get_setting(conn, "routine")}
    if kind == "user_kind":
        return {"value": repo.get_setting(conn, "user_kind")}
    if kind == "profile_edit":
        row = conn.execute("SELECT value FROM profile WHERE key = ?", (ref["field"],)).fetchone()
        return {"field": ref["field"], "value": row["value"] if row else None}
    if kind == "mail_warning_dismiss":
        rid = int(ref["raw_item_id"])
        open_w = [int(r["id"]) for r in conn.execute(
            "SELECT id FROM mail_warning WHERE raw_item_id = ? AND dismissed_at IS NULL ORDER BY id", (rid,))]
        held = [int(r["id"]) for r in conn.execute(
            "SELECT id FROM item WHERE raw_item_id = ? AND suspicious = 1 ORDER BY id", (rid,))]
        return {"raw_item_id": rid, "open_warnings": open_w, "held_items": held}
    if kind == "study_block_status":
        row = conn.execute("SELECT uid FROM study_block WHERE id = ?", (int(ref["block_id"]),)).fetchone()
        if row is None:
            return None
        return {"block_id": int(ref["block_id"]), "uid": row["uid"],
                "statuses": {str(r["id"]): r["status"] for r in conn.execute(
                    "SELECT id, status FROM study_block WHERE uid = ? ORDER BY id", (row["uid"],))}}
    if kind == "setting_change":
        from secretary import settings_edit  # here: settings_edit imports this module

        return settings_edit.read_state(conn, ref)
    if kind == "site_change":
        row = conn.execute(f"SELECT {', '.join(_SITE_COLS)} FROM site WHERE id = ?", (int(ref["site_id"]),)).fetchone()
        return None if row is None else {"site_id": int(ref["site_id"]), **{c: row[c] for c in _SITE_COLS}}
    if kind == "site_add":  # a site added without a card: undo removes it again, if it is unchanged since
        row = conn.execute(f"SELECT {', '.join(_SITE_COLS)} FROM site WHERE id = ?", (int(ref["site_id"]),)).fetchone()
        if row is None:
            return {"site_id": int(ref["site_id"]), "exists": False}
        return {"site_id": int(ref["site_id"]), "exists": True, **{c: row[c] for c in _SITE_COLS}}
    if kind == "reminder_add":
        row = _item_cols(conn, int(ref["item_id"]), "status, title, due_at")
        if row is None:
            return {"item_id": int(ref["item_id"]), "exists": False, "raw_item_id": ref.get("raw_item_id")}
        return {"item_id": int(ref["item_id"]), "exists": True, "status": row["status"],
                "title": row["title"], "due_at": row["due_at"], "raw_item_id": ref.get("raw_item_id")}
    if kind == "file_download":
        from pathlib import Path
        import hashlib

        p = Path(str(ref["path"]))
        if not p.exists() or not p.is_file():
            return {"path": str(ref["path"]), "exists": False, "sha256": None}
        return {"path": str(ref["path"]), "exists": True,
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
    if kind == "skill_change":
        row = conn.execute(
            "SELECT id, name, description, body, origin, source_url, sha256, enabled, created_at, removed_at "
            "FROM skill WHERE id = ?",
            (int(ref["skill_id"]),),
        ).fetchone()
        if row is None:
            return {"skill_id": int(ref["skill_id"]), "exists": False}
        return {"skill_id": int(ref["skill_id"]), "exists": True, **{k: row[k] for k in row.keys() if k != "id"}}
    if kind == "friend_rule_change":
        fid, topic = int(ref["friend_id"]), str(ref["topic"])
        row = conn.execute(
            "SELECT decision FROM friend_rule WHERE friend_id = ? AND topic = ?", (fid, topic)
        ).fetchone()
        return {"friend_id": fid, "topic": topic, "decision": str(row["decision"]) if row else None}
    if kind == "calendar_change":
        from secretary.pipeline import calendar_book

        return calendar_book.snapshot(conn, [int(i) for i in ref["ids"]])
    if kind == "pc_change":
        from secretary.pc import change

        return change.read_state(ref)
    raise ValueError(f"unknown undo kind {kind!r}")


def _unmark_correction(conn: sqlite3.Connection, kinds: tuple[str, ...], column: str, ident: Any, now: datetime) -> None:
    """The owner undid the change a correction made: the newest still-counting correction of those kinds on that
    message or item stops counting (the row stays, so the history is complete). `column` is a fixed literal."""
    if column not in ("item_id", "raw_item_id"):
        raise ValueError(column)
    marks = ",".join("?" for _ in kinds)
    conn.execute(
        f"UPDATE correction SET undone_at = ? WHERE id = (SELECT MAX(id) FROM correction "
        f"WHERE kind IN ({marks}) AND {column} = ? AND undone_at IS NULL)", (repo.utc_iso(now), *kinds, ident))


def write_state(conn: sqlite3.Connection, kind: str, before: dict[str, Any], after: dict[str, Any], *,
                now: datetime) -> None:
    """Put `before` back. The caller has already checked that the data equals `after`."""
    if kind == "item_done":
        conn.execute("UPDATE item SET status = ? WHERE id = ?", (before["status"], before["item_id"]))
        if before["status"] == "active":  # "this is spam" is undone: that correction no longer counts
            _unmark_correction(conn, ("should_skip",), "item_id", before["item_id"], now)
    elif kind == "item_snooze":
        conn.execute("UPDATE item SET snoozed_until = ?, alerted_at = ? WHERE id = ?",
                     (before["snoozed_until"], before["alerted_at"], before["item_id"]))
    elif kind == "fix_date":
        conn.execute("UPDATE item SET due_at = ?, time_known = ?, due_changed_at = ? WHERE id = ?",
                     (before["due_at"], before["time_known"], before["due_changed_at"], before["item_id"]))
    elif kind == "effort":
        conn.execute("UPDATE item SET effort_hours = ? WHERE id = ?", (before["effort_hours"], before["item_id"]))
    elif kind == "items_skip":
        for iid, (status, skipped_at) in before["items"].items():
            conn.execute("UPDATE item SET status = ? WHERE id = ?", (status, int(iid)))
            conn.execute("UPDATE item_extra SET skipped_at = ? WHERE item_id = ?", (skipped_at, int(iid)))
    elif kind == "item_edit":
        conn.execute("UPDATE item SET title = ?, course = ? WHERE id = ?", (before["title"], before["course"], before["item_id"]))
        conn.execute("UPDATE item_extra SET note = ?, for_you = ?, why = ?, remind_min = ? WHERE item_id = ?",
                     (before["note"], before["for_you"], before["why"], before.get("remind_min"), before["item_id"]))
    elif kind == "conflict_resolve":
        for iid, status in before["statuses"].items():
            conn.execute("UPDATE item SET status = ? WHERE id = ?", (status, int(iid)))
    elif kind == "sender_mute":
        conn.execute("UPDATE sender_feedback SET dismissed_count = ?, kept_count = ?, updated_at = ? WHERE sender = ?",
                     (before["dismissed_count"], before["kept_count"], repo.utc_iso(now), before["sender"]))
    elif kind == "prefs_change":
        for key in ("interests", "routine"):
            if before[key] is None:
                conn.execute("DELETE FROM setting WHERE key = ?", (key,))
            else:
                conn.execute("INSERT INTO setting(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
                             "value = excluded.value", (key, before[key]))
    elif kind == "user_kind":
        if before["value"] is None:
            conn.execute("DELETE FROM setting WHERE key = 'user_kind'")
        else:
            conn.execute("INSERT INTO setting(key, value) VALUES ('user_kind', ?) ON CONFLICT(key) DO UPDATE SET "
                         "value = excluded.value", (before["value"],))
    elif kind == "profile_edit":
        if before["value"] is None:
            conn.execute("DELETE FROM profile WHERE key = ?", (before["field"],))
        else:
            conn.execute("INSERT INTO profile(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
                         "value = excluded.value", (before["field"], before["value"]))
    elif kind == "mail_warning_dismiss":
        for wid in before["open_warnings"]:
            conn.execute("UPDATE mail_warning SET dismissed_at = NULL WHERE id = ?", (wid,))
        for iid in before["held_items"]:
            conn.execute("UPDATE item SET suspicious = 1 WHERE id = ?", (iid,))
        _unmark_correction(conn, ("not_phishing",), "raw_item_id", before["raw_item_id"], now)
    elif kind == "item_retype":
        conn.execute("UPDATE item SET type = ? WHERE id = ?", (before["type"], before["item_id"]))
        _unmark_correction(conn, ("retype",), "item_id", before["item_id"], now)
    elif kind == "correction_skip_label":
        rid = before["raw_item_id"]
        conn.execute("UPDATE raw_item SET filtered_reason = ?, filtered_detail = ? WHERE id = ?",
                     (before["filtered_reason"], before["filtered_detail"], rid))
        if before["verdict"] is None:
            conn.execute("DELETE FROM triage_label WHERE raw_item_id = ?", (rid,))
        else:
            conn.execute(
                """INSERT INTO triage_label(raw_item_id, verdict, reason, labelled_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(raw_item_id) DO UPDATE SET verdict = excluded.verdict, reason = excluded.reason,
                     labelled_at = excluded.labelled_at""",
                (rid, before["verdict"], before["reason"], before["labelled_at"]))
        _unmark_correction(conn, ("wrong_skip", "correct_skip"), "raw_item_id", rid, now)
    elif kind in ("lesson_add", "lesson_remove"):
        lid = before["lesson_id"]
        if before["active"] is None:  # the lesson did not exist before: take it away again
            conn.execute("UPDATE correction SET lesson_id = NULL WHERE lesson_id = ?", (lid,))
            conn.execute("DELETE FROM lesson WHERE id = ?", (lid,))
        else:
            conn.execute("UPDATE lesson SET active = ?, removed_at = CASE WHEN ? = 1 THEN NULL ELSE removed_at END "
                         "WHERE id = ?", (before["active"], before["active"], lid))
        for old, active in before.get("replaced", {}).items():
            if active is not None:
                conn.execute("UPDATE lesson SET active = ?, removed_at = CASE WHEN ? = 1 THEN NULL ELSE removed_at END "
                             "WHERE id = ?", (active, active, int(old)))
        if before["interests"] is None:
            conn.execute("DELETE FROM setting WHERE key = 'interests'")
        else:
            conn.execute("INSERT INTO setting(key, value) VALUES ('interests', ?) ON CONFLICT(key) DO UPDATE SET "
                         "value = excluded.value", (before["interests"],))
    elif kind == "study_block_status":
        for bid, status in before["statuses"].items():
            conn.execute("UPDATE study_block SET status = ?, updated_at = ? WHERE id = ?",
                         (status, repo.utc_iso(now), int(bid)))
    elif kind == "setting_change":
        from secretary import settings_edit

        settings_edit.write_state(conn, before)
    elif kind == "site_change":
        conn.execute(f"UPDATE site SET {', '.join(c + ' = ?' for c in _SITE_COLS)} WHERE id = ?",
                     (*(before[c] for c in _SITE_COLS), int(before["site_id"])))
    elif kind == "site_add":
        if before.get("exists") is not False:
            raise ValueError("site_add can only take a site off again")
        sid = int(before["site_id"])
        conn.execute("DELETE FROM grade WHERE site_id = ?", (sid,))  # same as removing a site; items stay
        conn.execute("DELETE FROM site WHERE id = ?", (sid,))
    elif kind == "reminder_add":
        if before.get("exists") is not False:
            raise ValueError("reminder_add can only remove a newly added reminder")
        conn.execute("DELETE FROM item WHERE id = ?", (int(before["item_id"]),))
        if before.get("raw_item_id"):
            conn.execute("DELETE FROM raw_item WHERE id = ?", (int(before["raw_item_id"]),))
    elif kind == "file_download":
        from pathlib import Path

        if before.get("exists") is not False:
            raise ValueError("file_download can only remove a newly downloaded file")
        p = Path(str(before["path"]))
        if p.exists() and p.is_file():
            p.unlink()
    elif kind == "skill_change":
        sid = int(before["skill_id"])
        if before.get("exists") is False:
            conn.execute("DELETE FROM skill WHERE id = ?", (sid,))
        else:
            conn.execute(
                "UPDATE skill SET name = ?, description = ?, body = ?, origin = ?, source_url = ?, "
                "sha256 = ?, enabled = ?, created_at = ?, removed_at = ? WHERE id = ?",
                (before["name"], before["description"], before["body"], before["origin"], before["source_url"],
                 before["sha256"], before["enabled"], before["created_at"], before["removed_at"], sid),
            )
    elif kind == "friend_rule_change":
        fid, topic, dec = int(before["friend_id"]), str(before["topic"]), before["decision"]
        if dec is None:
            conn.execute("DELETE FROM friend_rule WHERE friend_id = ? AND topic = ?", (fid, topic))
        else:
            conn.execute(
                "INSERT INTO friend_rule(friend_id, topic, decision, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(friend_id, topic) DO UPDATE SET decision = excluded.decision, updated_at = excluded.updated_at",
                (fid, topic, str(dec), repo.utc_iso(now)),
            )
    elif kind == "calendar_change":
        from secretary.pipeline import calendar_book

        calendar_book.restore(conn, before)
        repo.mark_study_plan_stale(conn, now=now, commit=False)
    elif kind == "pc_change":
        from secretary.pc import change

        change.undo(after)
    else:
        raise ValueError(f"unknown undo kind {kind!r}")


# ---------------------------------------------------------------- recording

def begin(conn: sqlite3.Connection, kind: str, ref: dict[str, Any]) -> Tracker:
    return Tracker(kind, ref, read_state(conn, kind, ref))


def record(conn: sqlite3.Connection, kind: str, before: dict[str, Any], after: dict[str, Any], *,
           audit_id: int | None, now: datetime) -> int:
    if kind not in KINDS:
        raise ValueError(f"unknown undo kind {kind!r}")
    cur = conn.execute(
        "INSERT INTO undo_entry(ts, kind, audit_id, before_json, after_json) VALUES (?, ?, ?, ?, ?)",
        (repo.utc_iso(now), kind, audit_id, json.dumps(before, sort_keys=True, ensure_ascii=False),
         json.dumps(after, sort_keys=True, ensure_ascii=False)))
    conn.commit()
    return int(cur.lastrowid)


def finish(tr: Tracker, conn: sqlite3.Connection, *, now: datetime) -> int | None:
    """Record the change if the state really changed. Call right after the change's own `repo.audit`, so the
    entry points at that audit row. Returns the undo id, or None when nothing changed."""
    if tr.before is None:
        return None
    after = read_state(conn, tr.kind, tr.ref)
    if after is None or after == tr.before:
        return None
    row = conn.execute("SELECT MAX(id) AS m FROM audit").fetchone()
    return record(conn, tr.kind, tr.before, after, audit_id=row["m"] if row else None, now=now)


# ---------------------------------------------------------------- undoing

_STALE_MSG = "This changed again since; undo the later change first."
_LABEL = {
    "item_done": "marking an item as done", "item_snooze": "a snooze", "conflict_resolve": "your choice between two dates",
    "fix_date": "a date correction", "sender_mute": "muting a sender", "prefs_change": "your keep, skip or routine change",
    "profile_edit": "a profile change", "mail_warning_dismiss": "marking a warned email as fine",
    "effort": "a study-time estimate", "study_block_status": "a study block check-off",
    "item_retype": "a change of what an item is", "correction_skip_label": "your verdict on a skipped email",
    "lesson_add": "a lesson I remembered", "lesson_remove": "forgetting a lesson",
    "setting_change": "a settings change", "site_change": "a change to a site", "site_add": "adding a site",
    "reminder_add": "adding a reminder", "user_kind": "who you are", "file_download": "downloading a file",
    "items_skip": "hiding an item", "item_edit": "a change to an item",
    "calendar_change": "a calendar change", "pc_change": "a change to your files",
}


def describe(kind: str) -> str:
    return _LABEL.get(kind, kind)


def _load(conn: sqlite3.Connection, undo_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM undo_entry WHERE id = ?", (undo_id,)).fetchone()


def status(conn: sqlite3.Connection, undo_id: int, *, now: datetime) -> str:
    """'ok' | 'missing' | 'done' | 'expired' | 'changed'"""
    row = _load(conn, undo_id)
    if row is None:
        return "missing"
    if row["undone_at"]:
        return "done"
    if now - datetime.fromisoformat(row["ts"]) > WINDOW:
        return "expired"
    try:
        ref = _ref_of(row["kind"], json.loads(row["before_json"]))
        current = read_state(conn, row["kind"], ref)
    except (ValueError, KeyError):
        return "changed"
    return "ok" if current == json.loads(row["after_json"]) else "changed"


def _ref_of(kind: str, before: dict[str, Any]) -> dict[str, Any]:
    if kind == "items_skip":
        return {"item_ids": [int(i) for i in before["items"]]}
    if kind in ("item_done", "item_snooze", "fix_date", "effort", "item_edit"):
        return {"item_id": before["item_id"]}
    if kind == "conflict_resolve":
        return {"item_ids": [int(i) for i in before["statuses"]]}
    if kind == "sender_mute":
        return {"sender": before["sender"]}
    if kind in ("prefs_change", "user_kind"):
        return {}
    if kind == "profile_edit":
        return {"field": before["field"]}
    if kind == "mail_warning_dismiss":
        return {"raw_item_id": before["raw_item_id"]}
    if kind == "study_block_status":
        return {"block_id": before["block_id"]}
    if kind == "item_retype":
        return {"item_id": before["item_id"]}
    if kind == "correction_skip_label":
        return {"raw_item_id": before["raw_item_id"]}
    if kind in ("lesson_add", "lesson_remove"):
        return {"lesson_id": before["lesson_id"], "replaced_ids": [int(i) for i in before.get("replaced", {})]}
    if kind == "setting_change":
        return {"key": before["key"]}
    if kind in ("site_change", "site_add"):
        return {"site_id": before["site_id"]}
    if kind == "reminder_add":
        return {"item_id": before["item_id"], "raw_item_id": before.get("raw_item_id")}
    if kind == "file_download":
        return {"path": before["path"]}
    if kind == "skill_change":
        return {"skill_id": int(before["skill_id"])}
    if kind == "friend_rule_change":
        return {"friend_id": int(before["friend_id"]), "topic": str(before["topic"])}
    if kind == "calendar_change":
        return {"ids": [int(i) for i in before["rows"]]}
    if kind == "pc_change":
        return {k: before[k] for k in ("action", "source", "target")}
    raise ValueError(kind)


def undo(conn: sqlite3.Connection, undo_id: int, *, now: datetime) -> UndoResult:
    row = _load(conn, undo_id)
    if row is None:
        return UndoResult(False, "There is nothing to undo there.")
    kind = row["kind"]
    if row["undone_at"]:
        return UndoResult(False, "That was already undone.", kind, undo_id)
    if now - datetime.fromisoformat(row["ts"]) > WINDOW:
        return UndoResult(False, "Too late: changes can be undone for 7 days only.", kind, undo_id)
    before, after = json.loads(row["before_json"]), json.loads(row["after_json"])
    try:
        current = read_state(conn, kind, _ref_of(kind, before))
    except (ValueError, KeyError):
        current = None
    if current != after:
        return UndoResult(False, _STALE_MSG, kind, undo_id)
    try:
        write_state(conn, kind, before, after, now=now)
    except OSError:  # a file that is open in an app cannot be moved back
        conn.rollback()
        return UndoResult(False, "Windows could not change it back. Close the file if it is open, then try again.", kind, undo_id)
    conn.execute("UPDATE undo_entry SET undone_at = ? WHERE id = ?", (repo.utc_iso(now), undo_id))
    request_id = requestlog.current()
    repo.audit(conn, "owner", "undo", {"undo_id": undo_id, "kind": kind}, now=now, commit=False, request_id=request_id)
    conn.commit()
    return UndoResult(True, f"Undone: {describe(kind)}.", kind, undo_id)


def latest_undoable(conn: sqlite3.Connection, *, now: datetime, within: timedelta = CHAT_WINDOW) -> int | None:
    """Newest entry from the last `within` that is not undone and can still be undone."""
    cutoff = repo.utc_iso(now - within)
    for r in conn.execute("SELECT id FROM undo_entry WHERE undone_at IS NULL AND ts >= ? ORDER BY id DESC", (cutoff,)):
        if status(conn, int(r["id"]), now=now) == "ok":
            return int(r["id"])
    return None


def by_audit(conn: sqlite3.Connection, *, now: datetime) -> dict[int, int]:
    """audit_id -> undo_id for entries that are still within the window and not undone (for the timeline)."""
    cutoff = repo.utc_iso(now - WINDOW)
    return {int(r["audit_id"]): int(r["id"]) for r in conn.execute(
        "SELECT id, audit_id FROM undo_entry WHERE undone_at IS NULL AND audit_id IS NOT NULL AND ts >= ? ORDER BY id",
        (cutoff,))}


def purge(conn: sqlite3.Connection, *, now: datetime) -> int:
    """Entries past the window are dropped (an old profile value must not linger)."""
    cur = conn.execute("DELETE FROM undo_entry WHERE ts < ?", (repo.utc_iso(now - WINDOW - timedelta(days=1)),))
    conn.commit()
    return int(cur.rowcount)


def record_site_add(conn: sqlite3.Connection, site_id: int, *, now: datetime) -> int | None:
    """Make a site added without a card undoable. Call right after its `site_add` audit row."""
    tr = Tracker("site_add", {"site_id": int(site_id)}, {"site_id": int(site_id), "exists": False})
    return finish(tr, conn, now=now)
