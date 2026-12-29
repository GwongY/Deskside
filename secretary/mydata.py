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
import binascii
import hashlib
import hmac
import io
import json
import os
import posixpath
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

SCOPES = ("item", "source", "contact", "personal_detail", "notes_index", "health")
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
    "portal": "Student portals",
    "timetable": "Timetable", "calendar": "Calendar feed", "web": "Web pages", "pdf": "PDF files",
    "other": "Other sources",
}


def source_group(kind: str, name: str) -> str:
    k = (kind or "").strip().lower()
    if k == "outlook":
        return "email"
    if k in ("blackboard", "canvas", "moodle", "portal", "web", "pdf"):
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
        "health": {
            "days": int(vault.execute("SELECT COUNT(DISTINCT day) FROM health_effective").fetchone()[0]),
            "rows": int(vault.execute("SELECT (SELECT COUNT(*) FROM health_daily) + (SELECT COUNT(*) FROM health_typed)")
                        .fetchone()[0]),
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
        "export_categories": [{"key": k, "label": v["label"], "requires": list(v.get("requires", ())),
                               "default_selected": bool(v.get("default_selected", True))}
                              for k, v in EXPORT_CATEGORIES.items()
                              if not v.get("optional") or any(_table_exists(conn, t) for t in v["tables"])],
        "export_password_warning": LOSE_PASSWORD_WARNING,
    }


# ---------------------------------------------------------------------------------------------------
# 2. Export
# ---------------------------------------------------------------------------------------------------

_CAMPUS_TABLES = ("source", "raw_item", "item", "opportunity", "sender_feedback", "profile", "setting", "action",
                  "contact", "portfolio_entry", "run_log", "audit", "item_revision", "audit_chain", "timetable", "calendar_source", "calendar_event",
                  "study_plan", "study_block", "form_upload", "triage_label", "mail_warning", "scam_check", "item_extra", "item_pair", "egress_event",
                  "request_log", "undo_entry", "correction", "lesson", "site", "grade", "skill",
                  "friend", "friend_rule", "friend_message", "friend_plan",
                  "friend_group", "friend_group_member", "friend_group_ai", "friend_group_ai_rule", "friend_group_message", "friend_group_plan", "friend_group_summary", "claude_call_log", "muse_wake_log",
                  "watch", "proactive_sent", "lecture_course", "lecture_recording",
                  "chat_turn", "approval_event", "memory_fact", "scheduled_task")
_VAULT_TABLES = ("transactions", "bills", "anomalies", "ingested_files", "finance_audit")
_VAULT_HEALTH_TABLES = ("health_daily", "health_meta", "health_typed")


def _plain(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"base64": base64.b64encode(bytes(value)).decode("ascii")}
    return value


def _rows(conn: Any, table: str) -> list[dict[str, Any]]:
    # raw_item bodies kept in account vaults are exported as their real text (docs/LOYAL_UPGRADES_SPEC.md B4)
    sql = (f"SELECT {repo._raw_cols(conn)} FROM raw_item r ORDER BY 1" if table == "raw_item"
           else f"SELECT * FROM {table} ORDER BY 1")
    out = [{k: _plain(r[k]) for k in r.keys()} for r in conn.execute(sql)]
    if table == "friend_group_ai":
        for row in out:
            row.pop("key_hash", None)  # never export AI keys or key hashes
    return out


class ExportError(ValueError):
    """The export cannot be made as asked. The text is a fixed, owner-facing sentence."""


# What the owner can choose to put in the file. Every campus table is in exactly one category
# (tests/test_export_encrypted.py checks it), so the full export is every category together.
# `lessons_corrections` (corrections the owner made and lessons he approved) holds the `correction` and `lesson`
# tables. A table that an older database does not have yet is skipped (`optional`).
EXPORT_CATEGORIES: dict[str, dict[str, Any]] = {
    "preferences": {"label": "Preferences and settings",
                    "tables": ("profile", "setting", "contact", "sender_feedback", "timetable", "calendar_source", "calendar_event",
                               "memory_fact", "scheduled_task")},
    "mail_items": {"label": "Collected mail and items",
                   "tables": ("source", "raw_item", "item", "opportunity", "portfolio_entry", "item_revision",
                              "form_upload", "triage_label", "mail_warning", "scam_check", "item_extra", "item_pair")},
    "study_plans": {"label": "Study plans", "tables": ("study_plan", "study_block"), "requires": ("mail_items",)},
    "notes_index": {"label": "Notes index", "tables": (), "notes": True},
    "finance_vault": {"label": "Finance vault and personal details", "tables": (), "vault": True},
    "health": {"label": "Health summaries (from encrypted vault)", "tables": (), "vault_health": True,
               "default_selected": False},
    "lessons_corrections": {"label": "Lessons and corrections", "tables": ("lesson", "correction")},
    "skills": {"label": "Skills", "tables": ("skill",)},
    "friends": {"label": "Friends", "tables": ("friend", "friend_rule", "friend_message", "friend_plan",
                                               "friend_group", "friend_group_member", "friend_group_ai", "friend_group_ai_rule", "friend_group_message", "friend_group_plan", "friend_group_summary", "claude_call_log", "muse_wake_log")},
    "sites_grades": {"label": "Sites and grades", "tables": ("site", "grade", "watch")},
    "lectures": {"label": "Lecture recordings and courses", "tables": ("lecture_course", "lecture_recording")},
    "history": {"label": "Activity history and logs",
                "tables": ("action", "run_log", "audit", "audit_chain", "egress_event", "request_log",
                           "undo_entry", "proactive_sent", "chat_turn", "approval_event")},
}
ALL_CATEGORIES = tuple(EXPORT_CATEGORIES)


def _table_exists(conn: Any, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


def resolve_categories(categories: Any) -> list[str]:
    """None means everything. Otherwise a list of known category keys whose requirements are also chosen."""
    if categories is None:
        return list(ALL_CATEGORIES)
    if not isinstance(categories, (list, tuple, set)) or not categories:
        raise ExportError("Choose at least one thing to put in the file.")
    chosen = {str(c) for c in categories}
    unknown = sorted(chosen - set(ALL_CATEGORIES))
    if unknown:
        raise ExportError("That is not something this app can export: " + ", ".join(u[:40] for u in unknown) + ".")
    for c in sorted(chosen):
        for need in EXPORT_CATEGORIES[c].get("requires", ()):
            if need not in chosen:
                raise ExportError(f"{EXPORT_CATEGORIES[c]['label']} needs {EXPORT_CATEGORIES[need]['label'].lower()} "
                                  "in the same file, because the plans point at those items.")
    return [c for c in ALL_CATEGORIES if c in chosen]


def build_export(conn: sqlite3.Connection, settings: Settings, vault: Any | None, *, now: datetime,
                 categories: Any = None) -> dict[str, Any]:
    """Every stored row about the owner from both databases, as plain data. Built in code, no model.

    `categories` (see EXPORT_CATEGORIES) limits the file to those tables; None is everything.
    Personal details are written raw because the owner asked for the file; note files appear by name only,
    so the file holds no path from this PC."""
    chosen = resolve_categories(categories)
    tables: list[str] = []
    for c in chosen:
        for t in EXPORT_CATEGORIES[c]["tables"]:
            if EXPORT_CATEGORIES[c].get("optional") and not _table_exists(conn, t):
                continue
            tables.append(t)
    campus = {t: _rows(conn, t) for t in tables}
    # the hidden decoy message and its setting are the privacy canary: never part of the owner's data file
    decoy_ids = {int(r["id"]) for r in conn.execute("SELECT id FROM source WHERE kind = 'decoy'")}
    if "source" in campus:
        campus["source"] = [r for r in campus["source"] if int(r["id"]) not in decoy_ids]
    if "raw_item" in campus:
        campus["raw_item"] = [r for r in campus["raw_item"] if int(r["source_id"]) not in decoy_ids]
    if "setting" in campus:
        campus["setting"] = [r for r in campus["setting"] if r["key"] != "privacy_decoys"]
    if "study_plan" in campus and "action" not in campus:
        for r in campus["study_plan"]:  # the approval record is not in this file: do not point at it
            r["action_id"] = None
    with_notes = "notes_index" in chosen
    notes = [{"name": base_name(r["path"]), "title": r["title"], "body": r["body"]}
             for r in conn.execute("SELECT path, title, body FROM note_fts")] if with_notes else []
    out: dict[str, Any] = {
        "format": "campus-secretary-my-data", "version": 1,
        "exported_at": now.isoformat(timespec="seconds"), "data_label": settings.data_label,
        "categories": chosen,
        "contains_personal_details": False,
        "campus": campus,
        "notes_index": notes,
        "notes_folder_name": (base_name(str(settings.notes_dir))
                              if with_notes and settings.notes_dir is not None else None),
        "vault": None,
    }
    if vault is not None and ("finance_vault" in chosen or "health" in chosen):
        v: dict[str, Any] = {}
        if "finance_vault" in chosen:
            details = finance_db.get_personal_details(vault)
            v["personal_details"] = details
            for t in _VAULT_TABLES:
                rows = _rows(vault, t)
                if t in ("transactions", "bills", "anomalies"):
                    for r in rows:
                        try:
                            r["evidence_quote"] = finance_db.unseal(r["evidence_quote"])
                        except Exception:  # noqa: BLE001 - a sealed value this PC cannot open stays as stored
                            pass
                v[t] = rows
            out["contains_personal_details"] = bool(details)
        if "health" in chosen:
            for t in _VAULT_HEALTH_TABLES:
                if _table_exists(vault, t):
                    v[t] = _rows(vault, t)
        out["vault"] = v
    return out


def export_manifest(data: dict[str, Any]) -> dict[str, Any]:
    """What a file built from `data` would hold, for the preview before the download: counts per table, per
    category, and whether personal details are in it. Counts only, no row text."""
    counts = export_row_counts(data)
    chosen = list(data.get("categories") or ALL_CATEGORIES)
    return {"categories": [{"key": c, "label": EXPORT_CATEGORIES[c]["label"]} for c in chosen],
            "tables": {t: n for t, n in counts.items() if n or t in data["campus"]},
            "rows": sum(counts.values()),
            "contains_personal_details": bool(data.get("contains_personal_details")),
            "vault_included": data.get("vault") is not None}


def export_row_counts(data: dict[str, Any]) -> dict[str, int]:
    counts = {t: len(rows) for t, rows in data["campus"].items()}
    counts["notes_index"] = len(data["notes_index"])
    if data["vault"] is not None:
        counts.update({f"vault_{t}": len(rows) for t, rows in data["vault"].items() if isinstance(rows, list)})
        if "personal_details" in data["vault"]:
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


# ---- password-protected file (.secretary-export) -----------------------------------------------------------
# One JSON header line, a newline, then base64 of AES-256-GCM(plain export bytes). The header line is the
# AES-GCM associated data, so changing any header byte makes decryption fail. The key comes from the owner's
# password through scrypt. The password is used here and nowhere else: never stored, logged or audited.

ENC_FORMAT = "campus-secretary-my-data-encrypted"
ENC_VERSION = 1
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
SCRYPT_MAXMEM = 64 * 1024 * 1024
MIN_PASSWORD_CHARS = 8
ENC_EXTENSION = ".secretary-export"
LOSE_PASSWORD_WARNING = "Lose the password and the file cannot be opened. We cannot recover it."
WRONG_PASSWORD = "Wrong password, or the file was changed after it was made. Nothing was restored."
PASSWORD_NEEDED = "This file is password-protected. Enter its password to restore it."


LOW_MEMORY = ("This PC did not have enough free memory to protect the file with your password just now. "
              "Close some programs and try again.")


def _derive_key(password: str, salt: bytes) -> bytes:
    """scrypt needs about 32 MB; with too little free memory OpenSSL fails (MemoryError or ValueError), which the
    caller turns into a plain sentence instead of an error page."""
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                          maxmem=SCRYPT_MAXMEM, dklen=32)


def check_password(password: Any) -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_CHARS:
        raise ExportError(f"Use a password of at least {MIN_PASSWORD_CHARS} characters.")
    return password


def encrypt_export(plain: bytes, password: str, *, categories: list[str], now: datetime) -> bytes:
    """The `.secretary-export` file for `plain` (the bytes `export_bytes` made)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    check_password(password)
    salt, nonce = os.urandom(16), os.urandom(12)
    header = {"format": ENC_FORMAT, "version": ENC_VERSION, "kdf": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R,
              "p": SCRYPT_P, "salt": base64.b64encode(salt).decode("ascii"),
              "nonce": base64.b64encode(nonce).decode("ascii"), "categories": list(categories),
              "created_at": now.isoformat(timespec="seconds")}
    line = json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")
    try:
        key = _derive_key(password, salt)
    except (MemoryError, ValueError) as exc:
        raise ExportError(LOW_MEMORY) from exc
    ct = AESGCM(key).encrypt(nonce, plain, line)
    return line + b"\n" + base64.b64encode(ct)


def _enc_header(file_bytes: bytes) -> tuple[dict[str, Any], bytes, bytes] | None:
    """(header, header line bytes, base64 body) when this is an encrypted export, else None."""
    if not file_bytes.startswith(b"{"):
        return None
    line, sep, body = file_bytes.partition(b"\n")
    if not sep or len(line) > 4096:
        return None
    try:
        header = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(header, dict) or header.get("format") != ENC_FORMAT:
        return None
    return header, line, body


def is_encrypted_export(file_bytes: bytes) -> bool:
    return _enc_header(file_bytes) is not None


def decrypt_export(file_bytes: bytes, password: str | None) -> bytes:
    """The plain export bytes inside an encrypted file. Raises RestoreError with a fixed sentence."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    parsed = _enc_header(file_bytes)
    if parsed is None:
        raise RestoreError("That file is not a My data export from this app.")
    header, line, body = parsed
    if (header.get("version") != ENC_VERSION or isinstance(header.get("version"), bool)
            or header.get("kdf") != "scrypt" or (header.get("n"), header.get("r"), header.get("p"))
            != (SCRYPT_N, SCRYPT_R, SCRYPT_P)):
        raise RestoreError("That export was made with settings this app cannot open.")
    if not password:
        raise PasswordRequired(PASSWORD_NEEDED)
    try:
        salt = base64.b64decode(str(header.get("salt")), validate=True)
        nonce = base64.b64decode(str(header.get("nonce")), validate=True)
        ct = base64.b64decode(body.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RestoreError("That encrypted file is damaged, so nothing was restored.") from exc
    if len(salt) != 16 or len(nonce) != 12 or len(ct) < 16:
        raise RestoreError("That encrypted file is damaged, so nothing was restored.")
    try:
        key = _derive_key(password, salt)
    except (MemoryError, ValueError) as exc:
        raise RestoreError(LOW_MEMORY.replace("protect the file with", "open the file with")) from exc
    try:
        return AESGCM(key).decrypt(nonce, ct, line)
    except InvalidTag as exc:
        raise RestoreError(WRONG_PASSWORD) from exc


def make_export_file(data: dict[str, Any], *, now: datetime, password: str | None = None) -> tuple[bytes, str, str]:
    """(file bytes, file name, media type). Without a password this is `export_bytes` unchanged."""
    payload, name, media = export_bytes(data, now=now)
    if password is None:
        return payload, name, media
    blob = encrypt_export(payload, password, categories=list(data.get("categories") or ALL_CATEGORIES), now=now)
    return blob, f"my-data-{now.strftime('%Y%m%d-%H%M')}{ENC_EXTENSION}", "application/octet-stream"


def record_export(conn: sqlite3.Connection, *, size: int, zipped: bool, counts: dict[str, int],
                  now: datetime, encrypted: bool = False, categories: list[str] | None = None) -> int:
    """The export as an `action` (kind export_my_data) plus audit and chain rows. No contents, only counts
    (and whether the file was password-protected, never the password)."""
    payload: dict[str, Any] = {"bytes": size, "zipped": zipped, "tables": counts}
    if encrypted:  # only when it differs from the plain full export, so older rows and new ones read the same
        payload["encrypted"] = True
    if categories and set(categories) != set(ALL_CATEGORIES):
        payload["categories"] = list(categories)
    action_id = repo.create_action(conn, kind="export_my_data", payload=payload, proposed_at=now)
    repo.decide_action(conn, action_id, "approved", decided_at=now, result="file given to owner")
    repo.audit(conn, "owner", "my_data_export", {"action_id": action_id, "bytes": size, "zipped": zipped,
                                                 "rows": sum(counts.values()), "encrypted": encrypted}, now=now)
    repo.append_audit_chain(conn, run_id=f"export-{action_id}", node_name="export_my_data", tier="T1",
                            status="ok", now=now)
    return action_id


# ---------------------------------------------------------------------------------------------------
# 2b. Restore (docs/PRIVACY_PROOF_SPEC.md C2)
# ---------------------------------------------------------------------------------------------------

RESTORE_MAX_FILE_BYTES = 200 * 1024 * 1024
RESTORE_MAX_UNZIPPED_BYTES = 500 * 1024 * 1024
RESTORE_WORD = "RESTORE"
RESTORE_NOT_FRESH = ("Restore works on a fresh start. Export your current data, then use Delete everything, "
                     "then restore.")
# Parents before children, so the foreign keys hold at every insert.
_RESTORE_ORDER = ("source", "raw_item", "item", "opportunity", "sender_feedback", "profile", "setting", "action",
                  "contact", "portfolio_entry", "run_log", "audit", "item_revision", "audit_chain", "timetable", "calendar_source", "calendar_event",
                  "study_plan", "study_block", "form_upload", "triage_label", "mail_warning", "scam_check", "item_extra", "item_pair", "correction", "lesson",
                  "request_log", "undo_entry", "egress_event", "site", "grade", "skill",
                  "friend", "friend_rule", "friend_message", "friend_plan",
                  "friend_group", "friend_group_member", "friend_group_ai", "friend_group_ai_rule", "friend_group_message", "friend_group_plan", "friend_group_summary", "claude_call_log", "muse_wake_log",
                  "watch", "proactive_sent", "lecture_course", "lecture_recording",
                  "chat_turn", "approval_event", "memory_fact", "scheduled_task")
# history: kept, the file's rows go first. A fresh install already has rows here (the request that asked for
# the restore, the network ledger), so these never make a database "not fresh".
_LOG_TABLES = ("audit", "audit_chain", "run_log", "request_log", "chat_turn", "approval_event")
_MERGE_TABLES = frozenset({"egress_event"})
_DECOY_KIND = "decoy"  # safety/outbound.DECOY_KIND (the hidden privacy-canary message)  # hourly counters: the file's counts are added to this PC's
_KEY_TABLES = frozenset({"profile", "setting", "contact", "sender_feedback", "site"})  # keyed rows: the file wins
_VAULT_ROW_TABLES = ("transactions", "bills", "anomalies", "ingested_files", "health_daily", "health_meta",
                     "health_typed")  # must be empty before a restore
_SEALED = ("transactions", "bills", "anomalies")
_NO_ID_REINSERT = ("audit", "run_log", "request_log", "chat_turn", "approval_event")


class RestoreError(ValueError):
    """The restore cannot go ahead. The text is a fixed, owner-facing sentence (never file contents)."""


class PasswordRequired(RestoreError):
    """The file is password-protected and no password was given."""


@dataclass
class RestorePlan:
    sha256: str
    size_bytes: int
    exported_at: str | None
    data_label: str | None
    counts: dict[str, int]
    ignored_tables: list[str] = field(default_factory=list)
    dropped_columns: dict[str, list[str]] = field(default_factory=dict)
    vault: dict[str, int] | None = None  # row counts the file holds for the vault, None when it has none
    vault_available: bool = False
    notes_skipped: int = 0
    encrypted: bool = False
    categories: list[str] | None = None

    def counts_line(self) -> str:
        parts = [f"{n} {t.replace('_', ' ')}" for t, n in self.counts.items() if n]
        if self.vault:
            parts += [f"{n} vault {t.replace('_', ' ')}" for t, n in self.vault.items() if n]
        return ", ".join(parts) if parts else "nothing"

    def as_dict(self) -> dict[str, Any]:
        return {"sha256": self.sha256, "size_bytes": self.size_bytes, "exported_at": self.exported_at,
                "data_label": self.data_label, "counts": self.counts, "counts_line": self.counts_line(),
                "ignored_tables": self.ignored_tables, "dropped_columns": self.dropped_columns,
                "vault": self.vault, "vault_available": self.vault_available,
                "notes_skipped": self.notes_skipped, "encrypted": self.encrypted,
                "categories": self.categories}


def _unpack(file_bytes: bytes) -> bytes:
    if len(file_bytes) > RESTORE_MAX_FILE_BYTES:
        raise RestoreError("That file is larger than 200 MB, so it is not a file this app made.")
    if not file_bytes[:4] == b"PK\x03\x04":
        return file_bytes
    try:
        zf = zipfile.ZipFile(io.BytesIO(file_bytes))
    except zipfile.BadZipFile as exc:
        raise RestoreError("That zip file is damaged, so nothing was restored.") from exc
    infos = zf.infolist()
    if len(infos) != 1:
        raise RestoreError("The zip must hold exactly one .json file, so nothing was restored.")
    info = infos[0]
    name = info.filename
    if (info.is_dir() or name != posixpath.basename(name) or "\\" in name or ".." in name or ":" in name
            or name.startswith("/") or not name.lower().endswith(".json") or info.flag_bits & 0x1):
        raise RestoreError("The zip holds a file name this app does not accept, so nothing was restored.")
    if info.file_size > RESTORE_MAX_UNZIPPED_BYTES:
        raise RestoreError("The file inside the zip is larger than 500 MB, so nothing was restored.")
    try:
        with zf.open(info) as f:
            raw = f.read(RESTORE_MAX_UNZIPPED_BYTES + 1)
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError) as exc:
        raise RestoreError("That zip file is damaged, so nothing was restored.") from exc
    if len(raw) > RESTORE_MAX_UNZIPPED_BYTES:
        raise RestoreError("The file inside the zip is larger than 500 MB, so nothing was restored.")
    return raw


def _load_export(file_bytes: bytes, password: str | None = None) -> dict[str, Any]:
    if is_encrypted_export(file_bytes):
        if len(file_bytes) > RESTORE_MAX_FILE_BYTES:
            raise RestoreError("That file is larger than 200 MB, so it is not a file this app made.")
        file_bytes = decrypt_export(file_bytes, password)  # in memory only; the checks below run on the result
    raw = _unpack(file_bytes)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise RestoreError("That file is not a My data export (it is not valid JSON).") from exc
    if not isinstance(data, dict) or data.get("format") != "campus-secretary-my-data":
        raise RestoreError("That file is not a My data export from this app.")
    if data.get("version") != 1 or isinstance(data.get("version"), bool):
        raise RestoreError("That export has a version this app cannot restore.")
    if not isinstance(data.get("campus"), dict):
        raise RestoreError("That export has no campus data section.")
    return data


def _cell(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float)):
        return value
    if isinstance(value, dict) and set(value) == {"base64"} and isinstance(value["base64"], str):
        try:
            return base64.b64decode(value["base64"], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise RestoreError("The file holds a damaged binary value, so nothing was restored.") from exc
    raise RestoreError("The file holds a value this app does not understand, so nothing was restored.")


def _clean_rows(conn: Any, table: str, rows: Any, dropped: dict[str, list[str]]) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        raise RestoreError("The file is malformed, so nothing was restored.")
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}  # table is from a fixed tuple
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            raise RestoreError("The file is malformed, so nothing was restored.")
        unknown = sorted(str(k) for k in r if k not in cols)
        if unknown:
            dropped.setdefault(table, [])
            dropped[table] = sorted(set(dropped[table]) | set(unknown))
        out.append({k: _cell(v) for k, v in r.items() if k in cols})
    return out


@dataclass
class _Prepared:
    plan: RestorePlan
    campus: dict[str, list[dict[str, Any]]]
    vault_rows: dict[str, list[dict[str, Any]]]
    details: dict[str, str]


def _prepare(conn: Any, vault: Any | None, file_bytes: bytes, password: str | None = None) -> _Prepared:
    data = _load_export(file_bytes, password)
    allowed = set(_CAMPUS_TABLES)
    ignored = sorted(str(t)[:60] for t in data["campus"] if t not in allowed)
    dropped: dict[str, list[str]] = {}
    campus = {t: _clean_rows(conn, t, data["campus"].get(t, []), dropped) for t in _RESTORE_ORDER
              if t in data["campus"]}
    vrows: dict[str, list[dict[str, Any]]] = {}
    details: dict[str, str] = {}
    vault_counts: dict[str, int] | None = None
    v = data.get("vault")
    if v is not None:
        if not isinstance(v, dict):
            raise RestoreError("The file is malformed, so nothing was restored.")
        allowed_vault = set(_VAULT_TABLES) | set(_VAULT_HEALTH_TABLES)
        ignored += sorted(f"vault.{str(t)[:50]}" for t in v if t not in allowed_vault and t != "personal_details")
        pd = v.get("personal_details", {})
        if not isinstance(pd, dict):
            raise RestoreError("The file is malformed, so nothing was restored.")
        for k, val in pd.items():
            if k not in personal_detail.KEYS or not isinstance(val, str):
                ignored.append("vault.personal_details")
                continue
            try:
                personal_detail.validate(k, val)
            except personal_detail.PersonalDetailError as exc:
                raise RestoreError("A personal detail in the file is not valid, so nothing was restored.") from exc
            details[k] = val
        for t in (*_VAULT_TABLES, *_VAULT_HEALTH_TABLES):
            if t not in v:
                continue
            if vault is not None:
                vrows[t] = _clean_rows(vault, t, v[t], dropped)
            elif isinstance(v[t], list):
                vrows[t] = [{k: _cell(x) for k, x in r.items()} for r in v[t] if isinstance(r, dict)]
            else:
                raise RestoreError("The file is malformed, so nothing was restored.")
        vault_counts = {"personal_details": len(details), **{t: len(r) for t, r in vrows.items()}}
    plan = RestorePlan(
        sha256=hashlib.sha256(file_bytes).hexdigest(), size_bytes=len(file_bytes),
        exported_at=str(data.get("exported_at")) if data.get("exported_at") else None,
        data_label=str(data.get("data_label")) if data.get("data_label") else None,
        counts={t: len(r) for t, r in campus.items()}, ignored_tables=sorted(set(ignored)),
        dropped_columns=dropped, vault=vault_counts, vault_available=vault is not None,
        notes_skipped=len(data["notes_index"]) if isinstance(data.get("notes_index"), list) else 0,
        encrypted=is_encrypted_export(file_bytes),
        categories=[str(c)[:40] for c in data["categories"]] if isinstance(data.get("categories"), list) else None)
    return _Prepared(plan, campus, vrows, details)


def _assert_fresh(conn: Any, vault: Any | None, prep: _Prepared) -> None:
    for t in _RESTORE_ORDER:
        if t in _LOG_TABLES or t in _KEY_TABLES or t in _MERGE_TABLES or t == "source":
            continue
        if t == "raw_item":  # the hidden decoy message (privacy canary) is planted on every database
            sql = ("SELECT 1 FROM raw_item r JOIN source s ON s.id = r.source_id "
                   f"WHERE s.kind != '{_DECOY_KIND}' LIMIT 1")
        else:
            sql = f"SELECT 1 FROM {t} LIMIT 1"
        if conn.execute(sql).fetchone() is not None:
            raise RestoreError(RESTORE_NOT_FRESH)
    if vault is not None and prep.vault_rows:
        for t in _VAULT_ROW_TABLES:
            if t in prep.vault_rows and vault.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() is not None:
                raise RestoreError(RESTORE_NOT_FRESH)


def _vault_file_path(vault: Any) -> Path | None:
    try:
        for r in vault.execute("PRAGMA database_list"):
            if r[1] == "main" and r[2]:
                return Path(str(r[2]))
    except Exception:  # noqa: BLE001
        return None
    return None


def _check_health_restore_encryption(vault: Any, vault_rows: dict[str, list[dict[str, Any]]]) -> None:
    if any(vault_rows.get(t) for t in _VAULT_HEALTH_TABLES):
        ok, reason = finance_db.health_encryption_ok(_vault_file_path(vault))
        if not ok:
            raise RestoreError(reason)


def plan_restore(conn: sqlite3.Connection, file_bytes: bytes, *, vault: Any | None = None,
                 password: str | None = None) -> RestorePlan:
    """Validate an export file (JSON, zip or password-protected) and say what restoring it would do. Writes
    nothing. Raises RestoreError with a fixed sentence when the file or this database cannot take a restore
    (PasswordRequired when it is protected and no password was given)."""
    prep = _prepare(conn, vault, file_bytes, password)
    _assert_fresh(conn, vault, prep)
    if vault is not None:
        _check_health_restore_encryption(vault, prep.vault_rows)
    return prep.plan


def _insert(conn: Any, table: str, row: dict[str, Any], *, replace: bool = False) -> None:
    cols = list(row)
    if not cols:
        return
    verb = "INSERT OR REPLACE" if replace else "INSERT"
    conn.execute(f"{verb} INTO {table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                 [row[c] for c in cols])


def _merge_egress(conn: Any, row: dict[str, Any]) -> None:
    row = {k: v for k, v in row.items() if k != "id"}
    if not {"hour", "process", "category", "host", "attempts"} <= set(row):
        return
    conn.execute(
        "INSERT INTO egress_event(hour, process, category, host, port, attempts, blocked) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(hour, process, category, host, port, blocked) DO UPDATE SET attempts = attempts + excluded.attempts",
        (row["hour"], row["process"], row["category"], row["host"], row.get("port"), int(row["attempts"]),
         int(row.get("blocked") or 0)))


def execute_restore(conn: sqlite3.Connection, vault: Any | None, file_bytes: bytes, *, expected_sha256: str,
                    now: datetime, password: str | None = None) -> dict[str, Any]:
    """Put an approved export back into a fresh database, in one transaction (ids kept).

    Run only after the signed token over `expected_sha256` was verified. The notes search index is not
    restored (it is rebuilt from the folder on the next collect). Writes one audit row and one chain row."""
    if not hmac.compare_digest(hashlib.sha256(file_bytes).hexdigest(), str(expected_sha256)):
        raise RestoreError("This is not the file you approved, so nothing was restored.")
    prep = _prepare(conn, vault, file_bytes, password)
    _assert_fresh(conn, vault, prep)
    if vault is not None:
        _check_health_restore_encryption(vault, prep.vault_rows)
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    vault_open = False
    try:
        old = {t: [dict(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY id")] for t in _LOG_TABLES}
        for t in _LOG_TABLES:
            conn.execute(f"DELETE FROM {t}")
        # the decoy is planted again after the restore, so restored ids cannot collide with it
        had_decoy = conn.execute(f"SELECT 1 FROM source WHERE kind = '{_DECOY_KIND}'").fetchone() is not None
        conn.execute(f"DELETE FROM raw_item WHERE source_id IN (SELECT id FROM source WHERE kind = '{_DECOY_KIND}')")
        conn.execute("DELETE FROM source")  # empty shells only: _assert_fresh found no other raw_item
        for t in _RESTORE_ORDER:
            for row in prep.campus.get(t, []):
                if t in _MERGE_TABLES:
                    _merge_egress(conn, row)
                else:
                    if t == "friend":
                        row = {**row, "status": "disconnected", "local_confirmed": 0, "peer_confirmed": 0}
                    elif t == "friend_group_ai":
                        row = {**row, "key_hash": "", "removed_at": row.get("removed_at") or repo.utc_iso(now)}
                    _insert(conn, t, row, replace=t in _KEY_TABLES)
        # rows made on the fresh database (a wipe receipt, say) go after the restored history
        for t in _NO_ID_REINSERT:
            for row in old[t]:
                row.pop("id", None)
                _insert(conn, t, row)
        for row in old["audit_chain"]:
            prev = conn.execute("SELECT entry_hash FROM audit_chain ORDER BY id DESC LIMIT 1").fetchone()
            prev_hash = str(prev["entry_hash"]) if prev else repo.GENESIS_HASH
            row.pop("id", None)
            row["prev_hash"] = prev_hash
            row["entry_hash"] = repo.compute_audit_entry_hash(
                prev_hash, run_id=row["run_id"], node_name=row["node_name"], tier=row["tier"],
                model_id=row["model_id"], latency_ms=int(row["latency_ms"]), status=row["status"],
                error_type=row["error_type"], created_at=row["created_at"])
            _insert(conn, "audit_chain", row)
        if vault is not None and (prep.vault_rows or prep.details):
            if vault.in_transaction:
                vault.commit()
            vault.execute("BEGIN IMMEDIATE")
            vault_open = True
            for t in _VAULT_ROW_TABLES:
                for row in prep.vault_rows.get(t, []):
                    if t in _SEALED and isinstance(row.get("evidence_quote"), str):
                        row["evidence_quote"] = finance_db.seal(row["evidence_quote"])  # this PC's key
                    _insert(vault, t, row)
            for row in prep.vault_rows.get("finance_audit", []):
                row.pop("id", None)
                _insert(vault, "finance_audit", row)
            for k, val in prep.details.items():
                finance_db.set_personal_detail(vault, k, val, now)  # validated above; commits the vault
            vault.commit()
            vault_open = False
        conn.commit()
    except Exception as exc:
        conn.rollback()
        if vault_open:
            vault.rollback()
        if isinstance(exc, RestoreError):
            raise
        raise RestoreError("The file did not fit this version of the app, so nothing was restored.") from exc
    if had_decoy:
        from secretary.safety import outbound  # late: outbound imports this package's neighbours

        outbound.plant_decoy_message(conn, now=now)
    plan = prep.plan
    vault_restored = bool(vault is not None and plan.vault)
    detail = {"rows": sum(plan.counts.values()), "tables": {t: n for t, n in plan.counts.items() if n},
              "vault_rows": sum(n for t, n in (plan.vault or {}).items()) if vault_restored else 0,
              "ignored_tables": plan.ignored_tables[:20], "sha256": plan.sha256[:16],
              "encrypted": plan.encrypted}
    repo.audit(conn, "owner", "my_data_restore", detail, now=now)
    repo.append_audit_chain(conn, run_id=f"restore-{plan.sha256[:12]}", node_name="my_data_restore", tier="T2",
                            status="ok", now=now)
    return {"counts": plan.counts, "vault": plan.vault if vault_restored else None,
            "vault_skipped": bool(plan.vault) and not vault_restored, "ignored_tables": plan.ignored_tables,
            "dropped_columns": plan.dropped_columns, "notes_skipped": plan.notes_skipped,
            "message": f"Restored: {plan.counts_line()}. Your notes index is rebuilt from your folder on the "
                       "next collect."}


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
                 "personal_details": "personal detail", "notes": "indexed note",
                 "health_rows": "daily summary row"}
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
    if scope == "health":
        if vault is None:
            return None
        n = int(vault.execute("SELECT (SELECT COUNT(*) FROM health_daily) + (SELECT COUNT(*) FROM health_typed)")
                .fetchone()[0])
        m = int(vault.execute("SELECT COUNT(*) FROM health_meta").fetchone()[0])
        return DeletePlan("health", "all", "your stored health summaries", {"health_rows": n}) if (n or m) else None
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
    sender_key_gone = ""
    if scope == "source":  # the sender's name, read before the source row is deleted
        r = conn.execute("SELECT kind, name FROM source WHERE id = ?", (source_ids[0],)).fetchone()
        if r is not None and r["kind"] == "outlook":
            sender_key_gone = " ".join(r["name"].split(":", 1)[-1].split()).casefold()
    try:
        _delete_corrections(conn, raw_ids, item_ids, sender_key_gone, counts)
        if opp_ids:
            conn.execute(f"DELETE FROM portfolio_entry WHERE opportunity_id IN ({_in(opp_ids)})", opp_ids)
            conn.execute(f"DELETE FROM opportunity WHERE id IN ({_in(opp_ids)})", opp_ids)
        if item_ids:
            counts["study_blocks"] = conn.execute(
                f"DELETE FROM study_block WHERE item_id IN ({_in(item_ids)})", item_ids).rowcount
            counts["revisions"] = conn.execute(
                f"DELETE FROM item_revision WHERE item_id IN ({_in(item_ids)})", item_ids).rowcount
            conn.execute(f"DELETE FROM item_extra WHERE item_id IN ({_in(item_ids)})", item_ids)
            conn.execute(f"DELETE FROM item_pair WHERE a_id IN ({_in(item_ids)}) OR b_id IN ({_in(item_ids)})", [*item_ids, *item_ids])
            conn.execute(f"DELETE FROM item WHERE id IN ({_in(item_ids)})", item_ids)  # item_fts trigger follows
        if raw_ids:
            from secretary.store import account_vault
            account_vault.purge(conn, raw_ids)  # the vault copies go too (docs/LOYAL_UPGRADES_SPEC.md B4)
            conn.execute(f"DELETE FROM triage_label WHERE raw_item_id IN ({_in(raw_ids)})", raw_ids)
            conn.execute(f"DELETE FROM mail_warning WHERE raw_item_id IN ({_in(raw_ids)})", raw_ids)
            conn.execute(f"DELETE FROM scam_check WHERE raw_item_id IN ({_in(raw_ids)})", raw_ids)
            if scope == "item":
                # keep the (blank) message row: its hash stops the same mail from being read again
                conn.execute(
                    f"UPDATE raw_item SET body_text = ?, title = ?, url = NULL, meta_json = NULL, filtered_detail = NULL WHERE id IN ({_in(raw_ids)})",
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


def _delete_corrections(conn: sqlite3.Connection, raw_ids: list[int], item_ids: list[int], sender: str,
                        counts: dict[str, int]) -> None:
    """What the owner taught about a deleted message goes with it: its corrections, and the example lessons made from
    them (they quote the sender and subject). Sender rules (keep/skip this sender) stay unless the whole source is
    deleted. Deleting a source also removes that sender's lessons and takes it off the keep and skip lists."""
    cids: list[int] = []
    if raw_ids:
        cids += [int(r[0]) for r in conn.execute(
            f"SELECT id FROM correction WHERE raw_item_id IN ({_in(raw_ids)})", raw_ids)]
    if item_ids:
        cids += [int(r[0]) for r in conn.execute(
            f"SELECT id FROM correction WHERE item_id IN ({_in(item_ids)})", item_ids)]
    if sender:
        cids += [int(r[0]) for r in conn.execute("SELECT id FROM correction WHERE sender = ?", (sender,))]
    cids = sorted(set(cids))
    n_lessons = 0
    if cids:
        marks = _in(cids)
        n_lessons += conn.execute(
            f"DELETE FROM lesson WHERE correction_id IN ({marks}) AND kind IN ('triage_example', 'type_example')",
            cids).rowcount
        conn.execute(f"UPDATE lesson SET correction_id = NULL WHERE correction_id IN ({marks})", cids)
        counts["corrections"] = conn.execute(f"DELETE FROM correction WHERE id IN ({marks})", cids).rowcount
    if sender:
        n_lessons += conn.execute("DELETE FROM lesson WHERE sender = ?", (sender,)).rowcount
        from secretary import prefs  # local: prefs imports the store

        if sender in prefs.load_interests(conn).keep_senders + prefs.load_interests(conn).skip_senders:
            prefs.set_sender_rule(conn, sender, None)
    if n_lessons:
        counts["lessons"] = n_lessons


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
    elif scope == "notes_index":
        n = int(conn.execute("SELECT COUNT(*) FROM note_meta").fetchone()[0])
        conn.execute("DELETE FROM note_fts")
        conn.execute("DELETE FROM note_chunk")
        conn.execute("DELETE FROM note_meta")
        conn.commit()
        counts = {"notes": n}
    else:  # health
        if vault is None:
            raise DeleteError("The encrypted vault is closed, so nothing was deleted.")
        n = int(vault.execute("DELETE FROM health_daily").rowcount)
        n += int(vault.execute("DELETE FROM health_typed").rowcount)
        vault.execute("DELETE FROM health_undo")
        vault.execute("DELETE FROM health_meta")
        vault.commit()
        counts = {"health_rows": max(0, n)}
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

def _other_data_files(settings: Settings) -> list[Path]:
    """What the app keeps beside the databases: who may use the Discord bot, the pasted token and mail password,
    the mail vaults per account, and the copy of the database made before mail moved into them."""
    from secretary import secret_store
    from secretary.bot.pairing import PairingStore
    from secretary.store import account_vault

    db = Path(settings.db_path)
    pairing = PairingStore.for_settings(settings)
    found = [pairing.base / ".pairing_key", db.parent / secret_store.FILE_NAME,
             (db.parent / secret_store.FILE_NAME).with_suffix(".tmp")]
    found += pairing.dir.glob("*.json*")
    found += account_vault.vault_dir(db).glob("*.db")
    found += (db.parent / "backup").glob(f"{db.stem}-before-vaults-*.db")
    found += (db.parent / "lectures").rglob("*")
    found.append(db.parent / "bubble-place.json")  # where the owner put the question bubble
    found.append(db.parent / "label_me.md")  # the fill-in label file holds real messages (eval/label_md.py)
    return sorted(p for p in found if p.is_file())


def wipe_everything(settings: Settings, *, now: datetime) -> dict[str, Any]:
    """`decommission_wipe` of both databases (and their keys), after the caller checked the typed word.

    The receipt is cut down to file NAMES and counts; the receipt digest is the one in the wipe itself.
    A fresh, empty campus database is then opened to record that the wipe happened (counts only)."""
    receipt = decommission_wipe([Path(settings.db_path), Path(settings.finance_db_path), *_other_data_files(settings)],
                                now=now)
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
