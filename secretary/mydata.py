"""'My data': what is stored about the owner, a file of all of it, and local deletes (docs/TRUST_UPGRADES_SPEC.md U2).

Everything here is plain code over SQLite (and the private vault when it is open). No model, no network.

Rules this module keeps:
- File and folder NAMES only, never full paths, in anything but the export file's own contents, and even
  there only names (no path from this PC is written to the file).
- Personal details are shown masked; their raw values appear only inside the export the owner asked for.
- A delete is local and owner-approved: the dashboard asks with a confirm dialog that lists counts, chat
  asks with a signed T2 card (`chat/service.py`). Both end in `execute_delete`, which removes exactly the
  ids it is given. Audits and the hash chain record scopes, ids and counts, never text.
- "Delete everything" is `compliance.decommission_wipe`, and the caller must have the typed word.
"""
from __future__ import annotations

import base64
import io
import json
import re
import sqlite3
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from secretary.compliance import RETENTION_PLACEHOLDER, decommission_wipe
from secretary.config import Settings
from secretary.safety import personal_detail
from secretary.store import finance_db, repo
from secretary.store.db import connect

SCOPES = ("item", "source", "contact", "personal_detail", "notes_index")
WIPE_WORD = "DELETE"
EXPORT_ZIP_ABOVE_BYTES = 5 * 1024 * 1024
DELETED_TITLE = "[deleted by owner]"
_ID_LIST_CAP = 200  # ids written to one audit row

RETENTION_RULE = ("Message bodies are blanked {days} days after they were read. "
                  "The title, the short quote and the date stay so your list keeps working.")

_SPLIT = re.compile(r"[\\/]")


def base_name(path_like: str | None) -> str:
    """The last part of a path ('notes/week1.md' -> 'week1.md'), for either kind of slash. Never a path."""
    return _SPLIT.split(str(path_like or "").strip())[-1][:120]


# ---------------------------------------------------------------------------------------------------
# 1. Inventory
# ---------------------------------------------------------------------------------------------------

_GROUP_LABELS = {
    "email": "Email (Outlook / Gmail)", "blackboard": "Blackboard", "canvas": "Canvas", "moodle": "Moodle",
    "timetable": "Timetable", "calendar": "Calendar feed", "web": "Web pages", "pdf": "PDF files",
    "other": "Other sources",
}


def source_group(kind: str, name: str) -> str:
    k = (kind or "").strip().lower()
    if k == "outlook":
        return "email"
    if k in ("blackboard", "canvas", "moodle", "web", "pdf"):
        return k
    if k == "ics":
        return "timetable" if "timetable" in (name or "").lower() else "calendar"
    return "other"


def _sender_of_source(kind: str, name: str) -> str | None:
    return (name or "").split(":", 1)[-1].strip() if (kind or "").lower() == "outlook" else None


def _mask_view(vault: Any) -> list[dict[str, Any]]:
    saved = finance_db.masked_personal_details(vault)
    return [{"key": k, "label": personal_detail.TITLES[k], "masked": saved[k]["masked"],
             "updated_at": saved[k]["updated_at"]} for k in personal_detail.KEYS if k in saved]


def _vault_inventory(vault: Any | None) -> dict[str, Any]:
    if vault is None:
        return {"available": False, "personal_details": [], "statements": None}
    row = vault.execute("SELECT COUNT(*) AS n, MIN(ingested_at) AS oldest, MAX(ingested_at) AS newest "
                        "FROM ingested_files").fetchone()
    return {
        "available": True,
        "personal_details": _mask_view(vault),
        "statements": {
            "files": int(row["n"]), "oldest": row["oldest"], "newest": row["newest"],
            "transactions": int(vault.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]),
            "bills": int(vault.execute("SELECT COUNT(*) FROM bills").fetchone()[0]),
        },
    }


def inventory(conn: sqlite3.Connection, settings: Settings, vault: Any | None = None) -> dict[str, Any]:
    """Counts of everything stored, per source, plus the small lists the page lets the owner correct.

    Contains no path and no raw personal detail. Mail-derived text (sender names, item titles) is
    untrusted: the page shows it with textContent."""
    rows = conn.execute(
        """SELECT s.id, s.kind, s.name, COUNT(r.id) AS messages, MIN(r.fetched_at) AS oldest,
                  MAX(r.fetched_at) AS newest, COALESCE(SUM(r.body_text = ?), 0) AS blanked
           FROM source s LEFT JOIN raw_item r ON r.source_id = s.id WHERE s.kind != 'decoy'
           GROUP BY s.id ORDER BY s.id""",
        (RETENTION_PLACEHOLDER,)).fetchall()
    items_by = {r["sid"]: int(r["n"]) for r in conn.execute(
        "SELECT r.source_id AS sid, COUNT(i.id) AS n FROM item i JOIN raw_item r ON r.id = i.raw_item_id "
        "GROUP BY r.source_id")}
    opps_by = {r["sid"]: int(r["n"]) for r in conn.execute(
        "SELECT r.source_id AS sid, COUNT(o.id) AS n FROM opportunity o JOIN item i ON i.id = o.item_id "
        "JOIN raw_item r ON r.id = i.raw_item_id GROUP BY r.source_id")}
    unlinked_opps = int(conn.execute("SELECT COUNT(*) FROM opportunity WHERE item_id IS NULL").fetchone()[0])

    groups: dict[str, dict[str, Any]] = {}
    sources: list[dict[str, Any]] = []
    senders: list[dict[str, Any]] = []
    for r in rows:
        key = source_group(r["kind"], r["name"])
        g = groups.setdefault(key, {
            "key": key, "label": _GROUP_LABELS[key], "sources": 0, "messages": 0, "items": 0, "opportunities": 0,
            "bodies_blanked": 0, "oldest": None, "newest": None,
            "retention": RETENTION_RULE.format(days=settings.retention_raw_days)})
        g["sources"] += 1
        g["messages"] += int(r["messages"])
        g["items"] += items_by.get(r["id"], 0)
        g["opportunities"] += opps_by.get(r["id"], 0)
        g["bodies_blanked"] += int(r["blanked"])
        if r["oldest"] and (g["oldest"] is None or r["oldest"] < g["oldest"]):
            g["oldest"] = r["oldest"]
        if r["newest"] and (g["newest"] is None or r["newest"] > g["newest"]):
            g["newest"] = r["newest"]
        entry = {"source_id": int(r["id"]), "group": key, "name": r["name"], "messages": int(r["messages"]),
                 "items": items_by.get(r["id"], 0)}
        sources.append(entry)
        if (sender := _sender_of_source(r["kind"], r["name"])) is not None:
            senders.append({"source_id": int(r["id"]), "sender": sender or "an unknown sender",
                            "messages": int(r["messages"]), "items": items_by.get(r["id"], 0)})
    senders.sort(key=lambda s: (-s["messages"], s["source_id"]))

    tt = repo.get_timetable(conn)
    timetable = ({"uploaded": True, "events": int(tt["event_count"]), "uploaded_at": tt["uploaded_at"]}
                 if tt is not None else {"uploaded": False, "events": 0, "uploaded_at": None})
    if tt is not None:
        groups.setdefault("timetable", {
            "key": "timetable", "label": _GROUP_LABELS["timetable"], "sources": 0, "messages": 0, "items": 0,
            "opportunities": 0, "bodies_blanked": 0, "oldest": None, "newest": None,
            "retention": "Your uploaded timetable is kept until you upload another or delete it."})

    notes_rows = [r for r in conn.execute("SELECT path FROM note_meta ORDER BY path")]
    notes_dir = settings.notes_dir
    notes = {
        "configured": notes_dir is not None,
        "folder": base_name(str(notes_dir)) if notes_dir is not None else None,
        "files": len(notes_rows),
        "passages": int(conn.execute("SELECT COUNT(*) FROM note_chunk").fetchone()[0]),
        "file_names": [base_name(r["path"]) for r in notes_rows[:100]],
        "retention": "Notes stay in your own folder. The search index is rebuilt from it on the next collect.",
    }
    plans = [{"id": int(p["id"]), "status": p["status"], "horizon_start": p["horizon_start"],
              "horizon_end": p["horizon_end"]}
             for p in conn.execute("SELECT * FROM study_plan ORDER BY id DESC LIMIT 10")]
    recent_items = [{"id": int(i["id"]), "title": i["title"], "course": i["course"], "type": i["type"],
                     "due_at": i["due_at"], "status": i["status"], "suspicious": bool(i["suspicious"])}
                    for i in conn.execute(
                        "SELECT id, title, course, type, due_at, status, suspicious FROM item "
                        "WHERE type != 'noise' ORDER BY id DESC LIMIT 50")]
    totals = {
        "messages": sum(g["messages"] for g in groups.values()),
        "items": int(conn.execute("SELECT COUNT(*) FROM item").fetchone()[0]),
        "opportunities": int(conn.execute("SELECT COUNT(*) FROM opportunity").fetchone()[0]),
    }
    return {
        "retention_raw_days": settings.retention_raw_days,
        "totals": totals,
        "groups": sorted(groups.values(), key=lambda g: g["key"]),
        "sources": sources,
        "senders": senders[:100],
        "unlinked_opportunities": unlinked_opps,
        "timetable": timetable,
        "notes": notes,
        "profile_keys": sorted(repo.get_profile(conn)),
        "setting_keys": sorted(r["key"] for r in conn.execute("SELECT key FROM setting WHERE key != 'privacy_decoys'")),
        "contacts": [{"address": c["address"], "name": c["name"], "added_at": c["added_at"]}
                     for c in repo.list_contacts(conn)],
        "study_plans": plans,
        "recent_items": recent_items,
        "vault": _vault_inventory(vault),
        "export_warning": "This file contains your personal details. Keep it safe.",
    }


# ---------------------------------------------------------------------------------------------------
# 2. Export
# ---------------------------------------------------------------------------------------------------

_CAMPUS_TABLES = ("source", "raw_item", "item", "opportunity", "sender_feedback", "profile", "setting", "action",
                  "contact", "portfolio_entry", "run_log", "audit", "item_revision", "audit_chain", "timetable",
                  "study_plan", "study_block", "form_upload", "triage_label", "mail_warning", "egress_event",
                  "request_log", "undo_entry")
_VAULT_TABLES = ("transactions", "bills", "anomalies", "ingested_files", "finance_audit")


def _plain(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"base64": base64.b64encode(bytes(value)).decode("ascii")}
    return value


def _rows(conn: Any, table: str) -> list[dict[str, Any]]:
    return [{k: _plain(r[k]) for k in r.keys()} for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]


def build_export(conn: sqlite3.Connection, settings: Settings, vault: Any | None, *, now: datetime) -> dict[str, Any]:
    """Every stored row about the owner from both databases, as plain data. Built in code, no model.

    Personal details are written raw because the owner asked for the file; note files appear by name only,
    so the file holds no path from this PC."""
    campus = {t: _rows(conn, t) for t in _CAMPUS_TABLES}
    # the hidden decoy message and its setting are the privacy canary: never part of the owner's data file
    decoy_ids = {int(r["id"]) for r in conn.execute("SELECT id FROM source WHERE kind = 'decoy'")}
    campus["source"] = [r for r in campus["source"] if int(r["id"]) not in decoy_ids]
    campus["raw_item"] = [r for r in campus["raw_item"] if int(r["source_id"]) not in decoy_ids]
    campus["setting"] = [r for r in campus["setting"] if r["key"] != "privacy_decoys"]
    notes = [{"name": base_name(r["path"]), "title": r["title"], "body": r["body"]}
             for r in conn.execute("SELECT path, title, body FROM note_fts")]
    out: dict[str, Any] = {
        "format": "campus-secretary-my-data", "version": 1,
        "exported_at": now.isoformat(timespec="seconds"), "data_label": settings.data_label,
        "contains_personal_details": False,
        "campus": campus,
        "notes_index": notes,
        "notes_folder_name": base_name(str(settings.notes_dir)) if settings.notes_dir is not None else None,
        "vault": None,
    }
    if vault is not None:
        details = finance_db.get_personal_details(vault)
        v: dict[str, Any] = {"personal_details": details}
        for t in _VAULT_TABLES:
            rows = _rows(vault, t)
            if t in ("transactions", "bills", "anomalies"):
                for r in rows:
                    try:
                        r["evidence_quote"] = finance_db.unseal(r["evidence_quote"])
                    except Exception:  # noqa: BLE001 - a sealed value this PC cannot open stays as stored
                        pass
            v[t] = rows
        out["vault"] = v
        out["contains_personal_details"] = bool(details)
    return out


def export_row_counts(data: dict[str, Any]) -> dict[str, int]:
    counts = {t: len(rows) for t, rows in data["campus"].items()}
    counts["notes_index"] = len(data["notes_index"])
    if data["vault"] is not None:
        counts.update({f"vault_{t}": len(rows) for t, rows in data["vault"].items() if isinstance(rows, list)})
        counts["vault_personal_details"] = len(data["vault"]["personal_details"])
    return counts


def export_bytes(data: dict[str, Any], *, now: datetime) -> tuple[bytes, str, str]:
    """(file bytes, file name, media type). JSON; a zip holding that JSON when it is over 5 MB."""
    stamp = now.strftime("%Y%m%d-%H%M")
    raw = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8")
    if len(raw) <= EXPORT_ZIP_ABOVE_BYTES:
        return raw, f"my-data-{stamp}.json", "application/json"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"my-data-{stamp}.json", raw)
    return buf.getvalue(), f"my-data-{stamp}.zip", "application/zip"


def record_export(conn: sqlite3.Connection, *, size: int, zipped: bool, counts: dict[str, int],
                  now: datetime) -> int:
    """The export as an `action` (kind export_my_data) plus audit and chain rows. No contents, only counts."""
    action_id = repo.create_action(conn, kind="export_my_data",
                                   payload={"bytes": size, "zipped": zipped, "tables": counts}, proposed_at=now)
    repo.decide_action(conn, action_id, "approved", decided_at=now, result="file given to owner")
    repo.audit(conn, "owner", "my_data_export", {"action_id": action_id, "bytes": size, "zipped": zipped,
                                                 "rows": sum(counts.values())}, now=now)
    repo.append_audit_chain(conn, run_id=f"export-{action_id}", node_name="export_my_data", tier="T1",
                            status="ok", now=now)
    return action_id


# ---------------------------------------------------------------------------------------------------
# 3. Delete
# ---------------------------------------------------------------------------------------------------

class DeleteError(ValueError):
    """The delete cannot go ahead. The text is a fixed, owner-facing sentence."""


@dataclass
class DeletePlan:
    """What a delete would remove, as exact ids. `arguments()` is what chat signs into the approval token."""

    scope: str
    key: str
    label: str  # may hold a sender name or an item title: untrusted display text
    counts: dict[str, int] = field(default_factory=dict)
    ids: dict[str, list[int]] = field(default_factory=dict)
    mute: str | None = None  # sender to mute after the delete (outlook sources only)

    def target(self) -> str:
        return f"{self.scope}:{self.key}"

    def arguments(self) -> dict[str, Any]:
        return {"scope": self.scope, "key": self.key, "ids": {k: list(v) for k, v in sorted(self.ids.items())},
                "mute": self.mute}

    def counts_line(self) -> str:
        names = {"messages": "message", "items": "item", "opportunities": "opportunity",
                 "study_blocks": "study block", "revisions": "date change", "contacts": "contact",
                 "personal_details": "personal detail", "notes": "indexed note"}
        parts = [f"{n} {names.get(k, k)}{'' if n == 1 else 's'}" for k, n in self.counts.items() if n]
        return ", ".join(parts) if parts else "nothing"


def _in(ids: list[int]) -> str:
    return ",".join("?" for _ in ids) or "NULL"


def _plan_rows(conn: sqlite3.Connection, raw_ids: list[int], item_ids: list[int]) -> tuple[list[int], dict[str, int]]:
    opp_ids = [int(r[0]) for r in conn.execute(
        f"SELECT id FROM opportunity WHERE item_id IN ({_in(item_ids)}) ORDER BY id", item_ids)] if item_ids else []
    blocks = int(conn.execute(f"SELECT COUNT(*) FROM study_block WHERE item_id IN ({_in(item_ids)})",
                              item_ids).fetchone()[0]) if item_ids else 0
    revs = int(conn.execute(f"SELECT COUNT(*) FROM item_revision WHERE item_id IN ({_in(item_ids)})",
                            item_ids).fetchone()[0]) if item_ids else 0
    return opp_ids, {"messages": len(raw_ids), "items": len(item_ids), "opportunities": len(opp_ids),
                     "study_blocks": blocks, "revisions": revs}


def plan_delete(conn: sqlite3.Connection, scope: str, key: str, *, vault: Any | None = None) -> DeletePlan | None:
    """What deleting `scope`/`key` would remove, or None when there is no such thing.

    item: the item and its message body (the message row stays as a blank so the same mail is not read
    again). source: every message, item and opportunity from one source or sender; a mail sender is also
    muted. contact: one saved address. personal_detail: one saved key. notes_index: the search index of
    your notes (the notes files themselves are never touched)."""
    if scope == "item":
        if not str(key).isdigit():
            return None
        row = conn.execute("SELECT id, raw_item_id, title FROM item WHERE id = ?", (int(key),)).fetchone()
        if row is None:
            return None
        item_ids, raw_ids = [int(row["id"])], [int(row["raw_item_id"])]
        opp_ids, counts = _plan_rows(conn, raw_ids, item_ids)
        return DeletePlan("item", str(row["id"]), f"item #{row['id']} {row['title']}", counts,
                          {"item_ids": item_ids, "raw_item_ids": raw_ids, "opportunity_ids": opp_ids})
    if scope == "source":
        if not str(key).isdigit():
            return None
        src = conn.execute("SELECT id, kind, name FROM source WHERE id = ?", (int(key),)).fetchone()
        if src is None:
            return None
        raw_ids = [int(r[0]) for r in conn.execute("SELECT id FROM raw_item WHERE source_id = ? ORDER BY id", (src["id"],))]
        item_ids = [int(r[0]) for r in conn.execute(
            f"SELECT id FROM item WHERE raw_item_id IN ({_in(raw_ids)}) ORDER BY id", raw_ids)] if raw_ids else []
        opp_ids, counts = _plan_rows(conn, raw_ids, item_ids)
        sender = _sender_of_source(src["kind"], src["name"])
        label = f"everything from {sender}" if sender else f"everything from {src['name']}"
        return DeletePlan("source", str(src["id"]), label, counts,
                          {"source_ids": [int(src["id"])], "raw_item_ids": raw_ids, "item_ids": item_ids,
                           "opportunity_ids": opp_ids}, mute=sender or None)
    if scope == "contact":
        c = repo.get_contact(conn, str(key))
        if c is None:
            return None
        return DeletePlan("contact", c["address"], f"contact {c['name']}", {"contacts": 1})
    if scope == "personal_detail":
        if key not in personal_detail.KEYS or vault is None:
            return None
        if key not in finance_db.masked_personal_details(vault):
            return None
        return DeletePlan("personal_detail", key, f"your saved {personal_detail.TITLES[key].lower()}",
                          {"personal_details": 1})
    if scope == "notes_index":
        n = int(conn.execute("SELECT COUNT(*) FROM note_meta").fetchone()[0])
        return DeletePlan("notes_index", "all", "the search index of your notes", {"notes": n}) if n else None
    return None


def _clean_ids(raw: Any) -> list[int]:
    if not isinstance(raw, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in raw):
        raise DeleteError("The delete request is malformed, so nothing was deleted.")
    return list(raw)


def _delete_rows(conn: sqlite3.Connection, scope: str, ids: dict[str, Any], now: datetime) -> dict[str, int]:
    item_ids = _clean_ids(ids.get("item_ids", []))
    raw_ids = _clean_ids(ids.get("raw_item_ids", []))
    opp_ids = _clean_ids(ids.get("opportunity_ids", []))
    source_ids = _clean_ids(ids.get("source_ids", []))
    if scope == "item" and (len(item_ids) != 1 or len(raw_ids) != 1):
        raise DeleteError("The delete request is malformed, so nothing was deleted.")
    if scope == "source":
        if len(source_ids) != 1:
            raise DeleteError("The delete request is malformed, so nothing was deleted.")
        # the signed ids must still belong to that source
        stray = conn.execute(f"SELECT COUNT(*) FROM raw_item WHERE id IN ({_in(raw_ids)}) AND source_id != ?",
                             [*raw_ids, source_ids[0]]).fetchone()[0] if raw_ids else 0
        if stray:
            raise DeleteError("That no longer matches what was approved, so nothing was deleted.")
    counts = {"messages": len(raw_ids), "items": len(item_ids), "opportunities": len(opp_ids)}
    try:
        if opp_ids:
            conn.execute(f"DELETE FROM portfolio_entry WHERE opportunity_id IN ({_in(opp_ids)})", opp_ids)
            conn.execute(f"DELETE FROM opportunity WHERE id IN ({_in(opp_ids)})", opp_ids)
        if item_ids:
            counts["study_blocks"] = conn.execute(
                f"DELETE FROM study_block WHERE item_id IN ({_in(item_ids)})", item_ids).rowcount
            counts["revisions"] = conn.execute(
                f"DELETE FROM item_revision WHERE item_id IN ({_in(item_ids)})", item_ids).rowcount
            conn.execute(f"DELETE FROM item WHERE id IN ({_in(item_ids)})", item_ids)  # item_fts trigger follows
        if raw_ids:
            conn.execute(f"DELETE FROM triage_label WHERE raw_item_id IN ({_in(raw_ids)})", raw_ids)
            conn.execute(f"DELETE FROM mail_warning WHERE raw_item_id IN ({_in(raw_ids)})", raw_ids)
            if scope == "item":
                # keep the (blank) message row: its hash stops the same mail from being read again
                conn.execute(
                    f"UPDATE raw_item SET body_text = ?, title = ?, url = NULL, meta_json = NULL WHERE id IN ({_in(raw_ids)})",
                    [RETENTION_PLACEHOLDER, DELETED_TITLE, *raw_ids])
            else:
                conn.execute(f"DELETE FROM raw_item WHERE id IN ({_in(raw_ids)})", raw_ids)
        if scope == "source":
            conn.execute("DELETE FROM source WHERE id = ? AND NOT EXISTS (SELECT 1 FROM raw_item WHERE source_id = ?)",
                         (source_ids[0], source_ids[0]))
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise DeleteError("Something new was linked to that data since you were asked, so nothing was deleted. "
                          "Ask again to see the current list.") from exc
    return counts


def execute_delete(conn: sqlite3.Connection, vault: Any | None, args: dict[str, Any], *, now: datetime,
                   tier: str, mute_threshold: int, run_ref: str) -> dict[str, Any]:
    """Delete exactly what `args` (a DeletePlan.arguments()) names. Returns the counts.

    Writes one `my_data_delete` audit row (scope, ids and counts only) and one audit_chain entry.
    Raises DeleteError with a fixed sentence when nothing was deleted."""
    scope, key = str(args.get("scope")), str(args.get("key"))
    ids = args.get("ids") if isinstance(args.get("ids"), dict) else {}
    if scope not in SCOPES:
        raise DeleteError("I do not know what to delete, so nothing was deleted.")
    detail: dict[str, Any] = {"scope": scope}
    if scope in ("item", "source"):
        counts = _delete_rows(conn, scope, ids, now)
        if scope == "source":
            detail["source_id"] = _clean_ids(ids.get("source_ids", []))[0]
        for name in ("item_ids", "raw_item_ids", "opportunity_ids"):
            detail[name] = _clean_ids(ids.get(name, []))[:_ID_LIST_CAP]
        sender = args.get("mute")
        if scope == "source" and isinstance(sender, str) and sender.strip():
            repo.mute_sender(conn, sender, threshold=mute_threshold, now=now)
            detail["muted"] = True
    elif scope == "contact":
        if not repo.delete_contact(conn, key):
            raise DeleteError("That contact is no longer saved, so nothing was deleted.")
        counts = {"contacts": 1}
    elif scope == "personal_detail":
        if key not in personal_detail.KEYS or vault is None or not finance_db.delete_personal_detail(vault, key):
            raise DeleteError("That detail is not saved (or the private vault is closed), so nothing was deleted.")
        counts = {"personal_details": 1}
        detail["key"] = key  # the key name only, like the other personal-detail audit rows
    else:  # notes_index
        n = int(conn.execute("SELECT COUNT(*) FROM note_meta").fetchone()[0])
        conn.execute("DELETE FROM note_fts")
        conn.execute("DELETE FROM note_chunk")
        conn.execute("DELETE FROM note_meta")
        conn.commit()
        counts = {"notes": n}
    detail["counts"] = counts
    repo.audit(conn, "owner", "my_data_delete", detail, now=now)
    repo.append_audit_chain(conn, run_id=run_ref, node_name="my_data_delete", tier=tier, status="ok", now=now)
    return {"scope": scope, "counts": counts}


def result_text(scope: str, counts: dict[str, int]) -> str:
    plan = DeletePlan(scope, "", "", counts)
    text = f"Deleted: {plan.counts_line()}."
    if scope == "source":
        text += " I will skip that sender from now on."
    if scope == "item":
        text += " The message body is gone; a blank row stays so the same mail is not read again."
    if scope == "notes_index":
        text += " Your notes files were not touched; the index is rebuilt from them on the next collect."
    return text


# ---------------------------------------------------------------------------------------------------
# 4. Delete everything
# ---------------------------------------------------------------------------------------------------

def wipe_everything(settings: Settings, *, now: datetime) -> dict[str, Any]:
    """`decommission_wipe` of both databases (and their keys), after the caller checked the typed word.

    The receipt is cut down to file NAMES and counts; the receipt digest is the one in the wipe itself.
    A fresh, empty campus database is then opened to record that the wipe happened (counts only)."""
    receipt = decommission_wipe([Path(settings.db_path), Path(settings.finance_db_path)], now=now)
    names = sorted({base_name(p) for p in receipt["wiped_files"]})
    out = {"wiped_at": receipt["wiped_at"], "wiped_files": names,
           "not_present": sorted({base_name(p) for p in receipt["not_present"]}),
           "keychain_entries_removed": len(receipt["keychain_entries_removed"]),
           "receipt_digest_sha256": receipt["receipt_digest_sha256"]}
    conn = connect(settings.db_path)
    try:
        repo.audit(conn, "owner", "my_data_wipe", {"files": len(names), "keychain": out["keychain_entries_removed"]},
                   now=now)
        repo.append_audit_chain(conn, run_id=f"wipe-{receipt['receipt_digest_sha256'][:12]}",
                                node_name="my_data_wipe", tier="T1", status="ok", now=now)
    finally:
        conn.close()
    return out
