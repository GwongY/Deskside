"""Isolated SQLite/SQLCipher store for the read-only finance vault (data/finance.db).

Kept in its own file, never in secretary.db, so the campus database can be shared, exported or
backed up without ever carrying money data. Only masked accounts (****1234) are stored; the
domain models refuse full card/account numbers.

At-rest protection (honest summary):
- With the `vault` extra installed (`sqlcipher3-wheels`) the whole file is SQLCipher-encrypted
  (AES-256). The key is a random 256-bit raw key: in data/finance.key sealed with DPAPI on Windows
  (bound to the current Windows user); in the login Keychain on macOS (finance.key then holds only a
  marker); or derived from FINANCE_DB_KEY if that is set. An existing
  plaintext finance.db is re-encrypted on first connect. Disable with FINANCE_DB_ENCRYPT=0.
  Losing finance.key makes finance.db unreadable; re-import the statements from the drop folder.
  Elsewhere (Linux, or macOS without `keyring`) the key file is plain text, and vault_status says so
  (`key_protection="plain_file"`), because that is not real protection.
- Without SQLCipher the file is plain SQLite and vault_status reports encrypted_at_rest=False.
- On Windows, the raw statement line (`evidence_quote`) is additionally wrapped with DPAPI
  (CryptProtectData) before it is written. Merchants/amounts stay plain inside the database so SQL
  can aggregate them. Off Windows the value is stored as-is. Disable with FINANCE_DB_DPAPI=0.
- data/ is git-ignored; data/finance.db and data/vault_drop/ are also listed explicitly.
"""
from __future__ import annotations

import base64
import functools
import hashlib
import os
import secrets
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from secretary.domain import AnomalyFlag, BillDue, TransactionRecord
from secretary.safety import personal_detail
from secretary.safety.personal_detail import mask  # noqa: F401 - re-exported: the only form that leaves the vault

try:
    from sqlcipher3 import dbapi2 as _sqlcipher  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - optional `vault` extra
    _sqlcipher = None

DEFAULT_FINANCE_DB = Path("data/finance.db")
_DPAPI_PREFIX = "dpapi1:"
_SQLITE_PLAIN_HEADER = b"SQLite format 3\x00"
_KEY_SALT = b"campus-secretary/finance-db/v1"
KeyProtection = Literal["passphrase", "dpapi", "macos_keychain", "env", "plain_file", "none"]
# macOS: the key lives in the login Keychain; finance.key then only holds this marker.
_KEYCHAIN_SERVICE = "campus-secretary.finance-vault"
_KEYCHAIN_MARKER = "keychain1:"
RECOVERY_NOTE = ("Vault key is device-bound; if it is lost or reset, delete finance.db and "
                 "re-import statements from vault_drop/.")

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

-- The owner's own sensitive details for filling forms (HKID, phone, ...). Typed by the owner in
-- Settings or in his own chat message, never taken from mail, LMS pages or PDFs, never sent to a model.
CREATE TABLE IF NOT EXISTS personal_detail (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,          -- sealed with DPAPI on Windows, like evidence_quote
  updated_at TEXT NOT NULL
);

-- Daily health summaries imported from Apple Health export.zip/export.xml.
-- Stored ONLY when the vault database is encrypted (SQLCipher active). Raw records are never stored.
CREATE TABLE IF NOT EXISTS health_daily (
  day         TEXT NOT NULL,         -- YYYY-MM-DD in the record's own timezone offset
  measure     TEXT NOT NULL,         -- steps | resting_hr | heart_rate | sleep_min | sleep_in_bed_min | workouts
  value       REAL NOT NULL,
  unit        TEXT NOT NULL,         -- count | bpm | min | sessions
  detail_json TEXT NOT NULL DEFAULT '{}',
  export_date TEXT NOT NULL,         -- YYYY-MM-DD of the export that wrote this row
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (day, measure)
);
CREATE INDEX IF NOT EXISTS ix_health_daily_day ON health_daily(day);

CREATE TABLE IF NOT EXISTS health_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- Numbers the owner typed (pipeline/health_typed.py). Kept apart from the imported ones: neither erases the other.
CREATE TABLE IF NOT EXISTS health_typed (
  day        TEXT NOT NULL,
  measure    TEXT NOT NULL,          -- sleep_min | steps | exercise_min | resting_hr | heart_rate
  value      REAL NOT NULL,
  unit       TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (day, measure)
);

CREATE TABLE IF NOT EXISTS health_undo (
  id           INTEGER PRIMARY KEY,
  ts           TEXT NOT NULL,
  changes_json TEXT NOT NULL,
  undone_at    TEXT
);

-- What is shown: the typed number wins for its day and field. Workout minutes count as exercise minutes.
CREATE VIEW IF NOT EXISTS health_effective AS
  SELECT day, measure, value, unit, detail_json, export_date, 0 AS typed FROM health_daily d
   WHERE NOT EXISTS (SELECT 1 FROM health_typed t WHERE t.day = d.day
                     AND (t.measure = d.measure OR (t.measure = 'sleep_min' AND d.measure = 'sleep_in_bed_min')))
  UNION ALL
  SELECT day, 'exercise_min', CAST(json_extract(detail_json, '$.total_min') AS REAL), 'min', '{}', export_date, 0
    FROM health_daily w
   WHERE measure = 'workouts' AND json_extract(detail_json, '$.total_min') IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM health_typed t WHERE t.day = w.day AND t.measure = 'exercise_min')
  UNION ALL
  SELECT day, measure, value, unit, '{}', day, 1 FROM health_typed;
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


def _conn_dir(conn: Any) -> Path | None:
    try:
        for r in conn.execute("PRAGMA database_list"):
            if r[1] == "main" and r[2]:
                return Path(r[2]).parent
    except Exception:  # noqa: BLE001
        return None
    return None


def seal(text: str, *, data_dir: Path | None = None) -> str:
    """Wrap sensitive text for storage (AES-GCM under passphrase lock, else DPAPI on Windows)."""
    if data_dir is not None:
        from secretary.store import vault_lock

        if vault_lock.is_passphrase_mode(data_dir):
            return vault_lock.seal_text(data_dir, text)
    if not dpapi_available():
        return text
    try:
        return _DPAPI_PREFIX + base64.b64encode(_dpapi(text.encode("utf-8"), protect=True)).decode("ascii")
    except OSError:
        return text  # honest fallback: stored plain rather than failing the whole ingest


def unseal(stored: str, *, data_dir: Path | None = None) -> str:
    from secretary.store import vault_lock

    if stored.startswith(vault_lock.VLOCK_PREFIX):
        if data_dir is None:
            raise vault_lock.VaultLockedError("Vault directory is required to decrypt passphrase-sealed data.")
        return vault_lock.unseal_text(data_dir, stored)
    if not stored.startswith(_DPAPI_PREFIX):
        return stored
    return _dpapi(base64.b64decode(stored[len(_DPAPI_PREFIX):]), protect=False).decode("utf-8")


# --- SQLCipher key management & migration ------------------------------------------------------

def sqlcipher_available() -> bool:
    return _sqlcipher is not None and os.environ.get("FINANCE_DB_ENCRYPT", "1") != "0"


HEALTH_ENCRYPT_INSTALL_HINT = (
    'Health data is not stored because the encryption add-on is missing or turned off. '
    'Install it with: pip install "sqlcipher3-wheels" (or pip install -e ".[vault]").'
)


def health_encryption_ok(db_path: Path | str | None = None) -> tuple[bool, str]:
    """True only when SQLCipher encryption is active and the vault file is not plain SQLite."""
    if not sqlcipher_available():
        return False, HEALTH_ENCRYPT_INSTALL_HINT
    if db_path is not None:
        p = Path(db_path)
        if str(p) != ":memory:" and p.exists() and is_plaintext_sqlite(p):
            return False, HEALTH_ENCRYPT_INSTALL_HINT
    return True, ""


def is_plaintext_sqlite(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < 16:
        return False
    with path.open("rb") as f:
        return f.read(16) == _SQLITE_PLAIN_HEADER


def key_file_for(db_path: Path) -> Path:
    return db_path.with_suffix(".key")


@functools.lru_cache(maxsize=4)
def _key_from_passphrase(passphrase: str) -> str:
    # one slow KDF per process, not per connection (the dashboard reconnects every few seconds)
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), _KEY_SALT, 300_000).hex()


def _keyring():
    """The `keyring` module on macOS (login Keychain), else None. Disable with FINANCE_DB_KEYCHAIN=0."""
    if sys.platform != "darwin" or os.environ.get("FINANCE_DB_KEYCHAIN", "1") == "0":
        return None
    try:
        import keyring  # type: ignore[import-not-found]  # `vault` extra, macOS only
    except Exception:
        return None
    return keyring


def _keychain_account(db_path: Path) -> str:
    return str(Path(db_path).resolve())


def _keychain_save(db_path: Path, key_hex: str) -> bool:
    kr = _keyring()
    if kr is None:
        return False
    try:
        kr.set_password(_KEYCHAIN_SERVICE, _keychain_account(db_path), key_hex)
        return kr.get_password(_KEYCHAIN_SERVICE, _keychain_account(db_path)) == key_hex
    except Exception:
        return False


def _keychain_load(db_path: Path) -> str | None:
    kr = _keyring()
    if kr is None:
        return None
    try:
        return kr.get_password(_KEYCHAIN_SERVICE, _keychain_account(db_path))
    except Exception:
        return None


def delete_keychain_key(db_path: Path) -> bool:
    """Crypto-shred on macOS: remove the vault key from the Keychain. False if there was none."""
    kr = _keyring()
    if kr is None:
        return False
    try:
        kr.delete_password(_KEYCHAIN_SERVICE, _keychain_account(db_path))
        return True
    except Exception:
        return False


def _valid_key(key: str | None) -> bool:
    return bool(key) and len(key) == 64 and all(c in "0123456789abcdef" for c in key)


def _read_existing_key(key_file: Path, db_path: Path) -> str:
    # The winner of the exclusive create may not have written yet: wait briefly instead of failing.
    for _ in range(40):
        content = key_file.read_text(encoding="utf-8").strip()
        if content:
            key = _keychain_load(db_path) if content.startswith(_KEYCHAIN_MARKER) else unseal(content).strip()
            if _valid_key(key):
                return key  # type: ignore[return-value]
        time.sleep(0.05)
    if key_file.read_text(encoding="utf-8").startswith(_KEYCHAIN_MARKER):
        raise ValueError(f"the finance vault key for {db_path} is missing from the macOS Keychain. {RECOVERY_NOTE}")
    raise ValueError(f"{key_file} is not a valid finance vault key. {RECOVERY_NOTE}")


def _load_or_create_key(db_path: Path) -> str:
    """64 hex chars = a 256-bit raw SQLCipher key (no per-connection KDF)."""
    env_key = os.environ.get("FINANCE_DB_KEY", "").strip()
    if env_key:
        return _key_from_passphrase(env_key)
    key_file = key_file_for(db_path)
    key_file.parent.mkdir(parents=True, exist_ok=True)
    new_key = secrets.token_hex(32)
    try:
        # exclusive create: two first-time connects must not each write (and use) a different key
        with key_file.open("x", encoding="utf-8") as f:
            f.write(_KEYCHAIN_MARKER if _keychain_save(db_path, new_key) else seal(new_key))
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass
        return new_key
    except FileExistsError:
        return _read_existing_key(key_file, db_path)


def key_protection(db_path: Path) -> KeyProtection:
    from secretary.store import vault_lock

    if vault_lock.is_passphrase_mode(db_path.parent):
        return "passphrase"
    if os.environ.get("FINANCE_DB_KEY", "").strip():
        return "env"
    key_file = key_file_for(db_path)
    if not key_file.is_file():
        return "none"
    content = key_file.read_text(encoding="utf-8")
    if content.startswith(_KEYCHAIN_MARKER):
        return "macos_keychain"
    return "dpapi" if content.startswith(_DPAPI_PREFIX) else "plain_file"


def _apply_key(conn: Any, key_hex: str) -> None:
    conn.execute(f"PRAGMA key = \"x'{key_hex}'\"")  # key_hex is our own validated hex, never user text


def _migrate_plaintext_to_sqlcipher(path: Path, key_hex: str) -> None:
    """Re-encrypt an existing plaintext finance.db in place (write a temp copy, then swap)."""
    tmp = path.with_suffix(".enc.tmp")
    tmp.unlink(missing_ok=True)
    plain = sqlite3.connect(str(path), timeout=30)
    try:
        dump_sql = "\n".join(plain.iterdump())
    finally:
        plain.close()
    enc = _sqlcipher.connect(str(tmp), timeout=30)
    try:
        _apply_key(enc, key_hex)
        enc.executescript(dump_sql)
        enc.commit()
    finally:
        enc.close()
    os.replace(tmp, path)


# --- connection ---------------------------------------------------------------------------------

# Set to True by tests/conftest.py to skip fsyncs on throwaway test databases.
_TEST_SYNC_OFF = False


def connect(path: Path | str | None = None) -> Any:
    """sqlite3-compatible connection (a sqlcipher3 one when encryption is on); rows support r["col"]."""
    p = Path(path) if path is not None else default_path()
    in_memory = str(p) == ":memory:"
    if not in_memory:
        p.parent.mkdir(parents=True, exist_ok=True)

    if not in_memory:
        from secretary.store import vault_lock

        if vault_lock.is_passphrase_mode(p.parent):
            if _sqlcipher is None:
                raise vault_lock.VaultLockError("SQLCipher is not installed, so this encrypted vault cannot be opened.")
            key_hex = vault_lock.require_finance_db_key(p.parent)
            conn = _sqlcipher.connect(str(p), timeout=30)
            conn.row_factory = _sqlcipher.Row
            _apply_key(conn, key_hex)
            if _TEST_SYNC_OFF:
                conn.execute("PRAGMA synchronous = OFF")
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()  # wrong key fails loudly here
            conn.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
            conn.commit()
            return conn

    if sqlcipher_available():
        key_hex = secrets.token_hex(32) if in_memory else _load_or_create_key(p)
        if not in_memory and is_plaintext_sqlite(p):
            _migrate_plaintext_to_sqlcipher(p, key_hex)
        conn = _sqlcipher.connect(str(p), timeout=30)
        conn.row_factory = _sqlcipher.Row
        _apply_key(conn, key_hex)
        if _TEST_SYNC_OFF and not in_memory:
            conn.execute("PRAGMA synchronous = OFF")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()  # wrong key fails loudly here
        conn.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
        conn.commit()
        return conn

    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    if _TEST_SYNC_OFF and not in_memory:
        conn.execute("PRAGMA synchronous = OFF")
    conn.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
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
    ddir = _conn_dir(conn)
    added = 0
    for i, r in enumerate(records):
        cur = conn.execute(
            """INSERT OR IGNORE INTO transactions(source_sha, line_no, tx_date, merchant, amount_hkd,
               currency, category, account_masked, is_recurring, evidence_quote)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (sha256, i, r.tx_date, r.merchant, r.amount_hkd, r.currency, r.category,
             r.account_masked, int(r.is_recurring), seal(r.evidence_quote, data_dir=ddir)))
        added += cur.rowcount
    conn.commit()
    return added


def add_bills(conn: sqlite3.Connection, sha256: str, bills: list[BillDue]) -> int:
    ddir = _conn_dir(conn)
    added = 0
    for i, b in enumerate(bills):
        cur = conn.execute(
            """INSERT OR IGNORE INTO bills(source_sha, line_no, biller, amount_hkd, due_date,
               account_masked, evidence_quote) VALUES (?,?,?,?,?,?,?)""",
            (sha256, i, b.biller, b.amount_hkd, b.due_date, b.account_masked, seal(b.evidence_quote, data_dir=ddir)))
        added += cur.rowcount
    conn.commit()
    return added


def add_anomalies(conn: sqlite3.Connection, flags: list[AnomalyFlag], *, source_sha: str = "",
                  now: datetime | None = None) -> int:
    ddir = _conn_dir(conn)
    added = 0
    for f in flags:
        cur = conn.execute(
            """INSERT OR IGNORE INTO anomalies(flag_type, severity, summary, evidence_quote,
               source_sha, created_at, dedupe_key) VALUES (?,?,?,?,?,?,?)""",
            (f.flag_type, f.severity, f.summary, seal(f.evidence_quote, data_dir=ddir), source_sha, _now_iso(now),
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


def set_personal_detail(conn: sqlite3.Connection, key: str, value: str, now: datetime | None = None) -> str:
    """Validate, normalise and store one detail. Returns the masked value (never the raw one).
    Raises PersonalDetailError with a fixed sentence that does not repeat the value."""
    clean = personal_detail.validate(key, value)
    conn.execute(
        "INSERT INTO personal_detail(key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, seal(clean, data_dir=_conn_dir(conn)), _now_iso(now)))
    conn.commit()
    return mask(key, clean)


def delete_personal_detail(conn: sqlite3.Connection, key: str) -> bool:
    cur = conn.execute("DELETE FROM personal_detail WHERE key = ?", (key,))
    conn.commit()
    return cur.rowcount > 0


# --- reads --------------------------------------------------------------------------------------

def get_personal_details(conn: sqlite3.Connection) -> dict[str, str]:
    """RAW values, for form_fill's code path only. Everything that leaves the process uses
    `masked_personal_details`."""
    ddir = _conn_dir(conn)
    return {r["key"]: unseal(r["value"], data_dir=ddir) for r in conn.execute("SELECT key, value FROM personal_detail")
            if r["key"] in personal_detail.KEYS}


def masked_personal_details(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    """key -> {"masked", "updated_at"} for the keys that are saved. Safe for API responses."""
    ddir = _conn_dir(conn)
    out: dict[str, dict[str, str]] = {}
    for r in conn.execute("SELECT key, value, updated_at FROM personal_detail"):
        if r["key"] in personal_detail.KEYS:
            out[r["key"]] = {"masked": mask(r["key"], unseal(r["value"], data_dir=ddir)), "updated_at": r["updated_at"]}
    return out


def _tx_from_row(r: sqlite3.Row, *, data_dir: Path | None = None) -> TransactionRecord:
    return TransactionRecord(
        tx_date=r["tx_date"], merchant=r["merchant"], amount_hkd=r["amount_hkd"], currency=r["currency"],
        category=r["category"], account_masked=r["account_masked"], is_recurring=bool(r["is_recurring"]),
        evidence_quote=unseal(r["evidence_quote"], data_dir=data_dir))


def list_transactions(conn: sqlite3.Connection, *, month: str | None = None) -> list[TransactionRecord]:
    ddir = _conn_dir(conn)
    sql, args = "SELECT * FROM transactions", ()
    if month:
        sql, args = sql + " WHERE tx_date LIKE ?", (month + "-%",)
    return [_tx_from_row(r, data_dir=ddir) for r in conn.execute(sql + " ORDER BY tx_date, id", args)]


def list_transaction_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM transactions ORDER BY tx_date, id"))


def list_bills(conn: sqlite3.Connection) -> list[BillDue]:
    ddir = _conn_dir(conn)
    return [BillDue(biller=r["biller"], amount_hkd=r["amount_hkd"], due_date=r["due_date"],
                    account_masked=r["account_masked"], evidence_quote=unseal(r["evidence_quote"], data_dir=ddir))
            for r in conn.execute("SELECT * FROM bills ORDER BY due_date, id")]


def list_anomalies(conn: sqlite3.Connection) -> list[AnomalyFlag]:
    ddir = _conn_dir(conn)
    return [AnomalyFlag(flag_type=r["flag_type"], severity=r["severity"], summary=r["summary"],
                        evidence_quote=unseal(r["evidence_quote"], data_dir=ddir))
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
    from secretary.store import db as campus_db, vault_lock

    path = _db_path_from(settings)
    drop = Path(getattr(settings, "vault_drop_dir", None) or "data/vault_drop")
    campus_path = Path(getattr(settings, "db_path", None) or path.parent / "secretary.db")
    db_present = path.exists()
    locked = vault_lock.is_locked(path.parent)
    passphrase_mode = vault_lock.is_passphrase_mode(path.parent)
    status = {
        "db_present": db_present,
        # read from the file itself, not from whether the module imports
        "encrypted_at_rest": bool(db_present and path.stat().st_size >= 16 and not is_plaintext_sqlite(path)),
        "campus_db_encrypted": campus_db.is_encrypted_db(campus_path),
        "sqlcipher_installed": sqlcipher_available(),
        "key_protection": key_protection(path),
        "passphrase_lock": passphrase_mode,
        "locked": locked,
        "evidence_sealed_dpapi": dpapi_available() and not passphrase_mode,
        "drop_files_waiting": (sum(1 for p in drop.iterdir() if p.is_file() and p.suffix.lower() in (".pdf", ".csv"))
                               if drop.is_dir() else 0),
        "files_ingested": 0, "files_quarantined": 0, "personal_details": 0,
        "recovery_note": ("Passphrase-locked with a RAM-only key; if you forget the passphrase, data cannot be recovered."
                          if passphrase_mode else RECOVERY_NOTE),
    }
    if locked:
        status["unreadable_reason"] = "vault is locked"
    elif db_present and status["encrypted_at_rest"] and not status["sqlcipher_installed"]:
        status["unreadable_reason"] = "encrypted vault but SQLCipher is not installed or is disabled"
    elif db_present:
        conn = connect(path)
        try:
            for st, key in (("ingested", "files_ingested"), ("quarantined", "files_quarantined")):
                status[key] = conn.execute("SELECT COUNT(*) FROM ingested_files WHERE status=?", (st,)).fetchone()[0]
            status["personal_details"] = conn.execute("SELECT COUNT(*) FROM personal_detail").fetchone()[0]  # a count only
        finally:
            conn.close()
    return status
