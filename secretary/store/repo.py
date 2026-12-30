"""All SQL lives here.

Times are stored as UTC ISO-8601 text ("2026-11-28T15:59:00+00:00"), so text order
equals time order. Callers always pass timezone-aware datetimes.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from secretary.domain import ItemRow, Opportunity, RunLogEntry


def utc_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("naive datetime; pass a timezone-aware datetime")
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def content_hash(source_id: int, external_id: str, title: str, body_text: str, url: str | None) -> str:
    h = hashlib.sha256()
    for part in (str(source_id), external_id, title, body_text, url or ""):
        h.update(part.encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


# ---------- sources ----------


_RAW_COLS: dict[str, str] = {}


def _raw_cols(conn: sqlite3.Connection) -> str:
    """Every raw_item column as `r.<col>`, with the body read through vault_body (docs/LOYAL_UPGRADES_SPEC.md B4)."""
    key = "raw_item"
    if key not in _RAW_COLS or "vault_body" not in _RAW_COLS[key]:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(raw_item)")]
        _RAW_COLS[key] = ", ".join("vault_body(r.id, r.body_text) AS body_text" if c == "body_text" else f"r.{c}"
                                   for c in cols)
    return _RAW_COLS[key]

def upsert_source(conn: sqlite3.Connection, kind: str, name: str) -> int:
    conn.execute("INSERT INTO source(kind, name) VALUES (?, ?) ON CONFLICT(name) DO NOTHING", (kind, name))
    conn.commit()
    return conn.execute("SELECT id FROM source WHERE name = ?", (name,)).fetchone()["id"]


def mark_source_run(conn: sqlite3.Connection, source_id: int, *, status: str, when: datetime) -> None:
    conn.execute("UPDATE source SET status = ?, last_run = ? WHERE id = ?", (status, utc_iso(when), source_id))
    conn.commit()


def list_sources(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM source WHERE kind != 'decoy' ORDER BY name").fetchall()


# ---------- raw items ----------

def insert_raw_item(conn: sqlite3.Connection, *, source_id: int, external_id: str, title: str,
                    body_text: str, url: str | None, fetched_at: datetime, label: str,
                    meta_json: str | None = None, received_at: datetime | None = None) -> tuple[int, bool]:
    """Store a fetched item. Returns (raw_item_id, is_new).

    Dedupe is against the LATEST stored version of the same external_id:
    - same content  -> (latest id, False)
    - new content   -> active items from older versions become 'superseded'
                       (e.g. a deadline was moved), and a new row is inserted.
    """
    digest = content_hash(source_id, external_id, title, body_text, url)
    latest = conn.execute(
        "SELECT id, hash FROM raw_item WHERE source_id = ? AND external_id = ? ORDER BY id DESC LIMIT 1",
        (source_id, external_id),
    ).fetchone()
    if latest and latest["hash"] == digest:
        return latest["id"], False
    if latest:
        conn.execute(
            """UPDATE item SET status = 'superseded'
               WHERE status = 'active' AND raw_item_id IN
                 (SELECT id FROM raw_item WHERE source_id = ? AND external_id = ?)""",
            (source_id, external_id),
        )
    cur = conn.execute(
        """INSERT INTO raw_item(source_id, external_id, fetched_at, title, body_text, url, hash, label, meta_json,
                                received_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (source_id, external_id, utc_iso(fetched_at), title, body_text, url, digest, label, meta_json,
         utc_iso(received_at) if received_at else None),
    )
    conn.commit()
    return cur.lastrowid, True


def pending_raw_items(conn: sqlite3.Connection, *, limit: int = 50) -> list[sqlite3.Row]:
    """Latest versions of raw items not yet extracted, oldest first, with source kind and name."""
    return conn.execute(
        f"""SELECT {_raw_cols(conn)}, s.kind AS kind, s.name AS name
           FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE r.extracted_at IS NULL AND r.filtered_reason IS NULL AND s.kind != 'owner'
             AND r.id = (SELECT MAX(id) FROM raw_item
                         WHERE source_id = r.source_id AND external_id = r.external_id)
           ORDER BY r.id LIMIT ?""",
        (limit,),
    ).fetchall()


def drop_reread_reminders(conn: sqlite3.Connection) -> int:
    """A reminder the owner typed has exactly one item, made when he typed it. Older versions read it again as if it
    were a new message, which brought removed reminders back with wrong dates. Returns how many copies went away."""
    n = conn.execute("""UPDATE item SET status = 'superseded'
                        WHERE status = 'active' AND raw_item_id IN (SELECT r.id FROM raw_item r JOIN source s ON s.id = r.source_id
                                                                    WHERE s.kind = 'owner')
                          AND id > (SELECT MIN(o.id) FROM item o WHERE o.raw_item_id = item.raw_item_id)""").rowcount
    conn.commit()
    return n


def count_pending_raw_items(conn: sqlite3.Connection) -> int:
    """How many messages wait to be read by the AI (same rule as pending_raw_items)."""
    return int(conn.execute(
        """SELECT COUNT(*) FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE r.extracted_at IS NULL AND r.filtered_reason IS NULL AND s.kind != 'owner'
             AND r.id = (SELECT MAX(id) FROM raw_item
                         WHERE source_id = r.source_id AND external_id = r.external_id)""").fetchone()[0])


def latest_real_outlook_raw_items(conn: sqlite3.Connection, *, exclude_ids: set[int] | None = None,
                                  limit: int = 30, since: datetime | None = None) -> list[sqlite3.Row]:
    """Latest version of each real Outlook mail, newest first, excluding already-reviewed ids.
    since: only mail fetched from then on (e.g. after a model switch, so reviews score one model)."""
    skip = exclude_ids or set()
    rows = conn.execute(
        f"""SELECT {_raw_cols(conn)}, s.kind AS kind, s.name AS name
           FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE r.label = 'real' AND s.kind = 'outlook'
             AND r.id = (SELECT MAX(id) FROM raw_item
                         WHERE source_id = r.source_id AND external_id = r.external_id)
             AND r.fetched_at >= ?
           ORDER BY r.id DESC""",
        (utc_iso(since) if since else "",),
    ).fetchall()
    return [r for r in rows if int(r["id"]) not in skip][:limit]


def non_noise_items_for_raw(conn: sqlite3.Connection, raw_item_id: int) -> list[sqlite3.Row]:
    """Extracted items (non-noise, not superseded) belonging to one raw_item."""
    return conn.execute(
        """SELECT * FROM item
           WHERE raw_item_id = ? AND type != 'noise' AND status != 'superseded'
           ORDER BY id""",
        (raw_item_id,),
    ).fetchall()


def mark_filtered(conn: sqlite3.Connection, raw_item_id: int, reason: str, *, commit: bool = True,
                  detail: str | None = None) -> None:
    """Skipped by the promo filter: never sent to the LLM, but kept so /skipped can show it.
    `detail` is the local model's triage reason: untrusted text (it read the mail), shown only as a quote."""
    conn.execute("UPDATE raw_item SET filtered_reason = ?, filtered_detail = ? WHERE id = ?",
                 (reason[:80], (detail or "").strip()[:120] or None, raw_item_id))
    if commit:
        conn.commit()


def clear_filtered(conn: sqlite3.Connection, raw_item_ids: list[int]) -> None:
    """Send skipped mail back to the queue: the next collect extracts it."""
    conn.executemany("UPDATE raw_item SET filtered_reason = NULL, filtered_detail = NULL WHERE id = ?", [(i,) for i in raw_item_ids])
    conn.commit()


def requeue_offline_filtered(conn: sqlite3.Connection) -> int:
    """Requeue mail that was keyword-skipped while the AI was off so the AI judges it now."""
    cur = conn.execute(
        "UPDATE raw_item SET filtered_reason = NULL, filtered_detail = NULL "
        "WHERE extracted_at IS NULL AND filtered_reason LIKE 'offline:%'"
    )
    if cur.rowcount:
        conn.commit()
    return int(cur.rowcount or 0)


def filtered_raw_items(conn: sqlite3.Connection, *, since: datetime | None = None,
                       limit: int = 500) -> list[sqlite3.Row]:
    """Skipped mail, newest first, with source kind and name."""
    return conn.execute(
        f"""SELECT {_raw_cols(conn)}, s.kind AS kind, s.name AS name
           FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE r.filtered_reason IS NOT NULL AND r.extracted_at IS NULL AND r.fetched_at >= ?
           ORDER BY r.id DESC LIMIT ?""",
        (utc_iso(since) if since else "", limit),
    ).fetchall()


def skipped_for_review(conn: sqlite3.Connection, *, limit: int = 50) -> list[dict]:
    """Recent skipped mail for the owner's 'why was this skipped?' review (short preview only)."""
    rows = conn.execute(
        """SELECT r.id, r.title, r.fetched_at, r.filtered_reason, r.filtered_detail, vault_body(r.id, r.body_text) AS body_text, s.kind AS kind, s.name AS source_name,
                  t.verdict AS verdict
           FROM raw_item r JOIN source s ON s.id = r.source_id
           LEFT JOIN triage_label t ON t.raw_item_id = r.id
           WHERE r.filtered_reason IS NOT NULL AND r.extracted_at IS NULL
           ORDER BY r.id DESC LIMIT ?""",
        (max(1, min(int(limit), 500)),),
    ).fetchall()
    return [{"id": int(r["id"]), "title": r["title"], "sender": (r["source_name"].split(":", 1)[-1] if r["kind"] == "outlook" else None),
             "fetched_at": r["fetched_at"], "kind": r["kind"],
             "filtered_reason": r["filtered_reason"], "filtered_detail": r["filtered_detail"],
             "preview": " ".join((r["body_text"] or "").split())[:200],
             "verdict": r["verdict"]} for r in rows]


def label_skip(conn: sqlite3.Connection, raw_item_id: int, verdict: str, *, now: datetime,
               extra: dict | None = None) -> None:
    """Owner's verdict on one skipped mail (a re-label replaces the earlier one).

    wrong_skip also sends the mail back to the queue so the next collect extracts it.
    """
    if verdict not in ("correct_skip", "wrong_skip"):
        raise ValueError("verdict must be correct_skip or wrong_skip")
    row = conn.execute("SELECT id, filtered_reason FROM raw_item WHERE id = ?", (raw_item_id,)).fetchone()
    if row is None:
        raise ValueError(f"no mail #{raw_item_id}")
    existing = conn.execute("SELECT reason FROM triage_label WHERE raw_item_id = ?", (raw_item_id,)).fetchone()
    if row["filtered_reason"] is None and existing is None:
        raise ValueError(f"mail #{raw_item_id} was not skipped")
    reason = row["filtered_reason"] if row["filtered_reason"] is not None else existing["reason"]
    conn.execute(
        """INSERT INTO triage_label(raw_item_id, verdict, reason, labelled_at) VALUES (?, ?, ?, ?)
           ON CONFLICT(raw_item_id) DO UPDATE SET verdict = excluded.verdict,
             reason = excluded.reason, labelled_at = excluded.labelled_at""",
        (raw_item_id, verdict, reason, utc_iso(now)),
    )
    if verdict == "wrong_skip" and row["filtered_reason"] is not None:
        conn.execute("UPDATE raw_item SET filtered_reason = NULL, filtered_detail = NULL WHERE id = ?", (raw_item_id,))
    audit(conn, "owner", f"triage_{verdict}", {"raw_item_id": raw_item_id, "reason": reason, **(extra or {})},
          now=now, commit=False)
    conn.commit()


def triage_label_counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts = {"correct_skip": 0, "wrong_skip": 0}
    for r in conn.execute("SELECT verdict, COUNT(*) AS n FROM triage_label GROUP BY verdict"):
        counts[r["verdict"]] = int(r["n"])
    return counts


def recent_items(conn: sqlite3.Connection, item_type: str, *, since: datetime,
                 limit: int = 50) -> list[sqlite3.Row]:
    """Active, non-suspicious items of one type created since `since`, newest first."""
    return conn.execute(
        """SELECT * FROM item WHERE status = 'active' AND suspicious = 0 AND type = ?
             AND created_at >= ? ORDER BY id DESC LIMIT ?""",
        (item_type, utc_iso(since), limit),
    ).fetchall()


def mark_extracted(conn: sqlite3.Connection, raw_item_id: int, *, now: datetime,
                   commit: bool = True) -> None:
    conn.execute("UPDATE raw_item SET extracted_at = ? WHERE id = ?", (utc_iso(now), raw_item_id))
    if commit:
        conn.commit()


# ---------- items ----------

def insert_item(conn: sqlite3.Connection, raw_item_id: int, item: ItemRow, *, now: datetime,
                commit: bool = True) -> int:
    cur = conn.execute(
        """INSERT INTO item(raw_item_id, type, title, course, due_at, time_known, weight,
                            confidence, evidence_quote, suspicious, created_at, life_kind)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (raw_item_id, item.type, item.title, item.course,
         utc_iso(item.due_at) if item.due_at else None, int(item.time_known), item.weight,
         item.confidence, item.evidence_quote, int(item.suspicious), utc_iso(now),
         item.life_kind or "none"),
    )
    if commit:
        conn.commit()
    return cur.lastrowid


def items_due_between(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[sqlite3.Row]:
    """Active, non-suspicious deadlines and events with start <= due_at < end, without what the AI set aside as not for
    the owner (`item_care.not_for_you` lists those)."""
    return conn.execute(
        """SELECT * FROM item
           WHERE status = 'active' AND suspicious = 0 AND type IN ('deadline', 'event')
             AND id NOT IN (SELECT item_id FROM item_extra WHERE for_you = 'no')
             AND due_at >= ? AND due_at < ?
           ORDER BY due_at, id""",
        (utc_iso(start), utc_iso(end)),
    ).fetchall()


def missed_deadlines(conn: sqlite3.Connection, *, since: datetime, until: datetime) -> list[sqlite3.Row]:
    """Active, non-suspicious deadlines with since <= due_at < until (UTC comparison)."""
    return conn.execute(
        """SELECT * FROM item
           WHERE status = 'active' AND suspicious = 0 AND type = 'deadline'
             AND due_at >= ? AND due_at < ?
           ORDER BY due_at, id""",
        (utc_iso(since), utc_iso(until)),
    ).fetchall()


def done_count_since(conn: sqlite3.Connection, since: datetime) -> int:
    """Count of owner 'done' audit events with ts >= since (UTC comparison)."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM audit WHERE event = 'done' AND ts >= ?",
        (utc_iso(since),),
    ).fetchone()
    return int(row["n"]) if row else 0


def urgent_unalerted(conn: sqlite3.Connection, *, now: datetime, within: timedelta) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM item
           WHERE status = 'active' AND suspicious = 0 AND type = 'deadline' AND alerted_at IS NULL
             AND id NOT IN (SELECT item_id FROM item_extra WHERE for_you = 'no')
             AND due_at >= ? AND due_at < ? AND (snoozed_until IS NULL OR snoozed_until <= ?)
           ORDER BY due_at, id""",
        (utc_iso(now), utc_iso(now + within), utc_iso(now)),
    ).fetchall()


def raw_item_source(conn: sqlite3.Connection, raw_item_id: int) -> sqlite3.Row | None:
    """Return source (kind, name) for a raw_item_id."""
    return conn.execute(
        """SELECT s.kind AS kind, s.name AS name
           FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE r.id = ?""",
        (raw_item_id,),
    ).fetchone()


def deadline_candidates(conn: sqlite3.Connection, *, raw_item_id: int, exclude_item_id: int) -> list[sqlite3.Row]:
    """Deadlines a new item could replace: active ones anywhere, plus ones just superseded by
    this page's own update (same source and external id), newest first."""
    return conn.execute(
        """SELECT i.*, s.kind AS source_kind, s.name AS source_name FROM item i
           JOIN raw_item r ON r.id = i.raw_item_id
           JOIN source s ON s.id = r.source_id
           WHERE i.type = 'deadline' AND i.due_at IS NOT NULL AND i.id != ? AND i.suspicious = 0
             AND i.raw_item_id != ?  -- items from the same message are siblings, never a move
             AND (i.status = 'active'
                  OR (i.status = 'superseded' AND i.raw_item_id IN (
                        SELECT o.id FROM raw_item o JOIN raw_item n
                          ON n.source_id = o.source_id AND n.external_id = o.external_id
                        WHERE n.id = ? AND o.id != n.id)))
           ORDER BY i.id DESC""",
        (exclude_item_id, raw_item_id, raw_item_id),
    ).fetchall()


def insert_item_revision(
    conn: sqlite3.Connection,
    *,
    item_id: int,
    prev_due_date: str | None,
    prev_due_time: str | None,
    new_due_date: str | None,
    new_due_time: str | None,
    source_authority: int,
    evidence_quote: str,
    now: datetime,
    commit: bool = False,
) -> int:
    cur = conn.execute(
        """INSERT INTO item_revision(item_id, prev_due_date, prev_due_time, new_due_date, new_due_time,
                                     source_authority, evidence_quote, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            item_id,
            prev_due_date,
            prev_due_time,
            new_due_date,
            new_due_time,
            source_authority,
            evidence_quote[:500],
            utc_iso(now),
        ),
    )
    if commit:
        conn.commit()
    return cur.lastrowid


def list_item_revisions(conn: sqlite3.Connection, item_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM item_revision WHERE item_id = ? ORDER BY id",
        (item_id,),
    ).fetchall()


def mark_deadline_moved(conn: sqlite3.Connection, *, new_item_id: int, old_item_id: int, old_due_iso: str,
                        now: datetime) -> None:
    """The old item is superseded; the new one remembers the old due time. No commit."""
    conn.execute("UPDATE item SET status = 'superseded' WHERE id = ? AND status = 'active'", (old_item_id,))
    conn.execute("UPDATE item SET previous_due_at = ?, due_changed_at = ? WHERE id = ?",
                 (old_due_iso, utc_iso(now), new_item_id))
    mark_study_plan_stale(conn, now=now, item_id=old_item_id, commit=False)  # its study blocks no longer fit


def recently_moved(conn: sqlite3.Connection, *, since: datetime) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM item WHERE status = 'active' AND suspicious = 0 AND previous_due_at IS NOT NULL
             AND due_changed_at >= ? ORDER BY due_at, id""",
        (utc_iso(since),),
    ).fetchall()


def unalerted_moves(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM item WHERE status = 'active' AND suspicious = 0 AND previous_due_at IS NOT NULL
             AND moved_alerted_at IS NULL ORDER BY id""",
    ).fetchall()


def mark_move_alerted(conn: sqlite3.Connection, item_ids: list[int], *, now: datetime) -> None:
    conn.executemany("UPDATE item SET moved_alerted_at = ? WHERE id = ?", [(utc_iso(now), i) for i in item_ids])
    conn.commit()


def snooze_item(conn: sqlite3.Connection, item_id: int, *, until: datetime) -> bool:
    """No urgent alert before `until`; the alert is re-armed so it comes again after that."""
    cur = conn.execute("UPDATE item SET snoozed_until = ?, alerted_at = NULL WHERE id = ? AND status = 'active'",
                       (utc_iso(until), item_id))
    conn.commit()
    return cur.rowcount == 1


def mark_alerted(conn: sqlite3.Connection, item_ids: list[int], *, now: datetime) -> None:
    conn.executemany("UPDATE item SET alerted_at = ? WHERE id = ?", [(utc_iso(now), i) for i in item_ids])
    conn.commit()


# ---- message warnings (docs/TRUST_UPGRADES_SPEC.md U3) --------------------------------------------------

MAIL_WARNING_DMS_PER_DAY = 5


def add_mail_warnings(conn: sqlite3.Connection, raw_item_id: int, warnings: list[tuple[str, str]], *,
                      now: datetime, commit: bool = True) -> int:
    """Store (code, severity) pairs for one message; a code already stored for it is left alone."""
    n = 0
    for code, severity in warnings:
        n += conn.execute(
            "INSERT OR IGNORE INTO mail_warning(raw_item_id, code, severity, created_at) VALUES (?, ?, ?, ?)",
            (raw_item_id, code, severity, utc_iso(now))).rowcount
    if commit:
        conn.commit()
    return n


def mail_warning_rows(conn: sqlite3.Connection, raw_item_id: int, *, include_dismissed: bool = False) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM mail_warning WHERE raw_item_id = ?" + ("" if include_dismissed else " AND dismissed_at IS NULL")
        + " ORDER BY id", (raw_item_id,)).fetchall()


def has_high_mail_warning(conn: sqlite3.Connection, raw_item_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM mail_warning WHERE raw_item_id = ? AND severity = 'high' AND dismissed_at IS NULL LIMIT 1",
        (raw_item_id,)).fetchone() is not None


def mark_items_suspicious_for_raw(conn: sqlite3.Connection, raw_item_id: int, *, commit: bool = True) -> int:
    """A message with a high warning: every item made from it is held as data."""
    n = conn.execute("UPDATE item SET suspicious = 1 WHERE raw_item_id = ? AND suspicious = 0",
                     (raw_item_id,)).rowcount
    if commit:
        conn.commit()
    return n


def warned_raw_item_ids(conn: sqlite3.Connection, *, limit: int = 50) -> list[int]:
    """Messages with an open (not dismissed) warning: high first, then newest."""
    return [int(r[0]) for r in conn.execute(
        """SELECT raw_item_id FROM mail_warning WHERE dismissed_at IS NULL
           GROUP BY raw_item_id
           ORDER BY MIN(CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END), raw_item_id DESC
           LIMIT ?""", (limit,))]


def raw_item_mail(conn: sqlite3.Connection, raw_item_id: int) -> sqlite3.Row | None:
    """A stored message with its source: title, body, meta_json, sender (source name) and when it arrived."""
    return conn.execute(
        """SELECT r.id, r.title, vault_body(r.id, r.body_text) AS body_text, r.meta_json, r.fetched_at, r.filtered_reason, s.kind AS kind, s.name AS name
           FROM raw_item r JOIN source s ON s.id = r.source_id WHERE r.id = ?""", (raw_item_id,)).fetchone()


def dismiss_mail_warnings(conn: sqlite3.Connection, raw_item_id: int, *, now: datetime) -> tuple[int, int]:
    """The owner says this message is fine: its warnings stop counting and its items are no longer held.
    Only this message is touched. Returns (warnings dismissed, items released)."""
    dismissed = conn.execute(
        "UPDATE mail_warning SET dismissed_at = ? WHERE raw_item_id = ? AND dismissed_at IS NULL",
        (utc_iso(now), raw_item_id)).rowcount
    released = conn.execute("UPDATE item SET suspicious = 0 WHERE raw_item_id = ? AND suspicious = 1",
                            (raw_item_id,)).rowcount if dismissed else 0
    conn.commit()
    return dismissed, released


def unalerted_high_mail_warnings(conn: sqlite3.Connection, *, since: datetime) -> list[int]:
    """Messages with an open high warning that no Discord DM has covered yet, oldest first."""
    return [int(r[0]) for r in conn.execute(
        """SELECT raw_item_id FROM mail_warning
           WHERE severity = 'high' AND dismissed_at IS NULL AND alerted_at IS NULL AND created_at >= ?
           GROUP BY raw_item_id ORDER BY raw_item_id""", (utc_iso(since),))]


def mark_mail_warnings_alerted(conn: sqlite3.Connection, raw_item_id: int, *, now: datetime) -> None:
    conn.execute("UPDATE mail_warning SET alerted_at = ? WHERE raw_item_id = ? AND alerted_at IS NULL",
                 (utc_iso(now), raw_item_id))
    conn.commit()


def mail_warning_dms_since(conn: sqlite3.Connection, *, since: datetime) -> int:
    """Warning DMs sent since `since` (the day's limit counts these)."""
    return int(conn.execute("SELECT COUNT(*) FROM audit WHERE event = 'mail_warning_dm' AND ts >= ?",
                            (utc_iso(since),)).fetchone()[0])


def upsert_scam_check(
    conn: sqlite3.Connection,
    raw_item_id: int,
    *,
    status: str,
    verdict: str,
    pretends_to_be: str = "none",
    wants: str = "nothing",
    reason: str = "",
    quote: str = "",
    raised_by: str = "",
    now: datetime,
    commit: bool = True,
) -> None:
    """Store or update the local AI scam check for one message."""
    conn.execute(
        """INSERT INTO scam_check(raw_item_id, status, verdict, pretends_to_be, wants, reason, quote, raised_by, checked_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(raw_item_id) DO UPDATE SET
             status=excluded.status, verdict=excluded.verdict, pretends_to_be=excluded.pretends_to_be,
             wants=excluded.wants, reason=excluded.reason, quote=excluded.quote,
             raised_by=excluded.raised_by, checked_at=excluded.checked_at""",
        (raw_item_id, status, verdict, pretends_to_be, wants, reason, quote, raised_by, utc_iso(now)),
    )
    if commit:
        conn.commit()


def get_scam_check(conn: sqlite3.Connection, raw_item_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM scam_check WHERE raw_item_id = ?", (raw_item_id,)).fetchone()


SCAM_CHECK_DAYS = 14  # older mail was read before this check existed: judging all of it at once only brings old alarms


def unchecked_scam_raw_ids(conn: sqlite3.Connection, *, now: datetime, limit: int = 10000) -> list[int]:
    """Recent mail not yet checked by the AI (e.g. collected while the AI was off)."""
    rows = conn.execute(
        """SELECT r.id FROM raw_item r JOIN source s ON s.id = r.source_id
           LEFT JOIN scam_check sc ON sc.raw_item_id = r.id
           WHERE s.kind IN ('outlook', 'whatsapp') AND (sc.raw_item_id IS NULL OR sc.status = 'not_checked')
             AND r.fetched_at >= ?
           ORDER BY r.id DESC LIMIT ?""",
        (utc_iso(now - timedelta(days=SCAM_CHECK_DAYS)), limit),
    ).fetchall()
    return [int(r[0]) for r in rows]


def week_fact_counts(conn: sqlite3.Connection, *, since: datetime) -> dict[str, int]:
    """Stored factual counts for the last 7 days (never estimates of time or money saved)."""
    ts = utc_iso(since)
    messages_read = int(conn.execute(
        """SELECT COUNT(*) FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE s.kind != 'decoy' AND r.fetched_at >= ?""",
        (ts,),
    ).fetchone()[0])
    things_to_do = int(conn.execute(
        """SELECT COUNT(*) FROM item i JOIN raw_item r ON r.id = i.raw_item_id
           JOIN source s ON s.id = r.source_id
           WHERE s.kind != 'decoy' AND i.suspicious = 0 AND i.created_at >= ?""",
        (ts,),
    ).fetchone()[0])
    warnings_shown = int(conn.execute(
        """SELECT COUNT(DISTINCT w.raw_item_id) FROM mail_warning w
           JOIN raw_item r ON r.id = w.raw_item_id JOIN source s ON s.id = r.source_id
           WHERE s.kind != 'decoy' AND w.created_at >= ?""",
        (ts,),
    ).fetchone()[0])
    return {
        "messages_read": messages_read,
        "things_to_do": things_to_do,
        "warnings_shown": warnings_shown,
    }


def suspicious_items(conn: sqlite3.Connection, *, since: datetime) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM item WHERE suspicious = 1 AND created_at >= ? ORDER BY id", (utc_iso(since),)
    ).fetchall()


def item_with_source(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT i.*, s.kind AS kind, s.name AS source_name FROM item i
           JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id WHERE i.id = ?""",
        (item_id,),
    ).fetchone()


_LMS_LABELS = {"blackboard": "Blackboard", "canvas": "Canvas", "moodle": "Moodle", "portal": "Student portal"}


def source_display_label(kind: str, name: str) -> tuple[str, str]:
    """(plain label, group) for a source. Group is lms | email | timetable | other.

    The sender text in an email label comes from the mail itself: untrusted, escape it when shown."""
    k = (kind or "").strip().lower()
    if k in _LMS_LABELS:
        return _LMS_LABELS[k], "lms"
    if k == "outlook":
        sender = (name or "").split(":", 1)[-1].strip() or "an unknown sender"
        return f"Email from {sender}", "email"
    if k == "ics":
        return ("Timetable", "timetable") if "timetable" in (name or "").lower() else ("Calendar feed", "timetable")
    return {"web": "Web page", "pdf": "PDF", "owner": "Your reminder", "manual": "Added by you"}.get(k, "Other source"), "other"


def _safe_http_url(url: str | None) -> str | None:
    u = (url or "").strip()
    return u[:500] if u.lower().startswith(("http://", "https://")) else None


def item_provenance(conn: sqlite3.Connection, item_id: int) -> dict | None:
    """Where an item's date came from, read from SQLite only (no model). None if there is no such item.

    Every text field (subject, quote, sender in the label, url) is untrusted display text."""
    from secretary.pipeline import deadlines  # lazy: deadlines imports this module

    row = conn.execute(
        """SELECT i.*, r.title AS subject, r.fetched_at AS received_at, r.url AS url, r.meta_json AS meta_json,
                  s.kind AS source_kind, s.name AS source_name
           FROM item i JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id
           WHERE i.id = ?""",
        (item_id,),
    ).fetchone()
    if row is None:
        return None
    label, group = source_display_label(row["source_kind"], row["source_name"])
    auth = deadlines.classify_source_authority(row["source_kind"], row["source_name"])
    revisions = [{
        "prev_due_date": rev["prev_due_date"], "prev_due_time": rev["prev_due_time"],
        "new_due_date": rev["new_due_date"], "new_due_time": rev["new_due_time"],
        "authority": int(rev["source_authority"]),
        "authority_name": deadlines.authority_name(int(rev["source_authority"])),
        "evidence_quote": rev["evidence_quote"], "created_at": rev["created_at"],
        "source_label": label,  # the revision was recorded from this item's own message
    } for rev in list_item_revisions(conn, item_id)]
    return {
        "item_id": int(row["id"]), "title": row["title"], "course": row["course"], "type": row["type"],
        "status": row["status"], "suspicious": bool(row["suspicious"]),
        "due_at": row["due_at"], "time_known": bool(row["time_known"]), "previous_due_at": row["previous_due_at"],
        "source_kind": row["source_kind"], "source_group": group, "source_label": label,
        "subject": row["subject"], "received_at": row["received_at"],
        "evidence_quote": row["evidence_quote"],
        "url": _safe_http_url(row["url"]) if group == "lms" else None,
        "authority": auth, "authority_name": deadlines.authority_name(auth),
        "revisions": revisions,
        "cleaning": _cleaning_line(row["meta_json"]),
    }


def item_source_text(conn: sqlite3.Connection, item_id: int) -> dict | None:
    """The stored message an item came from: its text and where it came in. Untrusted display text."""
    row = conn.execute(
        "SELECT r.body_text, r.external_id FROM item i JOIN raw_item r ON r.id = i.raw_item_id WHERE i.id = ?",
        (item_id,)).fetchone()
    return None if row is None else {"text": row["body_text"] or "", "external_id": row["external_id"]}


def _cleaning_line(meta_json: str | None) -> str | None:
    """"Cleaned before the model read it: ..." from the mail's stored counts (docs/LOYAL_UPGRADES_SPEC.md A4)."""
    from secretary.safety.mail_clean import summary_line

    try:
        meta = json.loads(meta_json) if meta_json else None
    except (TypeError, ValueError):
        return None
    return summary_line(meta.get("cleaning")) if isinstance(meta, dict) and meta.get("cleaning") else None


def cleaning_totals(conn: sqlite3.Connection, *, since: datetime) -> dict[str, int]:
    """Counts removed from mail fetched since `since`, for Home: {"mails": n, "trackers": n, "scripts": n, ...}."""
    totals = {"mails": 0, "trackers": 0, "remote_images": 0, "scripts": 0, "active_content": 0,
              "hidden_instructions": 0}
    for (meta_json,) in conn.execute("SELECT meta_json FROM raw_item WHERE fetched_at >= ? AND meta_json IS NOT NULL",
                                     (since.isoformat(),)):
        try:
            c = (json.loads(meta_json) or {}).get("cleaning") or {}
        except (TypeError, ValueError, AttributeError):
            continue
        if not c:
            continue
        totals["mails"] += 1
        totals["trackers"] += int(c.get("tracking_pixels", 0)) + int(c.get("tracking_links", 0))
        totals["remote_images"] += int(c.get("remote_images", 0))
        totals["scripts"] += int(c.get("scripts", 0)) + int(c.get("script_links", 0)) + int(c.get("event_handlers", 0))
        totals["active_content"] += int(c.get("active_content", 0))
        totals["hidden_instructions"] += int(c.get("hidden_instructions", 0))
    return totals


def record_sender_feedback(conn: sqlite3.Connection, sender: str, *, kept: bool, now: datetime) -> sqlite3.Row:
    key = sender.strip().casefold()
    conn.execute(
        """INSERT INTO sender_feedback(sender, dismissed_count, kept_count, updated_at) VALUES (?, ?, ?, ?)
           ON CONFLICT(sender) DO UPDATE SET dismissed_count = dismissed_count + excluded.dismissed_count,
             kept_count = kept_count + excluded.kept_count, updated_at = excluded.updated_at""",
        (key, 0 if kept else 1, 1 if kept else 0, utc_iso(now)),
    )
    conn.commit()
    return conn.execute("SELECT * FROM sender_feedback WHERE sender = ?", (key,)).fetchone()


def muted_senders(conn: sqlite3.Connection, *, threshold: int) -> set[str]:
    """Senders the owner dismissed `threshold`+ times and never kept anything from."""
    return {r["sender"] for r in conn.execute(
        "SELECT sender FROM sender_feedback WHERE dismissed_count >= ? AND kept_count = 0", (threshold,))}


def mute_sender(conn: sqlite3.Connection, sender: str, *, threshold: int, now: datetime) -> None:
    """Skip this sender from now on (the same mute three 'Not relevant' taps give): the dismissed count
    is raised to `threshold` and the kept count cleared. A keep word in the owner's interests still wins."""
    key = sender.strip().casefold()
    conn.execute(
        """INSERT INTO sender_feedback(sender, dismissed_count, kept_count, updated_at) VALUES (?, ?, 0, ?)
           ON CONFLICT(sender) DO UPDATE SET dismissed_count = MAX(dismissed_count, excluded.dismissed_count),
             kept_count = 0, updated_at = excluded.updated_at""",
        (key, threshold, utc_iso(now)),
    )
    conn.commit()


def dismiss_item(conn: sqlite3.Connection, item_id: int) -> bool:
    """'Not relevant': the item leaves every list (stored as done; the audit log says why)."""
    return mark_done(conn, item_id)


def mark_done(conn: sqlite3.Connection, item_id: int, *, now: datetime | None = None) -> bool:
    cur = conn.execute("UPDATE item SET status = 'done' WHERE id = ? AND status = 'active'", (item_id,))
    if cur.rowcount == 1:  # its future study blocks are no longer needed: offer a re-plan
        mark_study_plan_stale(conn, now=now or datetime.now(timezone.utc), item_id=item_id, commit=False)
    conn.commit()
    return cur.rowcount == 1


# ---------- settings ----------

def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO setting(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def is_paused(conn: sqlite3.Connection) -> bool:
    return get_setting(conn, "paused", "0") == "1"


def set_paused(conn: sqlite3.Connection, paused: bool) -> None:
    set_setting(conn, "paused", "1" if paused else "0")


# ---------- logs ----------

def audit(conn: sqlite3.Connection, actor: str, event: str, detail: dict, *, now: datetime,
          commit: bool = True, request_id: int | None = None) -> None:
    """Record an action or decision. Never put email bodies or secrets in detail.

    `request_id` (docs/PRIVACY_PROOF_SPEC.md B1) links an owner change to the `request_log` row that asked for
    it; for owner events it defaults to the request currently being served."""
    if actor == "owner" and request_id is None:
        from secretary import requestlog  # local: requestlog imports this module

        request_id = requestlog.current()
    if request_id is not None and "request_id" not in detail:
        detail = {**detail, "request_id": int(request_id)}
    conn.execute(
        "INSERT INTO audit(ts, actor, event, detail) VALUES (?, ?, ?, ?)",
        (utc_iso(now), actor, event, json.dumps(detail, ensure_ascii=False, sort_keys=True)),
    )
    if commit:
        conn.commit()


GENESIS_HASH = "0" * 64


def compute_audit_entry_hash(
    prev_hash: str,
    *,
    run_id: str,
    node_name: str,
    tier: str,
    model_id: str,
    latency_ms: int,
    status: str,
    error_type: str | None,
    created_at: str,
) -> str:
    payload = json.dumps(
        {
            "run_id": run_id,
            "node_name": node_name,
            "tier": tier,
            "model_id": model_id,
            "latency_ms": int(latency_ms),
            "status": status,
            "error_type": error_type,
            "created_at": created_at,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(f"{prev_hash}|{payload}".encode("utf-8")).hexdigest()


def append_audit_chain(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    node_name: str,
    tier: str,
    model_id: str = "",
    latency_ms: int = 0,
    status: str = "ok",
    error_type: str | None = None,
    now: datetime,
) -> str:
    """Append a privacy-safe tamper-evident row to `audit_chain` and return its entry_hash."""
    row = conn.execute("SELECT entry_hash FROM audit_chain ORDER BY id DESC LIMIT 1").fetchone()
    prev_hash = str(row["entry_hash"]) if row else GENESIS_HASH
    created_at = utc_iso(now)
    entry_hash = compute_audit_entry_hash(
        prev_hash,
        run_id=run_id,
        node_name=node_name,
        tier=tier,
        model_id=model_id,
        latency_ms=latency_ms,
        status=status,
        error_type=error_type,
        created_at=created_at,
    )
    conn.execute(
        """INSERT INTO audit_chain(prev_hash, entry_hash, run_id, node_name, tier, model_id,
                                   latency_ms, status, error_type, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            prev_hash,
            entry_hash,
            run_id,
            node_name,
            tier,
            model_id,
            int(latency_ms),
            status,
            error_type,
            created_at,
        ),
    )
    conn.commit()
    return entry_hash


def verify_audit_chain(conn: sqlite3.Connection) -> tuple[bool, int]:
    """Verify the entire `audit_chain` hash sequence. Returns (ok, checked_count)."""
    rows = conn.execute("SELECT * FROM audit_chain ORDER BY id ASC").fetchall()
    expected_prev = GENESIS_HASH
    for r in rows:
        if r["prev_hash"] != expected_prev:
            return False, int(r["id"])
        expected_hash = compute_audit_entry_hash(
            r["prev_hash"],
            run_id=r["run_id"],
            node_name=r["node_name"],
            tier=r["tier"],
            model_id=r["model_id"],
            latency_ms=int(r["latency_ms"]),
            status=r["status"],
            error_type=r["error_type"],
            created_at=r["created_at"],
        )
        if r["entry_hash"] != expected_hash:
            return False, int(r["id"])
        expected_prev = r["entry_hash"]
    return True, len(rows)


def search_items_fts(conn: sqlite3.Connection, query: str, *, limit: int = 15) -> list[sqlite3.Row]:
    """Full-text search across item title, course, and evidence_quote via SQLite FTS5."""
    tokens = re.findall(r"[A-Za-z0-9_\u4e00-\u9fff]+", query or "")
    if not tokens:
        return []
    fts_expr = " AND ".join(f'"{t}"*' for t in tokens[:8])
    try:
        return conn.execute(
            """SELECT i.*, bm25(item_fts) AS rank
               FROM item_fts
               JOIN item i ON i.id = item_fts.rowid
               WHERE item_fts MATCH ? AND i.status != 'superseded'
               ORDER BY rank, i.id DESC
               LIMIT ?""",
            (fts_expr, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []


def update_item_due(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    due_at: datetime,
    time_known: bool,
    now: datetime,
) -> bool:
    """Owner manual date/time fix from Discord modal."""
    cur = conn.execute(
        "UPDATE item SET due_at = ?, time_known = ?, due_changed_at = ? WHERE id = ? AND status = 'active'",
        (utc_iso(due_at), int(time_known), utc_iso(now), item_id),
    )
    conn.commit()
    return cur.rowcount == 1


ITEM_TEXT_MAX = 120


def update_item_text(conn: sqlite3.Connection, item_id: int, *, title: str | None = None,
                     course: str | None = None, now: datetime) -> list[str]:
    """Owner-typed correction of an item's title and/or course (one line each, at most 120 characters;
    an empty course clears it). Returns the names of the fields changed ([] if the item does not exist
    or nothing differed). The audit row names the fields, never the new text."""
    row = conn.execute("SELECT title, course FROM item WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return []
    changed: list[str] = []
    sets: list[str] = []
    params: list[object] = []
    if title is not None and title != row["title"]:
        sets.append("title = ?")
        params.append(title)
        changed.append("title")
    if course is not None and (course or None) != row["course"]:
        sets.append("course = ?")
        params.append(course or None)
        changed.append("course")
    if not sets:
        return []
    conn.execute(f"UPDATE item SET {', '.join(sets)} WHERE id = ?", (*params, item_id))
    audit(conn, "owner", "item_text_fix", {"item_id": item_id, "fields": changed}, now=now, commit=False)
    conn.commit()
    return changed


def mark_item_optional(conn: sqlite3.Connection, item_id: int) -> bool:
    """Mark a deadline/event as optional ('event') so it no longer triggers mandatory deadline alerts."""
    cur = conn.execute(
        "UPDATE item SET type = 'event' WHERE id = ? AND status = 'active'",
        (item_id,),
    )
    conn.commit()
    return cur.rowcount == 1


def recent_audit_chain(conn: sqlite3.Connection, *, limit: int = 50) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM audit_chain ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()


def recent_dead_letters(conn: sqlite3.Connection, *, limit: int = 30) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT id, ts, actor, event, detail FROM audit
           WHERE event = 'dead_letter'
           ORDER BY id DESC LIMIT ?""",
        (limit,),
    ).fetchall()


def retry_dead_letter(conn: sqlite3.Connection, raw_item_id: int) -> bool:
    """Re-queue a raw_item so the next collect retries it."""
    cur = conn.execute(
        "UPDATE raw_item SET extracted_at = NULL, filtered_reason = NULL, filtered_detail = NULL WHERE id = ?",
        (raw_item_id,),
    )
    conn.commit()
    return cur.rowcount == 1


def log_run(conn: sqlite3.Connection, entry: RunLogEntry) -> None:
    conn.execute(
        """INSERT INTO run_log(started, finished, step, tokens_in, tokens_out, model, ms, error)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (utc_iso(entry.started), utc_iso(entry.finished), entry.step, entry.tokens_in,
         entry.tokens_out, entry.model, entry.ms, entry.error),
    )
    conn.commit()


# ---------- profile ----------

def get_profile(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM profile").fetchall()
    return {r["key"]: r["value"] for r in rows}


def set_profile(conn: sqlite3.Connection, profile_dict: dict[str, str]) -> None:
    for k, v in profile_dict.items():
        conn.execute(
            "INSERT INTO profile(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (k, str(v)),
        )
    conn.commit()


# ---------- opportunity ----------

def insert_opportunity(conn: sqlite3.Connection, opp: Opportunity) -> int:
    deadline_str = utc_iso(opp.deadline) if opp.deadline else None
    cur = conn.execute(
        """
        INSERT INTO opportunity(
            item_id, name, organiser, official_url, deadline, deadline_time_known,
            eligibility_json, deliverables_json, prizes_json, conflicts_json, missing_json,
            fit_score, fit_reason, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            opp.item_id, opp.name, opp.organiser, opp.official_url, deadline_str,
            int(opp.deadline_time_known),
            json.dumps(opp.eligibility), json.dumps(opp.deliverables), json.dumps(opp.prizes),
            json.dumps(opp.conflicts), json.dumps(opp.missing_items),
            opp.fit_score, opp.fit_reason, opp.status
        ),
    )
    conn.commit()
    return cur.lastrowid


def get_opportunity(conn: sqlite3.Connection, opp_id: int) -> Opportunity | None:
    row = conn.execute("SELECT * FROM opportunity WHERE id = ?", (opp_id,)).fetchone()
    if not row:
        return None
    deadline = datetime.fromisoformat(row["deadline"]) if row["deadline"] else None
    return Opportunity(
        id=row["id"],
        item_id=row["item_id"],
        name=row["name"],
        organiser=row["organiser"],
        official_url=row["official_url"],
        deadline=deadline,
        deadline_time_known=bool(row["deadline_time_known"]),
        eligibility=json.loads(row["eligibility_json"]),
        deliverables=json.loads(row["deliverables_json"]),
        prizes=json.loads(row["prizes_json"]),
        conflicts=json.loads(row["conflicts_json"]),
        missing_items=json.loads(row["missing_json"]),
        fit_score=row["fit_score"],
        fit_reason=row["fit_reason"],
        status=row["status"],
    )


def list_opportunities(conn: sqlite3.Connection, status: str | None = None) -> list[Opportunity]:
    sql = "SELECT * FROM opportunity"
    params = ()
    if status:
        sql += " WHERE status = ?"
        params = (status,)
    sql += " ORDER BY id DESC"
    rows = conn.execute(sql, params).fetchall()
    res = []
    for row in rows:
        deadline = datetime.fromisoformat(row["deadline"]) if row["deadline"] else None
        res.append(Opportunity(
            id=row["id"],
            item_id=row["item_id"],
            name=row["name"],
            organiser=row["organiser"],
            official_url=row["official_url"],
            deadline=deadline,
            deadline_time_known=bool(row["deadline_time_known"]),
            eligibility=json.loads(row["eligibility_json"]),
            deliverables=json.loads(row["deliverables_json"]),
            prizes=json.loads(row["prizes_json"]),
            conflicts=json.loads(row["conflicts_json"]),
            missing_items=json.loads(row["missing_json"]),
            fit_score=row["fit_score"],
            fit_reason=row["fit_reason"],
            status=row["status"],
        ))
    return res


def update_opportunity_status(conn: sqlite3.Connection, opp_id: int, status: str) -> None:
    conn.execute("UPDATE opportunity SET status = ? WHERE id = ?", (status, opp_id))
    conn.commit()


def update_opportunity_scout(
    conn: sqlite3.Connection,
    opp_id: int,
    *,
    organiser: str | None,
    deadline: datetime | None,
    deadline_time_known: bool,
    eligibility: list[str],
    deliverables: list[str],
    prizes: list[str],
    conflicts: list[str],
    missing_items: list[str],
    fit_score: float | None = None,
    fit_reason: str | None = None,
) -> bool:
    """Save scouted details onto an existing opportunity card."""
    deadline_str = utc_iso(deadline) if deadline else None
    cur = conn.execute(
        """UPDATE opportunity
           SET organiser = COALESCE(?, organiser),
               deadline = ?,
               deadline_time_known = ?,
               eligibility_json = ?,
               deliverables_json = ?,
               prizes_json = ?,
               conflicts_json = ?,
               missing_json = ?,
               fit_score = COALESCE(?, fit_score),
               fit_reason = COALESCE(?, fit_reason)
           WHERE id = ?""",
        (
            organiser,
            deadline_str,
            int(deadline_time_known),
            json.dumps(eligibility, ensure_ascii=False),
            json.dumps(deliverables, ensure_ascii=False),
            json.dumps(prizes, ensure_ascii=False),
            json.dumps(conflicts, ensure_ascii=False),
            json.dumps(missing_items, ensure_ascii=False),
            fit_score,
            fit_reason,
            opp_id,
        ),
    )
    conn.commit()
    return cur.rowcount == 1


def opportunity_items_without_card(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Active, non-suspicious opportunity items with no opportunity row, plus their raw mail."""
    return conn.execute(
        """SELECT i.*, r.title AS raw_title, vault_body(r.id, r.body_text) AS raw_body, r.url AS raw_url,
                  s.name AS source_name, s.kind AS kind
           FROM item i JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id
           LEFT JOIN opportunity o ON o.item_id = i.id
           WHERE i.type = 'opportunity' AND i.status = 'active' AND i.suspicious = 0 AND o.id IS NULL
           ORDER BY i.id""",
    ).fetchall()


def open_opportunities_with_text(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT o.id, o.name, i.evidence_quote, r.title AS raw_title, vault_body(r.id, r.body_text) AS raw_body
           FROM opportunity o LEFT JOIN item i ON i.id = o.item_id
           LEFT JOIN raw_item r ON r.id = i.raw_item_id
           WHERE o.status NOT IN ('dropped', 'result')""",
    ).fetchall()


def set_opportunity_fit(conn: sqlite3.Connection, opp_id: int, score: float, reason: str) -> None:
    conn.execute("UPDATE opportunity SET fit_score = ?, fit_reason = ? WHERE id = ?", (score, reason, opp_id))
    conn.commit()


def portfolio_entry_for(conn: sqlite3.Connection, opp_id: int) -> int | None:
    row = conn.execute("SELECT id FROM portfolio_entry WHERE opportunity_id = ? ORDER BY id LIMIT 1",
                       (opp_id,)).fetchone()
    return row["id"] if row else None


# ---------- actions ----------

def create_action(
    conn: sqlite3.Connection, *, kind: str, payload: dict, proposed_at: datetime
) -> int:
    cur = conn.execute(
        """
        INSERT INTO action(kind, payload_json, proposed_at, decision)
        VALUES (?, ?, ?, 'pending')
        """,
        (kind, json.dumps(payload, ensure_ascii=False), utc_iso(proposed_at)),
    )
    conn.commit()
    return cur.lastrowid


def decide_action(
    conn: sqlite3.Connection,
    action_id: int,
    decision: str,
    *,
    decided_at: datetime,
    result: str | None = None,
) -> bool:
    cur = conn.execute(
        """
        UPDATE action
        SET decision = ?, decided_at = ?, executed_at = ?, result = ?
        WHERE id = ? AND decision = 'pending'   -- decided once: a second or racing tap changes nothing
        """,
        (decision, utc_iso(decided_at), utc_iso(decided_at) if decision == "approved" else None, result, action_id),
    )
    updated = cur.rowcount > 0
    if updated:
        audit(
            conn,
            "owner",
            "action_decision",
            {"action_id": action_id, "decision": decision, "result": result},
            now=decided_at,
        )
    conn.commit()
    return updated


def get_action(conn: sqlite3.Connection, action_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM action WHERE id = ?", (action_id,)).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "kind": row["kind"],
        "payload": json.loads(row["payload_json"]),
        "proposed_at": row["proposed_at"],
        "decision": row["decision"],
        "decided_at": row["decided_at"],
        "executed_at": row["executed_at"],
        "result": row["result"],
    }


def count_sends_since(conn: sqlite3.Connection, since: datetime) -> int:
    """Approved send_email actions (sent or saved to Drafts) executed at or after `since`."""
    return int(conn.execute(
        "SELECT COUNT(*) FROM action WHERE kind = 'send_email' AND decision = 'approved' AND executed_at >= ?",
        (utc_iso(since),)).fetchone()[0])


# ---------- contacts (owner-saved email recipients) ----------

def save_contact(conn: sqlite3.Connection, address: str, name: str, *, now: datetime) -> None:
    conn.execute(
        """INSERT INTO contact(address, name, added_at, source) VALUES (?, ?, ?, 'owner_typed')
           ON CONFLICT(address) DO UPDATE SET name = excluded.name""",
        (address.strip().lower(), name.strip(), utc_iso(now)),
    )
    audit(conn, "owner", "contact_saved", {"address": address.strip().lower(), "name": name.strip()}, now=now)


def list_contacts(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT address, name, added_at FROM contact ORDER BY name").fetchall()


def delete_contact(conn: sqlite3.Connection, address: str) -> bool:
    """Remove one saved contact (the owner's own list). Returns False if there was none. No audit here:
    the caller (`mydata`) records the delete with ids and counts only, never the address."""
    cur = conn.execute("DELETE FROM contact WHERE address = ?", (address.strip().lower(),))
    conn.commit()
    return cur.rowcount > 0


def get_contact(conn: sqlite3.Connection, address: str) -> sqlite3.Row | None:
    return conn.execute("SELECT address, name, added_at FROM contact WHERE address = ?",
                        (address.strip().lower(),)).fetchone()


def list_actions(conn: sqlite3.Connection, decision: str | None = None) -> list[dict]:
    sql = "SELECT * FROM action"
    params = ()
    if decision:
        sql += " WHERE decision = ?"
        params = (decision,)
    sql += " ORDER BY id DESC"
    rows = conn.execute(sql, params).fetchall()
    return [
        {
            "id": r["id"],
            "kind": r["kind"],
            "payload": json.loads(r["payload_json"]),
            "proposed_at": r["proposed_at"],
            "decision": r["decision"],
            "decided_at": r["decided_at"],
            "executed_at": r["executed_at"],
            "result": r["result"],
        }
        for r in rows
    ]


# ---------- portfolio ----------

def add_portfolio_entry(
    conn: sqlite3.Connection,
    *,
    opportunity_id: int,
    role: str,
    outcome: str,
    evidence_url: str | None = None,
    notes: str | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO portfolio_entry(opportunity_id, role, outcome, evidence_url, notes)
        VALUES (?, ?, ?, ?, ?)
        """,
        (opportunity_id, role, outcome, evidence_url, notes),
    )
    conn.commit()
    return cur.lastrowid


def list_portfolio_entries(conn: sqlite3.Connection) -> list[dict]:
    sql = """
        SELECT pe.id, pe.opportunity_id, pe.role, pe.outcome, pe.evidence_url, pe.notes,
               o.name as opportunity_name, o.organiser, o.official_url, o.deadline
        FROM portfolio_entry pe
        JOIN opportunity o ON pe.opportunity_id = o.id
        ORDER BY pe.id DESC
    """
    rows = conn.execute(sql).fetchall()
    return [
        {
            "id": r["id"],
            "opportunity_id": r["opportunity_id"],
            "opportunity_name": r["opportunity_name"],
            "organiser": r["organiser"],
            "official_url": r["official_url"],
            "deadline": r["deadline"],
            "role": r["role"],
            "outcome": r["outcome"],
            "evidence_url": r["evidence_url"],
            "notes": r["notes"],
        }
        for r in rows
    ]


# ---------- study plan (docs/STUDY_PLAN_SPEC.md) ----------

TIMETABLE_MAX_BYTES = 512 * 1024


def save_timetable(conn: sqlite3.Connection, ics: bytes, *, event_count: int, now: datetime) -> None:
    conn.execute(
        """INSERT INTO timetable(id, ics, sha256, event_count, uploaded_at) VALUES (1, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET ics = excluded.ics, sha256 = excluded.sha256,
             event_count = excluded.event_count, uploaded_at = excluded.uploaded_at""",
        (ics, hashlib.sha256(ics).hexdigest(), event_count, utc_iso(now)),
    )
    conn.commit()


def get_timetable(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM timetable WHERE id = 1").fetchone()


# ---------- uploaded PDF forms (docs/FORM_FILL_SPEC.md) ----------

FORM_UPLOAD_KEEP_DAYS = 7


def insert_form_upload(conn: sqlite3.Connection, *, sha256: str, filename: str, pdf: bytes, now: datetime) -> int:
    cur = conn.execute(
        "INSERT INTO form_upload(sha256, filename, size, pdf, uploaded_at, status) VALUES (?,?,?,?,?, 'analysed')",
        (sha256, filename, len(pdf), pdf, utc_iso(now)))
    conn.commit()
    return int(cur.lastrowid)


def get_form_upload(conn: sqlite3.Connection, form_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM form_upload WHERE id = ?", (form_id,)).fetchone()


def claim_form_upload(conn: sqlite3.Connection, form_id: int, *, from_status: str, to_status: str) -> bool:
    """analysed -> filled exactly once: a second approval of the same upload changes nothing."""
    cur = conn.execute("UPDATE form_upload SET status = ? WHERE id = ? AND status = ?",
                       (to_status, form_id, from_status))
    conn.commit()
    return cur.rowcount == 1


def purge_form_uploads(conn: sqlite3.Connection, *, now: datetime, keep_days: int = FORM_UPLOAD_KEEP_DAYS) -> int:
    cutoff = utc_iso(now - timedelta(days=keep_days))
    cur = conn.execute("DELETE FROM form_upload WHERE uploaded_at < ?", (cutoff,))
    conn.commit()
    return int(cur.rowcount)


def set_item_effort(conn: sqlite3.Connection, item_id: int, hours: float | None) -> bool:
    cur = conn.execute("UPDATE item SET effort_hours = ? WHERE id = ? AND status = 'active'", (hours, item_id))
    conn.commit()
    return cur.rowcount == 1


def item_done_study_hours(conn: sqlite3.Connection) -> dict[int, float]:
    """item_id -> hours of study blocks marked done (a uid copied into several plans counts once)."""
    rows = conn.execute(
        """SELECT item_id, SUM(h) AS hours FROM (
             SELECT item_id, uid, MAX((julianday(end_at) - julianday(start_at)) * 24.0) AS h
             FROM study_block WHERE status = 'done' GROUP BY item_id, uid)
           GROUP BY item_id"""
    ).fetchall()
    return {int(r["item_id"]): round(float(r["hours"]), 2) for r in rows}


def approved_study_plan(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM study_plan WHERE status = 'approved' ORDER BY id DESC LIMIT 1").fetchone()


def get_study_plan(conn: sqlite3.Connection, plan_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM study_plan WHERE id = ?", (plan_id,)).fetchone()


def study_blocks(conn: sqlite3.Connection, plan_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT b.*, i.title, i.course, i.due_at, i.time_known FROM study_block b
           JOIN item i ON i.id = b.item_id WHERE b.plan_id = ? ORDER BY b.start_at, b.item_id, b.seq""",
        (plan_id,),
    ).fetchall()


def max_study_seq(conn: sqlite3.Connection, item_id: int) -> int:
    row = conn.execute("SELECT MAX(seq) AS m FROM study_block WHERE item_id = ?", (item_id,)).fetchone()
    return int(row["m"] or 0)


def insert_study_plan(conn: sqlite3.Connection, *, horizon_start: datetime, horizon_end: datetime,
                      inputs_hash: str, blocks: list[dict], now: datetime) -> int:
    """A proposed plan and its blocks. `blocks`: item_id, seq, uid, ics_sequence, start, end, status."""
    cur = conn.execute(
        """INSERT INTO study_plan(horizon_start, horizon_end, inputs_hash, status, created_at)
           VALUES (?, ?, ?, 'proposed', ?)""",
        (horizon_start.isoformat(), horizon_end.isoformat(), inputs_hash, utc_iso(now)),
    )
    plan_id = int(cur.lastrowid)
    conn.executemany(
        """INSERT INTO study_block(plan_id, item_id, seq, uid, ics_sequence, start_at, end_at, status, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [(plan_id, b["item_id"], b["seq"], b["uid"], b["ics_sequence"], b["start"].isoformat(),
          b["end"].isoformat(), b.get("status", "planned"), utc_iso(now)) for b in blocks],
    )
    conn.commit()
    return plan_id


def approve_study_plan(conn: sqlite3.Connection, plan_id: int, *, action_id: int | None,
                       now: datetime) -> bool:
    """Proposed -> approved; the previous approved plan is superseded; stale flags are cleared."""
    cur = conn.execute(
        "UPDATE study_plan SET status = 'approved', approved_at = ?, action_id = ? "
        "WHERE id = ? AND status = 'proposed'",
        (utc_iso(now), action_id, plan_id),
    )
    if cur.rowcount != 1:
        conn.rollback()
        return False
    conn.execute("UPDATE study_plan SET status = 'superseded' WHERE status = 'approved' AND id != ?", (plan_id,))
    conn.execute("UPDATE item SET plan_stale_at = NULL WHERE plan_stale_at IS NOT NULL")
    conn.commit()
    return True


def mark_study_plan_stale(conn: sqlite3.Connection, *, now: datetime, item_id: int | None = None,
                          commit: bool = True) -> int:
    """Future planned blocks of the approved plan (for one item, or all) become 'stale' and their
    items get plan_stale_at, so the owner is offered a re-plan. Returns the number of blocks."""
    plan = approved_study_plan(conn)
    if plan is None:
        return 0
    query = "SELECT id, item_id, end_at FROM study_block WHERE plan_id = ? AND status = 'planned'"
    args: list = [plan["id"]]
    if item_id is not None:
        query += " AND item_id = ?"
        args.append(item_id)
    # Stored times are local ISO strings with an offset: compare as datetimes, not as text.
    future_ids = [(int(r["id"]), int(r["item_id"])) for r in conn.execute(query, args).fetchall()
                  if datetime.fromisoformat(r["end_at"]) > now]
    for bid, _ in future_ids:
        conn.execute("UPDATE study_block SET status = 'stale', updated_at = ? WHERE id = ?", (utc_iso(now), bid))
    for iid in sorted({i for _, i in future_ids}):
        conn.execute("UPDATE item SET plan_stale_at = COALESCE(plan_stale_at, ?) WHERE id = ?", (utc_iso(now), iid))
    if commit:
        conn.commit()
    return len(future_ids)


def stale_study_items(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, title, course, due_at, plan_stale_at FROM item WHERE plan_stale_at IS NOT NULL "
        "ORDER BY plan_stale_at, id").fetchall()


def get_study_block(conn: sqlite3.Connection, block_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT b.*, i.title, i.course FROM study_block b JOIN item i ON i.id = b.item_id
           WHERE b.id = ?""", (block_id,)).fetchone()


def set_study_block_status(conn: sqlite3.Connection, block_id: int, status: str, *, now: datetime) -> bool:
    """Owner check-off: planned/stale -> done or skipped. A skip makes the item's plan stale."""
    if status not in ("done", "skipped"):
        raise ValueError("status must be done or skipped")
    row = get_study_block(conn, block_id)
    if row is None or row["status"] not in ("planned", "stale"):
        return False
    conn.execute("UPDATE study_block SET status = ?, updated_at = ? WHERE uid = ? AND status IN ('planned','stale')",
                 (status, utc_iso(now), row["uid"]))
    if status == "skipped":
        mark_study_plan_stale(conn, now=now, item_id=int(row["item_id"]), commit=False)
        # Even when it was the item's last planned block, the skipped hours are unplaced again: offer a re-plan.
        conn.execute("UPDATE item SET plan_stale_at = COALESCE(plan_stale_at, ?) WHERE id = ?",
                     (utc_iso(now), int(row["item_id"])))
    audit(conn, "owner", f"study_block_{status}", {"block_id": block_id, "item_id": int(row["item_id"])},
          now=now, commit=False)
    conn.commit()
    return True


# ---------- site profiles and grades (docs/PORTAL_READER_SPEC.md sections 3 and 4.1) ----------

def _site_cls():
    from secretary.collectors import sites  # here: collectors import this module's callers, not the reverse
    return sites


def add_site(conn: sqlite3.Connection, site, *, now: datetime) -> int:
    """Store a validated site (collectors/sites.new_site). Raises sites.SiteError when the name is taken."""
    sites = _site_cls()
    if conn.execute("SELECT 1 FROM site WHERE name = ?", (site.name,)).fetchone() is not None:
        raise sites.SiteError("A site with that name already exists.")
    cur = conn.execute(
        """INSERT INTO site(name, start_url, kind, allowed_hosts, signin_hosts, page_budget, time_limit_s,
                            enabled, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (site.name, site.start_url, site.kind, json.dumps(list(site.allowed_hosts)),
         json.dumps(list(site.signin_hosts)), site.page_budget, site.time_limit_s, int(site.enabled),
         utc_iso(now)),
    )
    conn.commit()
    return int(cur.lastrowid)


def list_sites(conn: sqlite3.Connection, *, enabled_only: bool = False) -> list:
    sites = _site_cls()
    sql = "SELECT * FROM site" + (" WHERE enabled = 1" if enabled_only else "") + " ORDER BY id"
    return [sites.site_from_row(r) for r in conn.execute(sql)]


def get_site(conn: sqlite3.Connection, site_id: int):
    row = conn.execute("SELECT * FROM site WHERE id = ?", (site_id,)).fetchone()
    return _site_cls().site_from_row(row) if row else None


def get_site_by_name(conn: sqlite3.Connection, name: str):
    row = conn.execute("SELECT * FROM site WHERE name = ?", ((name or "").strip(),)).fetchone()
    return _site_cls().site_from_row(row) if row else None


_SITE_UPDATABLE = {"name", "start_url", "kind", "allowed_hosts", "signin_hosts", "page_budget", "time_limit_s",
                   "enabled", "recipe"}


def update_site(conn: sqlite3.Connection, site_id: int, **fields) -> bool:
    """Change stored fields of one site. Lists are stored as JSON; the caller validates values."""
    bad = set(fields) - _SITE_UPDATABLE
    if bad:
        raise ValueError(f"not updatable: {sorted(bad)}")
    if not fields:
        return False
    cols, vals = [], []
    for k, v in fields.items():
        if k in ("allowed_hosts", "signin_hosts"):
            v = json.dumps(list(v))
        elif k == "recipe":
            v = None if v is None else json.dumps(v, ensure_ascii=False)
        elif k == "enabled":
            v = int(bool(v))
        cols.append(f"{k} = ?")
        vals.append(v)
    cur = conn.execute(f"UPDATE site SET {', '.join(cols)} WHERE id = ?", (*vals, site_id))
    conn.commit()
    return cur.rowcount == 1


def set_site_enabled(conn: sqlite3.Connection, site_id: int, enabled: bool) -> bool:
    """True when the stored value changed."""
    cur = conn.execute("UPDATE site SET enabled = ? WHERE id = ? AND enabled != ?",
                       (int(bool(enabled)), site_id, int(bool(enabled))))
    conn.commit()
    return cur.rowcount == 1


def mark_site_run(conn: sqlite3.Connection, site_id: int, *, status: str, stats: dict | None,
                  when: datetime) -> None:
    conn.execute("UPDATE site SET last_run = ?, last_status = ?, last_stats = ? WHERE id = ?",
                 (utc_iso(when), status, json.dumps(stats or {}, sort_keys=True), site_id))
    conn.commit()


def ensure_default_sites(conn: sqlite3.Connection, *, now: datetime) -> int:
    """Seed the PolyU Canvas and Blackboard sites when no site exists yet (what the reader did before
    site profiles). Returns how many rows were added (0 when any site exists)."""
    if conn.execute("SELECT 1 FROM site LIMIT 1").fetchone() is not None:
        return 0
    n = 0
    for site in _site_cls().DEFAULT_SITES:
        add_site(conn, site, now=now)
        n += 1
    return n


def upsert_grade(conn: sqlite3.Connection, site_id: int, g, *, now: datetime, commit: bool = True) -> None:
    """One grade (collectors/sites.GradeRecord); the newest read wins, but first_seen_at stays fixed."""
    ts = utc_iso(now)
    conn.execute(
        """INSERT INTO grade(site_id, course_id, course_name, assignment_id, title, score, points_possible, grade,
                             graded_at, url, fetched_at, first_seen_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(site_id, course_id, assignment_id) DO UPDATE SET
             course_name = excluded.course_name, title = excluded.title, score = excluded.score,
             points_possible = excluded.points_possible, grade = excluded.grade, graded_at = excluded.graded_at,
             url = excluded.url, fetched_at = excluded.fetched_at""",
        (site_id, str(g.course_id), g.course_name[:200], str(g.assignment_id or ""), g.title[:300], g.score,
         g.points_possible, (g.grade or None) and str(g.grade)[:40], g.graded_at, g.url, ts, ts),
    )
    if commit:
        conn.commit()


def new_grades_between(conn: sqlite3.Connection, since: datetime, until: datetime) -> list[sqlite3.Row]:
    """Item grades (not course totals) that first appeared within [since, until], newest first."""
    return conn.execute(
        """SELECT * FROM grade
           WHERE first_seen_at IS NOT NULL AND first_seen_at != ''
             AND first_seen_at >= ? AND first_seen_at <= ?
             AND assignment_id != ''
           ORDER BY first_seen_at DESC, id DESC""",
        (utc_iso(since), utc_iso(until)),
    ).fetchall()


def list_grades(conn: sqlite3.Connection, *, site_id: int | None = None) -> list[sqlite3.Row]:
    if site_id is None:
        return conn.execute("SELECT * FROM grade ORDER BY course_name, assignment_id").fetchall()
    return conn.execute("SELECT * FROM grade WHERE site_id = ? ORDER BY course_name, assignment_id",
                        (site_id,)).fetchall()


def close_submitted_items(conn: sqlite3.Connection, *, kind: str, external_ids, now: datetime,
                          source_prefix: str | None = None) -> list[int]:
    """A submitted (or graded / excused) assignment closes the deadlines and events made from its own
    pages, so the bot stops reminding. Matches items whose raw item has this source kind and external id
    (and, with source_prefix, only sources of that one site: two Canvas sites can reuse ids).
    Returns the item ids marked done."""
    ids = sorted({str(x) for x in external_ids or ()})
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    scope, extra = "", ()
    if source_prefix:
        scope, extra = " AND substr(s.name, 1, ?) = ?", (len(source_prefix), source_prefix)
    rows = conn.execute(
        f"""SELECT i.id FROM item i JOIN raw_item r ON r.id = i.raw_item_id JOIN source s ON s.id = r.source_id
            WHERE s.kind = ? AND r.external_id IN ({marks}){scope}
              AND i.status = 'active' AND i.type IN ('deadline', 'event')
            ORDER BY i.id""",
        (kind, *ids, *extra),
    ).fetchall()
    closed = [int(r["id"]) for r in rows if mark_done(conn, int(r["id"]), now=now)]
    return closed


# ---------------------------------------------------------------- skills

def list_skills(conn: sqlite3.Connection, *, enabled_only: bool = False) -> list[sqlite3.Row]:
    sql = ("SELECT id, name, description, body, origin, source_url, sha256, enabled, created_at, removed_at "
           "FROM skill WHERE removed_at IS NULL")
    if enabled_only:
        sql += " AND enabled = 1"
    sql += " ORDER BY name COLLATE NOCASE ASC"
    return list(conn.execute(sql).fetchall())


def get_skill(conn: sqlite3.Connection, skill_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, name, description, body, origin, source_url, sha256, enabled, created_at, removed_at "
        "FROM skill WHERE id = ?",
        (int(skill_id),),
    ).fetchone()


def get_active_skill_by_name(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, name, description, body, origin, source_url, sha256, enabled, created_at, removed_at "
        "FROM skill WHERE name = ? AND removed_at IS NULL",
        (name,),
    ).fetchone()


def count_active_skills(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM skill WHERE removed_at IS NULL").fetchone()
    return int(row[0]) if row else 0


def insert_skill(conn: sqlite3.Connection, *, name: str, description: str, body: str, sha256: str,
                 now: datetime, origin: str = "own", source_url: str = "") -> int:
    cur = conn.execute(
        "INSERT INTO skill(name, description, body, origin, source_url, sha256, enabled, created_at, removed_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 1, ?, NULL)",
        (name, description, body, origin, source_url, sha256, utc_iso(now)),
    )
    return int(cur.lastrowid)


def update_skill(conn: sqlite3.Connection, skill_id: int, *, name: str, description: str, body: str,
                 sha256: str) -> None:
    conn.execute(
        "UPDATE skill SET name = ?, description = ?, body = ?, sha256 = ? WHERE id = ? AND removed_at IS NULL",
        (name, description, body, sha256, int(skill_id)),
    )


def set_skill_enabled(conn: sqlite3.Connection, skill_id: int, enabled: bool) -> None:
    conn.execute(
        "UPDATE skill SET enabled = ? WHERE id = ? AND removed_at IS NULL",
        (1 if enabled else 0, int(skill_id)),
    )


def remove_skill(conn: sqlite3.Connection, skill_id: int, *, now: datetime) -> None:
    conn.execute(
        "UPDATE skill SET removed_at = ?, enabled = 0 WHERE id = ? AND removed_at IS NULL",
        (utc_iso(now), int(skill_id)),
    )


# ---------- proactive messages (pipeline/proactive.py) ----------

def proactive_sent_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT key, kind, sent_at FROM proactive_sent ORDER BY sent_at").fetchall()


def proactive_sent_keys(conn: sqlite3.Connection) -> set[str]:
    return {str(r["key"]) for r in conn.execute("SELECT key FROM proactive_sent").fetchall()}


def record_proactive_sent(conn: sqlite3.Connection, *, key: str, kind: str, now: datetime,
                          commit: bool = True) -> bool:
    cur = conn.execute(
        "INSERT OR IGNORE INTO proactive_sent(key, kind, sent_at) VALUES (?, ?, ?)",
        (key, kind, utc_iso(now)),
    )
    if commit:
        conn.commit()
    return cur.rowcount == 1


def purge_proactive_sent(conn: sqlite3.Connection, *, now: datetime, keep_days: int = 90,
                         commit: bool = True) -> int:
    cutoff = utc_iso(now - timedelta(days=keep_days))
    cur = conn.execute("DELETE FROM proactive_sent WHERE sent_at < ?", (cutoff,))
    if commit:
        conn.commit()
    return int(cur.rowcount or 0)


def item_ids_with_study_block(conn: sqlite3.Connection) -> set[int]:
    plan = approved_study_plan(conn)
    if plan is None:
        return set()
    rows = conn.execute(
        "SELECT DISTINCT item_id FROM study_block WHERE plan_id = ? AND status IN ('planned', 'done', 'stale')",
        (int(plan["id"]),),
    ).fetchall()
    return {int(r["item_id"]) for r in rows}


def recent_mark_items(conn: sqlite3.Connection, *, since: datetime) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM item
           WHERE status = 'active' AND suspicious = 0 AND type = 'mark' AND created_at >= ?
           ORDER BY created_at DESC, id DESC""",
        (utc_iso(since),),
    ).fetchall()


def recent_grades(conn: sqlite3.Connection, *, since: datetime) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM grade
           WHERE assignment_id != '' AND (score IS NOT NULL OR (grade IS NOT NULL AND grade != ''))
             AND fetched_at >= ?
           ORDER BY fetched_at DESC, id DESC""",
        (utc_iso(since),),
    ).fetchall()
