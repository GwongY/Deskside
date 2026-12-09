"""Isolated SQLite store for the read-only finance vault (data/finance.db).

Kept in its own file, never in secretary.db, so the campus database can be shared, exported or
backed up without ever carrying money data. Only masked accounts (****1234) are stored; the
domain models refuse full card/account numbers.

At-rest protection (honest summary):
- SQLCipher is NOT available in this environment and nothing may be installed, so the SQLite file
  itself is plaintext. TODO: swap `connect()` for a SQLCipher connection if sqlcipher3 is ever
  vendored; the schema and API stay the same.
- On Windows, the raw statement line (`evidence_quote`) is wrapped with DPAPI (CryptProtectData,
  bound to the current Windows user) before it is written, so a copied finance.db does not leak the
  original statement text. Merchants/amounts stay plaintext on purpose so SQL can aggregate them.
  Off Windows the value is stored as-is. Disable with FINANCE_DB_DPAPI=0.
- data/ is git-ignored; data/finance.db and data/vault_drop/ are also listed explicitly.
"""
from __future__ import annotations

import base64
import hashlib
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from secretary.domain import AnomalyFlag, BillDue, TransactionRecord

DEFAULT_FINANCE_DB = Path("data/finance.db")
_DPAPI_PREFIX = "dpapi1:"

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
  id             INTEGER PRIMARY KEY,
  source_sha     TEXT NOT NULL,
  line_no        INTEGER NOT NULL,
  tx_date        TEXT NOT NULL,
  merchant       TEXT NOT NULL,
  amount_hkd     REAL NOT NULL,
  currency       TEXT NOT NULL DEFAULT 'HKD',
  category       TEXT NOT NULL,
  account_masked TEXT NOT NULL,
  is_recurring   INTEGER NOT NULL DEFAULT 0,
  evidence_quote TEXT NOT NULL,
  UNIQUE(source_sha, line_no)
);
CREATE INDEX IF NOT EXISTS ix_tx_date ON transactions(tx_date);

CREATE TABLE IF NOT EXISTS bills (
  id             INTEGER PRIMARY KEY,
  source_sha     TEXT NOT NULL,
  line_no        INTEGER NOT NULL,
  biller         TEXT NOT NULL,
  amount_hkd     REAL,
  due_date       TEXT NOT NULL,
  account_masked TEXT NOT NULL,
  evidence_quote TEXT NOT NULL,
  UNIQUE(source_sha, line_no)
);
CREATE INDEX IF NOT EXISTS ix_bills_due ON bills(due_date);

CREATE TABLE IF NOT EXISTS anomalies (
  id             INTEGER PRIMARY KEY,
  flag_type      TEXT NOT NULL,
  severity       TEXT NOT NULL,
  summary        TEXT NOT NULL,
  evidence_quote TEXT NOT NULL,
  source_sha     TEXT NOT NULL DEFAULT '',
  created_at     TEXT NOT NULL,
  dedupe_key     TEXT NOT NULL UNIQUE   -- sha256 of the plain fields (the stored quote is sealed)
);

CREATE TABLE IF NOT EXISTS ingested_files (
  sha256      TEXT PRIMARY KEY,
  kind        TEXT NOT NULL,
  status      TEXT NOT NULL,      -- ingested | quarantined | empty
  n_tx        INTEGER NOT NULL DEFAULT 0,
  n_bills     INTEGER NOT NULL DEFAULT 0,
  ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS finance_audit (
  id    INTEGER PRIMARY KEY,
  ts    TEXT NOT NULL,
  event TEXT NOT NULL,
  count INTEGER NOT NULL DEFAULT 0   -- counts and event types only, never amounts or merchants
);
"""


def default_path() -> Path:
    return Path(os.environ.get("FINANCE_DB_PATH") or DEFAULT_FINANCE_DB)


# --- DPAPI (Windows only, stdlib ctypes) -------------------------------------------------------

def dpapi_available() -> bool:
    return sys.platform == "win32" and os.environ.get("FINANCE_DB_DPAPI", "1") != "0"


def _blob(data: bytes):
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf, DATA_BLOB


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    import ctypes
    blob_in, _keep, blob_t = _blob(data)
    blob_out = blob_t()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def seal(text: str) -> str:
    """Wrap sensitive text for storage (DPAPI on Windows, identity elsewhere)."""
    if not dpapi_available():
        return text
    try:
        return _DPAPI_PREFIX + base64.b64encode(_dpapi(text.encode("utf-8"), protect=True)).decode("ascii")
    except OSError:
        return text  # honest fallback: stored plain rather than failing the whole ingest


def unseal(stored: str) -> str:
    if not stored.startswith(_DPAPI_PREFIX):
        return stored
    return _dpapi(base64.b64decode(stored[len(_DPAPI_PREFIX):]), protect=False).decode("utf-8")


# --- connection ---------------------------------------------------------------------------------

def connect(path: Path | str | None = None) -> sqlite3.Connection:
    p = Path(path) if path is not None else default_path()
    in_memory = str(p) == ":memory:"
    if not in_memory:
        p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _now_iso(now: datetime | None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")


# --- writes -------------------------------------------------------------------------------------

def is_ingested(conn: sqlite3.Connection, sha256: str) -> bool:
    return conn.execute("SELECT 1 FROM ingested_files WHERE sha256=?", (sha256,)).fetchone() is not None


def mark_ingested(conn: sqlite3.Connection, sha256: str, *, kind: str, status: str,
                  n_tx: int = 0, n_bills: int = 0, now: datetime | None = None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO ingested_files(sha256, kind, status, n_tx, n_bills, ingested_at) "
        "VALUES (?,?,?,?,?,?)", (sha256, kind, status, n_tx, n_bills, _now_iso(now)))
    conn.commit()


def add_transactions(conn: sqlite3.Connection, sha256: str, records: list[TransactionRecord]) -> int:
    added = 0
    for i, r in enumerate(records):
        cur = conn.execute(
            """INSERT OR IGNORE INTO transactions(source_sha, line_no, tx_date, merchant, amount_hkd,
               currency, category, account_masked, is_recurring, evidence_quote)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (sha256, i, r.tx_date, r.merchant, r.amount_hkd, r.currency, r.category,
             r.account_masked, int(r.is_recurring), seal(r.evidence_quote)))
        added += cur.rowcount
    conn.commit()
    return added


def add_bills(conn: sqlite3.Connection, sha256: str, bills: list[BillDue]) -> int:
    added = 0
    for i, b in enumerate(bills):
        cur = conn.execute(
            """INSERT OR IGNORE INTO bills(source_sha, line_no, biller, amount_hkd, due_date,
               account_masked, evidence_quote) VALUES (?,?,?,?,?,?,?)""",
            (sha256, i, b.biller, b.amount_hkd, b.due_date, b.account_masked, seal(b.evidence_quote)))
        added += cur.rowcount
    conn.commit()
    return added


def add_anomalies(conn: sqlite3.Connection, flags: list[AnomalyFlag], *, source_sha: str = "",
                  now: datetime | None = None) -> int:
    added = 0
    for f in flags:
        cur = conn.execute(
            """INSERT OR IGNORE INTO anomalies(flag_type, severity, summary, evidence_quote,
               source_sha, created_at, dedupe_key) VALUES (?,?,?,?,?,?,?)""",
            (f.flag_type, f.severity, f.summary, seal(f.evidence_quote), source_sha, _now_iso(now),
             hashlib.sha256(f"{f.flag_type}|{f.summary}|{f.evidence_quote}".encode("utf-8")).hexdigest()))
        added += cur.rowcount
    conn.commit()
    return added


def set_recurring(conn: sqlite3.Connection, ids: list[int]) -> None:
    conn.executemany("UPDATE transactions SET is_recurring=1 WHERE id=?", [(i,) for i in ids])
    conn.commit()


def log_event(conn: sqlite3.Connection, event: str, count: int = 0, *, now: datetime | None = None) -> None:
    """Counts and event types only."""
    conn.execute("INSERT INTO finance_audit(ts, event, count) VALUES (?,?,?)",
                 (_now_iso(now), event, int(count)))
    conn.commit()


# --- reads --------------------------------------------------------------------------------------

def _tx_from_row(r: sqlite3.Row) -> TransactionRecord:
    return TransactionRecord(
        tx_date=r["tx_date"], merchant=r["merchant"], amount_hkd=r["amount_hkd"], currency=r["currency"],
        category=r["category"], account_masked=r["account_masked"], is_recurring=bool(r["is_recurring"]),
        evidence_quote=unseal(r["evidence_quote"]))


def list_transactions(conn: sqlite3.Connection, *, month: str | None = None) -> list[TransactionRecord]:
    sql, args = "SELECT * FROM transactions", ()
    if month:
        sql, args = sql + " WHERE tx_date LIKE ?", (month + "-%",)
    return [_tx_from_row(r) for r in conn.execute(sql + " ORDER BY tx_date, id", args)]


def list_transaction_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM transactions ORDER BY tx_date, id"))


def list_bills(conn: sqlite3.Connection) -> list[BillDue]:
    return [BillDue(biller=r["biller"], amount_hkd=r["amount_hkd"], due_date=r["due_date"],
                    account_masked=r["account_masked"], evidence_quote=unseal(r["evidence_quote"]))
            for r in conn.execute("SELECT * FROM bills ORDER BY due_date, id")]


def list_anomalies(conn: sqlite3.Connection) -> list[AnomalyFlag]:
    return [AnomalyFlag(flag_type=r["flag_type"], severity=r["severity"], summary=r["summary"],
                        evidence_quote=unseal(r["evidence_quote"]))
            for r in conn.execute("SELECT * FROM anomalies ORDER BY id")]


def monthly_spend_by_category(conn: sqlite3.Connection, month: str) -> dict[str, float]:
    """Spend (money out, positive amounts only; transfers excluded) per category for YYYY-MM."""
    rows = conn.execute(
        "SELECT category, ROUND(SUM(amount_hkd), 2) AS total FROM transactions "
        "WHERE tx_date LIKE ? AND amount_hkd > 0 AND category != 'transfer' GROUP BY category "
        "ORDER BY total DESC", (month + "-%",))
    return {r["category"]: float(r["total"]) for r in rows}


def audit_events(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    return [(r["event"], r["count"]) for r in conn.execute("SELECT event, count FROM finance_audit ORDER BY id")]


def _db_path_from(settings: object | None) -> Path:
    custom = getattr(settings, "finance_db_path", None)
    return Path(custom) if custom else default_path()


def vault_status(settings: object | None = None) -> dict:
    """Non-sensitive status for the dashboard: file presence, protection level, file counts."""
    path = _db_path_from(settings)
    drop = Path(getattr(settings, "vault_drop_dir", None) or "data/vault_drop")
    status = {
        "db_present": path.exists(),
        "encrypted_at_rest": False,  # whole-file encryption is not available (no SQLCipher)
        "evidence_sealed_dpapi": dpapi_available(),
        "drop_files_waiting": (sum(1 for p in drop.iterdir() if p.is_file() and p.suffix.lower() in (".pdf", ".csv"))
                               if drop.is_dir() else 0),
        "files_ingested": 0, "files_quarantined": 0,
    }
    if status["db_present"]:
        conn = connect(path)
        try:
            for st, key in (("ingested", "files_ingested"), ("quarantined", "files_quarantined")):
                status[key] = conn.execute("SELECT COUNT(*) FROM ingested_files WHERE status=?", (st,)).fetchone()[0]
        finally:
            conn.close()
    return status
