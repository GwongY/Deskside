"""Per-account vaults (docs/LOYAL_UPGRADES_SPEC.md B4). Code only: no model, no network.

Each mail or portal account keeps the raw text of its messages in its own encrypted file,
`<data dir>/accounts/<account>.db`, with its own random 256-bit key in `<account>.key` (sealed with DPAPI on
Windows, as the finance vault key is). Forgetting an account deletes both files, so its text can't come back.

How the rest of the app keeps working:
- After a message has been processed, `move_processed` copies its body into the account's vault, reads it back to
  check it, and only then replaces the body in the main database with a marker, `[IN_ACCOUNT_VAULT:<account>]`.
  Items, evidence quotes, titles and meta stay in the main database.
- Every main connection (`store/db.connect`) has the SQL function `vault_body(id, body_text)`. Queries that read old
  bodies select `vault_body(r.id, r.body_text) AS body_text`, which returns the stored text, or the real text from
  the vault for a marker. A vault that is missing reads as the retention placeholder, like a blanked message.
- Retention and "delete my data" also delete the vault copies (`purge`).

Safety of the switch: it is off unless `ACCOUNT_VAULTS=on`. `secretary vaults migrate --dry-run` counts what would
move; `secretary vaults migrate` first writes a backup of the main database; `secretary vaults rollback` puts every
body back into the main database and deletes the vault files only after every body was put back.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from secretary.store import finance_db

RETENTION_PLACEHOLDER = "[REDACTED_BY_RETENTION_TTL]"  # the same text as compliance.RETENTION_PLACEHOLDER

MARKER_PREFIX = "[IN_ACCOUNT_VAULT:"
_MARKER = re.compile(r"^\[IN_ACCOUNT_VAULT:([a-z0-9][a-z0-9-]{0,47})\]$")
_SLUG = re.compile(r"[^a-z0-9]+")
VAULT_SCHEMA = """
CREATE TABLE IF NOT EXISTS body (
  raw_item_id INTEGER PRIMARY KEY,
  body_text   TEXT NOT NULL,
  moved_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS info (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
NEVER_MOVED_KINDS = ("decoy",)


def marker(account: str) -> str:
    return f"{MARKER_PREFIX}{account}]"


def account_of_marker(text: str | None) -> str | None:
    m = _MARKER.match(text or "")
    return m.group(1) if m else None


def _slug(text: str, limit: int = 32) -> str:
    return _SLUG.sub("-", (text or "").casefold()).strip("-")[:limit].strip("-") or "x"


def account_for(kind: str, source_name: str, mail_address: str = "") -> str | None:
    """The account a source belongs to: one per mailbox, one per LMS kind, one per portal site. None: never moved."""
    if kind in NEVER_MOVED_KINDS:
        return None
    if kind == "outlook":  # every mail sender of one mailbox shares the mailbox's account
        addr = (mail_address or "").strip().casefold()
        return "mail-" + hashlib.sha256(addr.encode()).hexdigest()[:8] if addr else "mail"
    if kind == "portal":
        return "site-" + _slug(source_name.split(":", 1)[-1])
    return _slug(kind, 24)


def label_for(account: str, mail_address: str = "") -> str:
    if account.startswith("mail"):
        addr = (mail_address or "").strip()
        if addr and account == account_for("outlook", "", addr) and "@" in addr:
            user, _, host = addr.partition("@")
            return f"Mail {user[:1]}***@{host}"
        return "Mail"
    if account.startswith("site-"):
        return "Site " + account[5:]
    return account.capitalize()


def vault_dir(db_path: Path | str) -> Path:
    return Path(db_path).parent / "accounts"


def vault_path(db_path: Path | str, account: str) -> Path:
    if account_of_marker(marker(account)) != account:
        raise ValueError("bad account name")
    return vault_dir(db_path) / f"{account}.db"


def main_db_path(conn: sqlite3.Connection) -> Path | None:
    for r in conn.execute("PRAGMA database_list"):
        if r[1] == "main":
            return Path(r[2]) if r[2] else None
    return None


# --- the vault file -------------------------------------------------------------------------------

def _key(path: Path) -> str:
    """A random key per file (never the FINANCE_DB_KEY passphrase, which would give every account the same key)."""
    key_file = finance_db.key_file_for(path)
    key_file.parent.mkdir(parents=True, exist_ok=True)
    new_key = secrets.token_hex(32)
    try:
        with key_file.open("x", encoding="utf-8") as f:
            f.write(finance_db.seal(new_key))
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass
        return new_key
    except FileExistsError:
        key = finance_db.unseal(key_file.read_text(encoding="utf-8").strip()).strip()
        if not finance_db._valid_key(key):
            raise ValueError(f"{key_file.name} is not a valid account vault key")
        return key


def encrypted() -> bool:
    return finance_db.sqlcipher_available()


def open_vault(path: Path, *, create: bool = True) -> Any | None:
    """A connection to one account vault, or None when it does not exist and `create` is False."""
    if not create and not path.is_file():
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    from secretary.store import vault_lock

    data_dir = path.parent.parent
    if vault_lock.is_passphrase_mode(data_dir):
        if finance_db._sqlcipher is None:
            raise vault_lock.VaultLockError("SQLCipher is not installed, so this encrypted account vault cannot be opened.")
        conn = finance_db._sqlcipher.connect(str(path), timeout=30)
        conn.row_factory = finance_db._sqlcipher.Row
        finance_db._apply_key(conn, vault_lock.require_account_db_key(data_dir, path.stem))
        if finance_db._TEST_SYNC_OFF:
            conn.execute("PRAGMA synchronous = OFF")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()  # a wrong key fails here
    elif encrypted():
        conn = finance_db._sqlcipher.connect(str(path), timeout=30)
        conn.row_factory = finance_db._sqlcipher.Row
        finance_db._apply_key(conn, _key(path))
        if finance_db._TEST_SYNC_OFF:
            conn.execute("PRAGMA synchronous = OFF")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()  # a wrong key fails here
    else:
        conn = sqlite3.connect(str(path), timeout=30)
        conn.row_factory = sqlite3.Row
        if finance_db._TEST_SYNC_OFF:
            conn.execute("PRAGMA synchronous = OFF")
    conn.executescript("BEGIN;\n" + VAULT_SCHEMA + "\nCOMMIT;")
    conn.commit()
    return conn


def make_reader(db_path: Path | str | None) -> Callable[[Any, Any], Any]:
    """The `vault_body(id, body_text)` SQL function for one main database."""
    cache: dict[str, Any] = {}

    def vault_body(raw_id: Any, stored: Any) -> Any:
        account = account_of_marker(stored) if isinstance(stored, str) and stored.startswith(MARKER_PREFIX) else None
        if account is None or db_path is None:
            return stored
        try:
            conn = cache.get(account)
            if conn is None:
                conn = open_vault(vault_path(db_path, account), create=False)
                if conn is None:
                    return RETENTION_PLACEHOLDER
                cache[account] = conn
            row = conn.execute("SELECT body_text FROM body WHERE raw_item_id = ?", (int(raw_id),)).fetchone()
        except Exception:  # noqa: BLE001 - a damaged or forgotten vault reads as a blanked message
            return RETENTION_PLACEHOLDER
        return row["body_text"] if row is not None else RETENTION_PLACEHOLDER

    return vault_body


def register(conn: sqlite3.Connection, db_path: Path | str | None) -> None:
    conn.create_function("vault_body", 2, make_reader(None if str(db_path) == ":memory:" else db_path),
                         deterministic=True)


# --- migration and moves --------------------------------------------------------------------------

@dataclass
class MoveResult:
    dry_run: bool
    per_account: dict[str, int]
    backup: str | None = None

    @property
    def total(self) -> int:
        return sum(self.per_account.values())


def _candidates(conn: sqlite3.Connection, mail_address: str) -> list[tuple[int, str, str]]:
    """(raw id, account, body) of processed rows whose body is still in the main database."""
    rows = conn.execute(
        """SELECT r.id, r.body_text, s.kind, s.name FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE (r.extracted_at IS NOT NULL OR r.filtered_reason IS NOT NULL)
             AND r.body_text != ? AND r.body_text NOT LIKE ?""",
        (RETENTION_PLACEHOLDER, MARKER_PREFIX + "%")).fetchall()
    out = []
    for r in rows:
        if (account := account_for(r["kind"], r["name"], mail_address)) is not None:
            out.append((int(r["id"]), account, r["body_text"] or ""))
    return out


def backup_main(conn: sqlite3.Connection, db_path: Path, now: datetime) -> Path:
    dest = db_path.parent / "backup" / f"{db_path.stem}-before-vaults-{now:%Y%m%d-%H%M%S}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(str(dest))
    try:
        conn.backup(target)
    finally:
        target.close()
    return dest


def move_processed(conn: sqlite3.Connection, *, now: datetime, mail_address: str = "", dry_run: bool = False,
                   backup: bool = False) -> MoveResult:
    """Move processed bodies into their account vaults. Each body is written, committed and read back in its vault
    before the main database's copy is replaced by the marker."""
    db_path = main_db_path(conn)
    if db_path is None:
        return MoveResult(dry_run, {})
    todo = _candidates(conn, mail_address)
    counts: dict[str, int] = {}
    for _, account, _ in todo:
        counts[account] = counts.get(account, 0) + 1
    if dry_run or not todo:
        return MoveResult(dry_run, counts)
    backup_file = str(backup_main(conn, db_path, now).name) if backup else None
    stamp = now.isoformat(timespec="seconds")
    by_account: dict[str, list[tuple[int, str]]] = {}
    for rid, account, body in todo:
        by_account.setdefault(account, []).append((rid, body))
    moved: dict[str, int] = {}
    for account, rows in by_account.items():
        vault = open_vault(vault_path(db_path, account))
        try:
            vault.executemany("INSERT OR REPLACE INTO body(raw_item_id, body_text, moved_at) VALUES (?, ?, ?)",
                              [(rid, body, stamp) for rid, body in rows])
            vault.execute("INSERT OR REPLACE INTO info(key, value) VALUES ('last_moved_at', ?)", (stamp,))
            vault.commit()
            ok = []
            for rid, body in rows:
                got = vault.execute("SELECT body_text FROM body WHERE raw_item_id = ?", (rid,)).fetchone()
                if got is not None and got["body_text"] == body:
                    ok.append(rid)
        finally:
            vault.close()
        mark = marker(account)
        conn.executemany("UPDATE raw_item SET body_text = ? WHERE id = ? AND body_text NOT LIKE ?",
                         [(mark, rid, MARKER_PREFIX + "%") for rid in ok])
        moved[account] = len(ok)
    conn.commit()
    _audit(conn, "account_vault_move", {"accounts": len(moved), "bodies": sum(moved.values())}, now)
    return MoveResult(False, moved, backup_file)


def rollback(conn: sqlite3.Connection, *, now: datetime) -> dict[str, Any]:
    """Put every body back into the main database. Vault files are deleted only if every marker was restored."""
    db_path = main_db_path(conn)
    if db_path is None:
        return {"restored": 0, "missing": 0, "deleted_vaults": 0}
    rows = conn.execute("SELECT id, body_text FROM raw_item WHERE body_text LIKE ?", (MARKER_PREFIX + "%",)).fetchall()
    restored = missing = 0
    vaults: dict[str, Any] = {}
    try:
        for r in rows:
            account = account_of_marker(r["body_text"])
            if account is None:
                continue
            if account not in vaults:
                vaults[account] = open_vault(vault_path(db_path, account), create=False)
            v = vaults[account]
            got = v.execute("SELECT body_text FROM body WHERE raw_item_id = ?", (int(r["id"]),)).fetchone() if v else None
            if got is None:
                missing += 1
                continue
            conn.execute("UPDATE raw_item SET body_text = ? WHERE id = ?", (got["body_text"], int(r["id"])))
            restored += 1
        conn.commit()
    finally:
        for v in vaults.values():
            if v is not None:
                v.close()
    deleted = 0
    if missing == 0:
        for account in list_vault_files(db_path):
            delete_vault_files(db_path, account)
            deleted += 1
    _audit(conn, "account_vault_rollback", {"restored": restored, "missing": missing, "deleted_vaults": deleted}, now)
    return {"restored": restored, "missing": missing, "deleted_vaults": deleted}


def purge(conn: sqlite3.Connection, raw_ids: list[int]) -> int:
    """Delete the vault copies of these rows (retention and 'delete my data'). Returns how many were deleted."""
    db_path = main_db_path(conn)
    if db_path is None or not raw_ids:
        return 0
    marks = conn.execute(
        f"SELECT id, body_text FROM raw_item WHERE body_text LIKE ? AND id IN ({','.join('?' * len(raw_ids))})",
        (MARKER_PREFIX + "%", *[int(i) for i in raw_ids])).fetchall()
    by_account: dict[str, list[int]] = {}
    for r in marks:
        if (account := account_of_marker(r["body_text"])) is not None:
            by_account.setdefault(account, []).append(int(r["id"]))
    n = 0
    for account, ids in by_account.items():
        v = open_vault(vault_path(db_path, account), create=False)
        if v is None:
            continue
        try:
            n += v.execute(f"DELETE FROM body WHERE raw_item_id IN ({','.join('?' * len(ids))})", ids).rowcount
            v.commit()
        finally:
            v.close()
    return n


def purge_older_than(conn: sqlite3.Connection, cutoff_iso: str) -> int:
    ids = [int(r["id"]) for r in conn.execute(
        "SELECT id FROM raw_item WHERE fetched_at < ? AND body_text LIKE ?", (cutoff_iso, MARKER_PREFIX + "%"))]
    return purge(conn, ids)


# --- accounts -------------------------------------------------------------------------------------

def list_vault_files(db_path: Path) -> list[str]:
    d = vault_dir(db_path)
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.db") if account_of_marker(marker(p.stem)) == p.stem)


def delete_vault_files(db_path: Path, account: str) -> None:
    p = vault_path(db_path, account)
    for f in (p, finance_db.key_file_for(p), p.with_name(p.name + "-wal"), p.with_name(p.name + "-shm")):
        f.unlink(missing_ok=True)


def list_accounts(conn: sqlite3.Connection, *, mail_address: str = "") -> list[dict[str, Any]]:
    """One row per account vault: label, size, encryption, key protection, bodies and last move. No path."""
    db_path = main_db_path(conn)
    if db_path is None:
        return []
    counts = {account_of_marker(r["b"]): int(r["n"]) for r in conn.execute(
        "SELECT body_text AS b, COUNT(*) AS n FROM raw_item WHERE body_text LIKE ? GROUP BY body_text",
        (MARKER_PREFIX + "%",))}
    out = []
    for account in list_vault_files(db_path):
        p = vault_path(db_path, account)
        last = None
        try:
            v = open_vault(p, create=False)
            if v is not None:
                row = v.execute("SELECT value FROM info WHERE key = 'last_moved_at'").fetchone()
                last = row["value"] if row else None
                v.close()
            state = "encrypted" if not finance_db.is_plaintext_sqlite(p) else "plain"
        except Exception:  # noqa: BLE001 - a vault this PC can't open is still listed
            state = "unreadable"
        out.append({"account": account, "label": label_for(account, mail_address), "bodies": counts.get(account, 0),
                    "size_bytes": p.stat().st_size if p.is_file() else 0, "state": state,
                    "key": _key_protection_file(p), "last_moved_at": last})
    return out


def _key_protection_file(p: Path) -> str:
    kf = finance_db.key_file_for(p)
    if not kf.is_file():
        return "none"
    return "dpapi" if kf.read_text(encoding="utf-8").startswith("dpapi1:") else "plain_file"


def sources_of_account(conn: sqlite3.Connection, account: str, *, mail_address: str = "") -> list[int]:
    return [int(r["id"]) for r in conn.execute("SELECT id, kind, name FROM source")
            if account_for(r["kind"], r["name"], mail_address) == account]


def _audit(conn: sqlite3.Connection, event: str, detail: dict[str, Any], now: datetime) -> None:
    from secretary.store import repo
    repo.audit(conn, "owner", event, detail, now=now)


def forget_account(conn: sqlite3.Connection, account: str, *, now: datetime, mail_address: str = "",
                   confirm: bool = False) -> dict[str, Any]:
    """'Forget this account': every message, item and opportunity from its sources, then its vault file and key.
    With confirm False it only counts. Senders are not muted (the owner forgets the account, not a sender).
    The audit row holds counts only."""
    from secretary import mydata

    db_path = main_db_path(conn)
    if db_path is None or account_of_marker(marker(account)) != account:
        return {"ok": False, "message": "No such account."}
    sources = sources_of_account(conn, account, mail_address=mail_address)
    has_file = vault_path(db_path, account).is_file()
    if not sources and not has_file:
        return {"ok": False, "message": "No such account."}
    plans = [p for p in (mydata.plan_delete(conn, "source", str(sid)) for sid in sources) if p is not None]
    counts: dict[str, int] = {}
    for p in plans:
        for k, v in p.counts.items():
            counts[k] = counts.get(k, 0) + v
    if not confirm:
        return {"ok": True, "confirm_needed": True, "label": label_for(account, mail_address), "counts": counts,
                "sources": len(sources), "vault_file": has_file}
    for p in plans:
        args = p.arguments()
        args["mute"] = None
        mydata.execute_delete(conn, None, args, now=now, tier="T2", mute_threshold=0,
                              run_ref=f"forget-account-{account}")
    delete_vault_files(db_path, account)
    _audit(conn, "account_vault_forget", {"sources": len(sources), "counts": counts, "vault_file": has_file}, now)
    return {"ok": True, "label": label_for(account, mail_address), "counts": counts,
            "message": f"Forgot {label_for(account, mail_address)}: its messages, items and vault key are gone."}
