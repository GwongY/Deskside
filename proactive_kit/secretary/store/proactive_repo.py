"""SQLite repository helpers for Phases 1-4 (migrations, run_log, sender memory, triage examples,
moved deadlines, opportunity sync, and T2 action approvals).

Kept in its own module so it drops cleanly alongside existing `secretary/store/repo.py`
without merge conflicts.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from secretary.pipeline.triage import should_auto_mute_sender
from secretary.store.schema import MIGRATIONS, SCHEMA


def apply_migrations(conn: sqlite3.Connection) -> None:
    """Apply full schema and idempotent column migrations for existing databases."""
    conn.executescript(SCHEMA)
    for table, col, alter_sql in MIGRATIONS:
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(alter_sql)
    conn.commit()


# ---------- LLM run telemetry ----------

def log_llm_run(
    conn: sqlite3.Connection,
    *,
    started: datetime,
    finished: datetime,
    step: str,
    tokens_in: int | None,
    tokens_out: int | None,
    model: str | None,
    ms: int,
    error: str | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO run_log (started, finished, step, tokens_in, tokens_out, model, ms, error)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (started.isoformat(), finished.isoformat(), step, tokens_in, tokens_out, model, int(ms), error),
    )
    conn.commit()
    return int(cur.lastrowid)


# ---------- Stage-0/1 sender memory & triage examples ----------

def get_sender_feedback(conn: sqlite3.Connection, sender: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT sender, dismissed_count, kept_count, auto_muted, updated_at FROM sender_feedback WHERE sender = ?",
        (sender.strip().casefold(),),
    ).fetchone()


def record_sender_feedback(
    conn: sqlite3.Connection,
    sender: str,
    *,
    kept: bool,
    now: datetime,
    threshold: int = 3,
) -> tuple[int, int, bool]:
    """Increment kept or dismissed count for a sender and recompute auto_muted."""
    key = sender.strip().casefold()
    row = get_sender_feedback(conn, key)
    dismissed = int(row["dismissed_count"]) if row else 0
    kept_cnt = int(row["kept_count"]) if row else 0
    if kept:
        kept_cnt += 1
    else:
        dismissed += 1
    muted = should_auto_mute_sender(dismissed, kept_cnt, threshold=threshold)
    conn.execute(
        """
        INSERT INTO sender_feedback (sender, dismissed_count, kept_count, auto_muted, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(sender) DO UPDATE SET
          dismissed_count = excluded.dismissed_count,
          kept_count      = excluded.kept_count,
          auto_muted      = excluded.auto_muted,
          updated_at      = excluded.updated_at
        """,
        (key, dismissed, kept_cnt, int(muted), now.isoformat()),
    )
    conn.commit()
    return dismissed, kept_cnt, muted


def add_triage_example(
    conn: sqlite3.Connection,
    *,
    sender: str,
    title: str,
    snippet: str,
    label: str,
    reason: str,
    now: datetime,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO triage_example (sender, title, snippet, label, reason, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (sender.strip().casefold(), title[:160], snippet[:240], label, reason[:120], now.isoformat()),
    )
    conn.commit()
    return int(cur.lastrowid)


def list_recent_triage_examples(conn: sqlite3.Connection, *, limit: int = 5) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, sender, title, snippet, label, reason, created_at
        FROM triage_example
        ORDER BY created_at DESC, id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


def set_raw_triage(
    conn: sqlite3.Connection,
    raw_id: int,
    *,
    bucket: str,
    reason: str,
    commit: bool = True,
) -> None:
    conn.execute(
        "UPDATE raw_item SET triage_bucket = ?, triage_reason = ? WHERE id = ?",
        (bucket, reason[:160], raw_id),
    )
    if commit:
        conn.commit()


# ---------- Deadline-change tracking ----------

def active_deadlines(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, raw_item_id, type, title, course, due_at, time_known, status
        FROM item
        WHERE status = 'active' AND type = 'deadline' AND due_at IS NOT NULL
        """
    ).fetchall()


def apply_deadline_move(
    conn: sqlite3.Connection,
    *,
    old_item_id: int,
    new_item_id: int,
    old_due_at: datetime,
    now: datetime,
    commit: bool = False,
) -> None:
    """Supersede the old deadline and stamp previous_due_at / due_changed_at on the new row."""
    conn.execute("UPDATE item SET status = 'superseded' WHERE id = ?", (old_item_id,))
    conn.execute(
        "UPDATE item SET previous_due_at = ?, due_changed_at = ?, alerted_at = NULL WHERE id = ?",
        (old_due_at.isoformat(), now.isoformat(), new_item_id),
    )
    if commit:
        conn.commit()


def unalerted_moved_deadlines(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, title, course, due_at, previous_due_at, time_known, evidence_quote
        FROM item
        WHERE status = 'active' AND due_changed_at IS NOT NULL AND alerted_at IS NULL
        ORDER BY due_at ASC
        """
    ).fetchall()


def mark_items_alerted(conn: sqlite3.Connection, item_ids: list[int], *, now: datetime) -> None:
    if not item_ids:
        return
    placeholders = ",".join("?" for _ in item_ids)
    conn.execute(
        f"UPDATE item SET alerted_at = ? WHERE id IN ({placeholders})",
        [now.isoformat(), *item_ids],
    )
    conn.commit()


# ---------- Digest & feedback lookups ----------

def active_items_for_digest(conn: sqlite3.Connection, *, now: datetime, window_days: int = 14) -> list[sqlite3.Row]:
    horizon = (now + timedelta(days=window_days)).isoformat()
    return conn.execute(
        """
        SELECT id, raw_item_id, type, title, course, due_at, time_known,
               previous_due_at, due_changed_at, weight, evidence_quote,
               suspicious, status, created_at
        FROM item
        WHERE status = 'active' AND type != 'noise'
          AND (due_at IS NULL OR due_at <= ?)
        ORDER BY COALESCE(due_at, '9999-12-31') ASC, id DESC
        """,
        (horizon,),
    ).fetchall()


def count_filtered_since(conn: sqlite3.Connection, *, since: datetime | None) -> int:
    if since is None:
        row = conn.execute("SELECT COUNT(*) FROM raw_item WHERE filtered_reason IS NOT NULL").fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) FROM raw_item WHERE filtered_reason IS NOT NULL AND fetched_at >= ?",
            (since.isoformat(),),
        ).fetchone()
    return int(row[0]) if row else 0


def get_item_with_raw(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT i.id, i.type, i.title, i.course, i.due_at, i.time_known, i.evidence_quote, i.status,
               r.title AS raw_title, r.body_text AS raw_body, r.url AS raw_url,
               s.kind AS source_kind, s.name AS source_name
        FROM item i
        JOIN raw_item r ON r.id = i.raw_item_id
        JOIN source s ON s.id = r.source_id
        WHERE i.id = ?
        """,
        (item_id,),
    ).fetchone()


# ---------- Opportunities & portfolio ----------

def upsert_opportunity_from_item(
    conn: sqlite3.Connection,
    *,
    item_id: int,
    name: str,
    organiser: str | None,
    official_url: str | None,
    deadline: datetime | None,
    deadline_time_known: bool,
    fit_score: float,
    fit_reason: str,
    commit: bool = False,
) -> int:
    existing = conn.execute("SELECT id FROM opportunity WHERE item_id = ?", (item_id,)).fetchone()
    dl_iso = deadline.isoformat() if deadline else None
    if existing:
        conn.execute(
            """
            UPDATE opportunity
            SET name = ?, organiser = ?, official_url = ?, deadline = ?,
                deadline_time_known = ?, fit_score = ?, fit_reason = ?
            WHERE id = ?
            """,
            (name, organiser, official_url, dl_iso, int(deadline_time_known), fit_score, fit_reason, existing["id"]),
        )
        opp_id = int(existing["id"])
    else:
        cur = conn.execute(
            """
            INSERT INTO opportunity (
              item_id, name, organiser, official_url, deadline,
              deadline_time_known, fit_score, fit_reason, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'new')
            """,
            (item_id, name, organiser, official_url, dl_iso, int(deadline_time_known), fit_score, fit_reason),
        )
        opp_id = int(cur.lastrowid)
    if commit:
        conn.commit()
    return opp_id


def mark_opportunity_interested(
    conn: sqlite3.Connection,
    opp_id: int,
    *,
    role: str = "Applicant",
    notes: str = "",
) -> int | None:
    opp = conn.execute("SELECT id, official_url FROM opportunity WHERE id = ?", (opp_id,)).fetchone()
    if not opp:
        return None
    conn.execute("UPDATE opportunity SET status = 'interested' WHERE id = ?", (opp_id,))
    existing = conn.execute(
        "SELECT id FROM portfolio_entry WHERE opportunity_id = ?", (opp_id,)
    ).fetchone()
    if existing:
        entry_id = int(existing["id"])
    else:
        cur = conn.execute(
            """
            INSERT INTO portfolio_entry (opportunity_id, role, outcome, evidence_url, notes)
            VALUES (?, ?, 'in_progress', ?, ?)
            """,
            (opp_id, role, opp["official_url"], notes),
        )
        entry_id = int(cur.lastrowid)
    conn.commit()
    return entry_id


# ---------- T2 Action proposals & decisions ----------

def propose_action(
    conn: sqlite3.Connection,
    *,
    kind: str,
    payload: dict[str, Any],
    now: datetime,
    commit: bool = False,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO action (kind, payload_json, proposed_at, decision)
        VALUES (?, ?, ?, 'pending')
        """,
        (kind, json.dumps(payload, ensure_ascii=False), now.isoformat()),
    )
    if commit:
        conn.commit()
    return int(cur.lastrowid)


def get_action(conn: sqlite3.Connection, action_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT id, kind, payload_json, proposed_at, decision, decided_at, executed_at, result
        FROM action WHERE id = ?
        """,
        (action_id,),
    ).fetchone()


def list_pending_actions(conn: sqlite3.Connection, *, limit: int = 10) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, kind, payload_json, proposed_at, decision
        FROM action
        WHERE decision = 'pending'
        ORDER BY proposed_at DESC, id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


def decide_action(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    decision: str,
    now: datetime,
) -> bool:
    if decision not in ("approved", "rejected", "snoozed"):
        raise ValueError(f"Unsupported T2 decision: {decision}")
    cur = conn.execute(
        "UPDATE action SET decision = ?, decided_at = ? WHERE id = ? AND decision IN ('pending', 'snoozed')",
        (decision, now.isoformat(), action_id),
    )
    conn.commit()
    return cur.rowcount > 0


def mark_action_executed(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    result: str,
    now: datetime,
) -> None:
    conn.execute(
        "UPDATE action SET executed_at = ?, result = ? WHERE id = ?",
        (now.isoformat(), result[:500], action_id),
    )
    conn.commit()
