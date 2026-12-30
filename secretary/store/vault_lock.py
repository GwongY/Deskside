"""Passphrase-locked encryption with RAM-only key material.

When passphrase lock is enabled for a data directory:
- The master key is derived from the owner's memorized passphrase via scrypt and held ONLY in a
  mutable bytearray in process memory while unlocked. It is never written to disk, never sealed with
  Windows DPAPI, never logged, and zeroed in place on lock or process exit.
- Domain-separated subkeys (HMAC-SHA256) encrypt:
    - secretary.db (whole-file SQLCipher AES-256)
    - finance.db (whole-file SQLCipher AES-256, with DPAPI key file shredded)
    - accounts/*.db (whole-file SQLCipher AES-256, with per-account key files shredded)
    - secrets.json, finance.db evidence quotes, and personal_detail values (AES-256-GCM, vlock1:)
- data/vault.meta stores only non-secret KDF parameters, salt, verifier ciphertext, and auto-lock
  timeout. Losing the passphrase makes the encrypted data unrecoverable by design.
"""
from __future__ import annotations

import atexit
import base64
import hashlib
import hmac
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from secretary.procutil import NO_WINDOW

try:
    from sqlcipher3 import dbapi2 as _sqlcipher  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - optional `vault` extra
    _sqlcipher = None

META_FILENAME = "vault.meta"
VLOCK_PREFIX = "vlock1:"
MIN_PASSPHRASE_LEN = 4
DEFAULT_AUTO_LOCK_MINUTES = 0
VALID_SCOPES = ("vault", "full")
_SCRYPT_N = 32768
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_MAXMEM = 64 * 1024 * 1024
_VERIFY_PLAINTEXT = b"campus-secretary-vault-lock-v1"
_SQLITE_PLAIN_HEADER = b"SQLite format 3\x00"
_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
_SHRED_CHUNK = 1024 * 1024
_FTS_TABLES = ("item_fts", "note_fts", "note_chunk_fts")
_BACKOFF_SCHEDULE = (2.0, 5.0, 15.0, 30.0)


class VaultLockedError(RuntimeError):
    """Raised when attempting to access passphrase-protected data while locked."""


class VaultLockError(ValueError):
    """Fixed owner-facing error for vault-lock operations. Never echoes a passphrase."""


@dataclass
class _UnlockedState:
    key: bytearray
    unlocked_at: float
    last_activity: float
    auto_lock_minutes: int


_LOCK = threading.RLock()
_UNLOCKED: dict[Path, _UnlockedState] = {}
_FAILS: dict[Path, tuple[int, float]] = {}


def _norm_dir(data_dir: Path | str) -> Path:
    return Path(data_dir).resolve()


def meta_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / META_FILENAME


def sqlcipher_installed() -> bool:
    return _sqlcipher is not None


def _is_plaintext_sqlite(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < 16:
        return False
    with path.open("rb") as f:
        return f.read(16) == _SQLITE_PLAIN_HEADER


def _is_encrypted_sqlite(path: Path) -> bool:
    return path.is_file() and path.stat().st_size >= 16 and not _is_plaintext_sqlite(path)


def _zero_bytearray(buf: bytearray) -> None:
    for i in range(len(buf)):
        buf[i] = 0


def _derive_master(passphrase: str, salt: bytes, *, n: int | None = None, r: int = _SCRYPT_R,
                   p: int = _SCRYPT_P) -> bytes:
    if n is None:
        n = _SCRYPT_N
    return hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=_SCRYPT_MAXMEM,
        dklen=32,
    )


def _subkey(master_key: bytes | bytearray, domain: bytes) -> bytes:
    return hmac.new(bytes(master_key), domain, hashlib.sha256).digest()


def _make_verifier(master_key: bytes, salt: bytes) -> tuple[bytes, bytes]:
    nonce = os.urandom(12)
    ct = AESGCM(_subkey(master_key, b"verify:v1")).encrypt(nonce, _VERIFY_PLAINTEXT, salt)
    return nonce, ct


def _check_verifier(master_key: bytes, meta: dict[str, Any]) -> bool:
    try:
        salt = base64.b64decode(meta["salt_b64"])
        nonce = base64.b64decode(meta["check_nonce_b64"])
        ct = base64.b64decode(meta["check_ct_b64"])
        pt = AESGCM(_subkey(master_key, b"verify:v1")).decrypt(nonce, ct, salt)
        return hmac.compare_digest(pt, _VERIFY_PLAINTEXT)
    except (KeyError, ValueError, InvalidTag):
        return False


def _build_meta(master_key: bytes, salt: bytes, *, auto_lock_minutes: int, acl_hardened: bool = False,
                created_at: str | None = None, scope: str = "vault") -> dict[str, Any]:
    nonce, ct = _make_verifier(master_key, salt)
    return {
        "version": 1,
        "mode": "passphrase",
        "scope": scope if scope in VALID_SCOPES else "vault",
        "kdf": "scrypt",
        "n": _SCRYPT_N,
        "r": _SCRYPT_R,
        "p": _SCRYPT_P,
        "salt_b64": base64.b64encode(salt).decode("ascii"),
        "check_nonce_b64": base64.b64encode(nonce).decode("ascii"),
        "check_ct_b64": base64.b64encode(ct).decode("ascii"),
        "auto_lock_minutes": int(auto_lock_minutes),
        "created_at": created_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "acl_hardened": bool(acl_hardened),
    }


def _write_meta(data_dir: Path, meta: dict[str, Any]) -> None:
    path = meta_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".meta.tmp")
    tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def read_meta(data_dir: Path | str) -> dict[str, Any] | None:
    path = meta_path(data_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and data.get("mode") == "passphrase" else None
    except (OSError, ValueError):
        return None


def is_passphrase_mode(data_dir: Path | str) -> bool:
    return meta_path(data_dir).is_file()


def lock_scope(data_dir: Path | str) -> str:
    """Return 'vault' (split-lock) or 'full'. Legacy vault.meta without 'scope' defaults to 'full'."""
    meta = read_meta(data_dir)
    if meta is None:
        return "vault"
    sc = str(meta.get("scope") or "full")
    return sc if sc in VALID_SCOPES else "full"


def is_campus_locked(data_dir: Path | str) -> bool:
    """True only when full-app lock is enabled and locked."""
    return is_locked(data_dir) and lock_scope(data_dir) == "full"


def _store_unlocked(data_dir: Path | str, master_key: bytes, auto_lock_minutes: int) -> None:
    norm = _norm_dir(data_dir)
    now_m = time.monotonic()
    with _LOCK:
        old = _UNLOCKED.pop(norm, None)
        if old is not None:
            _zero_bytearray(old.key)
        _UNLOCKED[norm] = _UnlockedState(
            key=bytearray(master_key),
            unlocked_at=now_m,
            last_activity=now_m,
            auto_lock_minutes=int(auto_lock_minutes),
        )


def lock(data_dir: Path | str) -> None:
    norm = _norm_dir(data_dir)
    with _LOCK:
        state = _UNLOCKED.pop(norm, None)
        if state is not None:
            _zero_bytearray(state.key)


def lock_all() -> None:
    with _LOCK:
        keys = list(_UNLOCKED.keys())
        for k in keys:
            state = _UNLOCKED.pop(k, None)
            if state is not None:
                _zero_bytearray(state.key)


atexit.register(lock_all)


def check_idle_lock(data_dir: Path | str, *, now_mono: float | None = None) -> bool:
    norm = _norm_dir(data_dir)
    now_m = time.monotonic() if now_mono is None else now_mono
    with _LOCK:
        state = _UNLOCKED.get(norm)
        if state is None or state.auto_lock_minutes <= 0:
            return False
        if (now_m - state.last_activity) >= state.auto_lock_minutes * 60:
            _zero_bytearray(state.key)
            _UNLOCKED.pop(norm, None)
            return True
    return False


def touch(data_dir: Path | str) -> None:
    norm = _norm_dir(data_dir)
    with _LOCK:
        state = _UNLOCKED.get(norm)
        if state is not None:
            state.last_activity = time.monotonic()


def is_locked(data_dir: Path | str) -> bool:
    if not is_passphrase_mode(data_dir):
        return False
    check_idle_lock(data_dir)
    with _LOCK:
        return _norm_dir(data_dir) not in _UNLOCKED


def _require_master_key(data_dir: Path | str) -> bytes:
    if not is_passphrase_mode(data_dir):
        raise VaultLockedError("Passphrase lock is not enabled for this data folder.")
    check_idle_lock(data_dir)
    norm = _norm_dir(data_dir)
    with _LOCK:
        state = _UNLOCKED.get(norm)
        if state is None:
            raise VaultLockedError("Vault is locked. Enter your passphrase to unlock.")
        return bytes(state.key)


def campus_db_key(data_dir: Path | str) -> str:
    return _subkey(_require_master_key(data_dir), b"campus-db:v1").hex()


def finance_db_key(data_dir: Path | str) -> str:
    return _subkey(_require_master_key(data_dir), b"finance-db:v1").hex()


def secrets_key(data_dir: Path | str) -> bytes:
    return _subkey(_require_master_key(data_dir), b"secrets:v1")


def account_db_key(data_dir: Path | str, account: str) -> str:
    return _subkey(_require_master_key(data_dir), f"account-db:v1:{account}".encode("utf-8")).hex()


def require_campus_db_key(data_dir: Path | str) -> str:
    return campus_db_key(data_dir)


def require_finance_db_key(data_dir: Path | str) -> str:
    return finance_db_key(data_dir)


def require_account_db_key(data_dir: Path | str, account: str) -> str:
    return account_db_key(data_dir, account)


# --- field-level AES-256-GCM sealing ------------------------------------------------------------

def _seal_with_key(key: bytes, plaintext: str) -> str:
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return VLOCK_PREFIX + base64.b64encode(nonce + ct).decode("ascii")


def _unseal_with_key(key: bytes, stored: str) -> str:
    raw = base64.b64decode(stored[len(VLOCK_PREFIX):])
    if len(raw) < 13:
        raise VaultLockError("Encrypted field is corrupted.")
    nonce, ct = raw[:12], raw[12:]
    try:
        return AESGCM(key).decrypt(nonce, ct, None).decode("utf-8")
    except InvalidTag as exc:
        raise VaultLockError("Encrypted field could not be verified.") from exc


def seal_text(data_dir: Path | str, plaintext: str) -> str:
    return _seal_with_key(secrets_key(data_dir), plaintext)


def unseal_text(data_dir: Path | str, stored: str) -> str:
    if not stored.startswith(VLOCK_PREFIX):
        return stored
    return _unseal_with_key(secrets_key(data_dir), stored)


# --- secure shred & SQLCipher migrations --------------------------------------------------------

def secure_shred(path: Path) -> bool:
    """Best-effort overwrite with random bytes then zeros, fsync, and unlink."""
    if not path.is_file():
        return False
    size = path.stat().st_size
    try:
        with path.open("r+b") as f:
            for fill_random in (True, False):
                f.seek(0)
                written = 0
                while written < size:
                    n = min(_SHRED_CHUNK, size - written)
                    f.write(os.urandom(n) if fill_random else b"\x00" * n)
                    written += n
                f.flush()
                os.fsync(f.fileno())
    except OSError:
        # Still remove the file even if in-place overwrite is denied on a strange volume.
        pass
    path.unlink(missing_ok=True)
    return True


def shred_sqlite_sidecars(db_path: Path) -> None:
    for suffix in _SQLITE_SIDECARS:
        sidecar = db_path.with_name(db_path.name + suffix)
        if sidecar.is_file():
            secure_shred(sidecar)


def _sql_quote(text: str) -> str:
    return text.replace("'", "''")


def _rebuild_fts_if_present(conn: Any) -> None:
    existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for name in _FTS_TABLES:
        if name in existing:
            conn.execute(f"INSERT INTO {name}({name}) VALUES ('rebuild')")


def _checkpoint_plain_wal(db_path: Path) -> None:
    plain = sqlite3.connect(str(db_path), timeout=30)
    try:
        plain.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        plain.commit()
    except sqlite3.Error:
        pass
    finally:
        plain.close()


def _migrate_plain_to_sqlcipher(db_path: Path, key_hex: str) -> None:
    if _sqlcipher is None:
        raise VaultLockError("SQLCipher is not installed, so whole-file encryption is unavailable.")
    _checkpoint_plain_wal(db_path)
    tmp = db_path.with_name(db_path.name + ".enc.tmp")
    tmp.unlink(missing_ok=True)
    conn = _sqlcipher.connect(str(db_path), timeout=30)
    try:
        conn.execute(f"ATTACH DATABASE '{_sql_quote(str(tmp))}' AS encrypted KEY \"x'{key_hex}'\"")
        conn.execute("SELECT sqlcipher_export('encrypted')")
        conn.execute("DETACH DATABASE encrypted")
    finally:
        conn.close()
    verify = _sqlcipher.connect(str(tmp), timeout=30)
    try:
        verify.execute(f"PRAGMA key = \"x'{key_hex}'\"")
        verify.execute("SELECT count(*) FROM sqlite_master").fetchone()
        _rebuild_fts_if_present(verify)
        verify.commit()
    finally:
        verify.close()
    os.replace(tmp, db_path)
    shred_sqlite_sidecars(db_path)


def _rekey_sqlcipher(db_path: Path, old_key_hex: str, new_key_hex: str) -> None:
    if _sqlcipher is None:
        raise VaultLockError("SQLCipher is not installed.")
    conn = _sqlcipher.connect(str(db_path), timeout=30)
    try:
        conn.execute(f"PRAGMA key = \"x'{old_key_hex}'\"")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:  # noqa: BLE001
            pass
        conn.execute(f"PRAGMA rekey = \"x'{new_key_hex}'\"")
        conn.commit()
    finally:
        conn.close()
    verify = _sqlcipher.connect(str(db_path), timeout=30)
    try:
        verify.execute(f"PRAGMA key = \"x'{new_key_hex}'\"")
        verify.execute("SELECT count(*) FROM sqlite_master").fetchone()
    finally:
        verify.close()


def _migrate_sqlcipher_to_plain(db_path: Path, key_hex: str) -> None:
    if _sqlcipher is None:
        raise VaultLockError("SQLCipher is not installed.")
    tmp = db_path.with_name(db_path.name + ".plain.tmp")
    tmp.unlink(missing_ok=True)
    conn = _sqlcipher.connect(str(db_path), timeout=30)
    try:
        conn.execute(f"PRAGMA key = \"x'{key_hex}'\"")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:  # noqa: BLE001
            pass
        conn.execute(f"ATTACH DATABASE '{_sql_quote(str(tmp))}' AS plaintext KEY ''")
        conn.execute("SELECT sqlcipher_export('plaintext')")
        conn.execute("DETACH DATABASE plaintext")
    finally:
        conn.close()
    verify = sqlite3.connect(str(tmp), timeout=30)
    try:
        verify.execute("SELECT count(*) FROM sqlite_master").fetchone()
        _rebuild_fts_if_present(verify)
        verify.commit()
    finally:
        verify.close()
    os.replace(tmp, db_path)
    shred_sqlite_sidecars(db_path)


# --- Windows ACL hardening ----------------------------------------------------------------------

def harden_data_dir(data_dir: Path) -> bool:
    """Restrict the data folder to the current Windows user account (best-effort defense in depth)."""
    if sys.platform != "win32":
        return False
    user = os.environ.get("USERNAME", "").strip()
    if not user:
        return False
    domain = os.environ.get("USERDOMAIN", "").strip()
    principal = f"{domain}\\{user}" if domain else user
    try:
        res = subprocess.run(
            ["icacls", str(data_dir), "/inheritance:r", "/grant:r", f"{principal}:(OI)(CI)F"],
            capture_output=True,
            text=True,
            timeout=15,
            **NO_WINDOW,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# --- finance.db & secrets.json field re-sealing -------------------------------------------------

_FINANCE_SEALED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("transactions", "id", "evidence_quote"),
    ("bills", "id", "evidence_quote"),
    ("anomalies", "id", "evidence_quote"),
    ("personal_detail", "key", "value"),
)


def _reseal_finance_fields(finance_db_path: Path, key_hex: str, *, unseal_fn, seal_fn) -> None:
    conn = _sqlcipher.connect(str(finance_db_path), timeout=30)
    try:
        conn.execute(f"PRAGMA key = \"x'{key_hex}'\"")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table, pk, col in _FINANCE_SEALED_COLUMNS:
            if table not in tables:
                continue
            rows = conn.execute(f"SELECT {pk}, {col} FROM {table}").fetchall()
            updates = [(seal_fn(unseal_fn(str(val))), row_pk) for row_pk, val in rows if val is not None]
            if updates:
                conn.executemany(f"UPDATE {table} SET {col} = ? WHERE {pk} = ?", updates)
        conn.commit()
    finally:
        conn.close()


def _reseal_secrets_file(data_dir: Path, *, unseal_fn, seal_fn) -> None:
    sfile = data_dir / "secrets.json"
    if not sfile.is_file():
        return
    try:
        data = json.loads(sfile.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    changed = False
    for name, entry in data.items():
        if isinstance(entry, dict) and entry.get("value"):
            entry["value"] = seal_fn(unseal_fn(str(entry["value"])))
            changed = True
    if changed:
        tmp = sfile.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, sfile)


def _validate_passphrase(passphrase: str) -> None:
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE_LEN:
        raise VaultLockError(f"PIN or passphrase must be at least {MIN_PASSPHRASE_LEN} characters long.")


def _validate_auto_lock(minutes: int) -> int:
    m = int(minutes)
    if m < 0 or m > 1440:
        raise VaultLockError("Auto-lock timeout must be between 0 and 1440 minutes.")
    return m


# --- public status & lifecycle ------------------------------------------------------------------

def status(
    data_dir: Path | str,
    *,
    db_path: Path | None = None,
    finance_db_path: Path | None = None,
) -> dict[str, Any]:
    ddir = Path(data_dir)
    meta = read_meta(ddir)
    enabled = meta is not None
    locked = is_locked(ddir) if enabled else False
    campus_p = Path(db_path) if db_path is not None else ddir / "secretary.db"
    fin_p = Path(finance_db_path) if finance_db_path is not None else ddir / "finance.db"
    fin_key = fin_p.with_suffix(".key")
    return {
        "passphrase_enabled": enabled,
        "locked": locked,
        "scope": lock_scope(ddir) if enabled else "vault",
        "auto_lock_minutes": int(meta.get("auto_lock_minutes", DEFAULT_AUTO_LOCK_MINUTES)) if meta else DEFAULT_AUTO_LOCK_MINUTES,
        "campus_db_encrypted": _is_encrypted_sqlite(campus_p),
        "finance_db_encrypted": _is_encrypted_sqlite(fin_p),
        "sqlcipher_installed": sqlcipher_installed(),
        "acl_hardened": bool(meta.get("acl_hardened")) if meta else False,
        "dpapi_key_present": fin_key.is_file(),
    }


def _verify_passphrase(data_dir: Path | str, passphrase: str) -> tuple[bytes, dict[str, Any]]:
    meta = read_meta(data_dir)
    if meta is None:
        raise VaultLockError("PIN lock is not enabled.")
    norm = _norm_dir(data_dir)
    now_m = time.monotonic()
    with _LOCK:
        fails, until = _FAILS.get(norm, (0, 0.0))
        if now_m < until:
            wait_s = max(1, int(until - now_m + 0.999))
            raise VaultLockError(f"Too many incorrect attempts. Try again in {wait_s} seconds.")
    try:
        salt = base64.b64decode(meta["salt_b64"])
        n = int(meta.get("n", _SCRYPT_N))
        r = int(meta.get("r", _SCRYPT_R))
        p = int(meta.get("p", _SCRYPT_P))
    except (KeyError, ValueError) as exc:
        raise VaultLockError("Vault metadata is invalid.") from exc
    master = _derive_master(passphrase, salt, n=n, r=r, p=p)
    if not _check_verifier(master, meta):
        with _LOCK:
            fails = _FAILS.get(norm, (0, 0.0))[0] + 1
            if fails >= 3:
                delay = _BACKOFF_SCHEDULE[min(fails - 3, len(_BACKOFF_SCHEDULE) - 1)]
                _FAILS[norm] = (fails, time.monotonic() + delay)
            else:
                _FAILS[norm] = (fails, 0.0)
        raise VaultLockError("Incorrect PIN or passphrase.")
    with _LOCK:
        _FAILS.pop(norm, None)
    return master, meta


def unlock(
    data_dir: Path | str,
    passphrase: str,
    *,
    db_path: Path | None = None,
    finance_db_path: Path | None = None,
) -> dict[str, Any]:
    ddir = Path(data_dir)
    master, meta = _verify_passphrase(ddir, passphrase)
    _store_unlocked(ddir, master, int(meta.get("auto_lock_minutes", DEFAULT_AUTO_LOCK_MINUTES)))
    return status(ddir, db_path=db_path, finance_db_path=finance_db_path)


def enable_passphrase(
    data_dir: Path | str,
    passphrase: str,
    *,
    db_path: Path,
    finance_db_path: Path,
    auto_lock_minutes: int = DEFAULT_AUTO_LOCK_MINUTES,
    scope: str = "vault",
) -> dict[str, Any]:
    from secretary.store import finance_db

    ddir = Path(data_dir)
    ddir.mkdir(parents=True, exist_ok=True)
    _validate_passphrase(passphrase)
    auto_lock = _validate_auto_lock(auto_lock_minutes)
    if scope not in VALID_SCOPES:
        raise VaultLockError("Lock scope must be 'vault' or 'full'.")
    if _sqlcipher is None:
        raise VaultLockError("SQLCipher is not installed, so PIN lock cannot encrypt your databases.")
    if is_passphrase_mode(ddir):
        raise VaultLockError("PIN lock is already enabled.")

    salt = os.urandom(16)
    master = _derive_master(passphrase, salt)
    new_campus_key = _subkey(master, b"campus-db:v1").hex()
    new_fin_key = _subkey(master, b"finance-db:v1").hex()
    new_sec_key = _subkey(master, b"secrets:v1")

    # Read old device-bound keys before anything is deleted.
    old_fin_key: str | None = None
    if finance_db_path.is_file() and _is_encrypted_sqlite(finance_db_path):
        old_fin_key = finance_db._load_or_create_key(finance_db_path)

    acct_dir = ddir / "accounts"
    acct_old_keys: dict[Path, str | None] = {}
    if scope == "full" and acct_dir.is_dir():
        for adb in sorted(acct_dir.glob("*.db")):
            if _is_encrypted_sqlite(adb):
                kfile = finance_db.key_file_for(adb)
                if kfile.is_file():
                    acct_old_keys[adb] = finance_db.unseal(kfile.read_text(encoding="utf-8").strip()).strip()
                else:
                    raise VaultLockError(f"Missing key file for account vault {adb.name}.")
            else:
                acct_old_keys[adb] = None

    # 1. Encrypt campus database (secretary.db) only in full-app lock mode.
    if scope == "full" and db_path.is_file() and _is_plaintext_sqlite(db_path):
        _migrate_plain_to_sqlcipher(db_path, new_campus_key)

    # 2. Migrate finance.db to PIN-derived SQLCipher + AES-GCM field sealing, then shred finance.key.
    if finance_db_path.is_file():
        if old_fin_key is not None:
            _rekey_sqlcipher(finance_db_path, old_fin_key, new_fin_key)
        else:
            _migrate_plain_to_sqlcipher(finance_db_path, new_fin_key)
        _reseal_finance_fields(
            finance_db_path,
            new_fin_key,
            unseal_fn=lambda s: finance_db.unseal(s),
            seal_fn=lambda s: _seal_with_key(new_sec_key, s),
        )
    fin_key_file = finance_db.key_file_for(finance_db_path)
    if fin_key_file.is_file():
        secure_shred(fin_key_file)
    finance_db.delete_keychain_key(finance_db_path)

    # 3. Re-seal secrets.json with AES-256-GCM under the new master key.
    _reseal_secrets_file(
        ddir,
        unseal_fn=lambda s: finance_db.unseal(s),
        seal_fn=lambda s: _seal_with_key(new_sec_key, s),
    )

    # 4. Migrate any per-account vaults and shred their .key files (full-app mode only).
    for adb, old_k in acct_old_keys.items():
        new_ak = _subkey(master, f"account-db:v1:{adb.stem}".encode("utf-8")).hex()
        if old_k is not None:
            _rekey_sqlcipher(adb, old_k, new_ak)
        else:
            _migrate_plain_to_sqlcipher(adb, new_ak)
        kfile = finance_db.key_file_for(adb)
        if kfile.is_file():
            secure_shred(kfile)

    # 5. Best-effort Windows ACL hardening, write metadata, keep unlocked in RAM.
    acl_ok = harden_data_dir(ddir)
    meta = _build_meta(master, salt, auto_lock_minutes=auto_lock, acl_hardened=acl_ok, scope=scope)
    _write_meta(ddir, meta)
    _store_unlocked(ddir, master, auto_lock)
    return status(ddir, db_path=db_path, finance_db_path=finance_db_path)


def change_passphrase(
    data_dir: Path | str,
    old_passphrase: str,
    new_passphrase: str,
    *,
    db_path: Path,
    finance_db_path: Path,
    auto_lock_minutes: int | None = None,
) -> dict[str, Any]:
    ddir = Path(data_dir)
    old_master, meta = _verify_passphrase(ddir, old_passphrase)
    _validate_passphrase(new_passphrase)
    auto_lock = _validate_auto_lock(
        meta.get("auto_lock_minutes", DEFAULT_AUTO_LOCK_MINUTES) if auto_lock_minutes is None else auto_lock_minutes
    )

    old_campus_key = _subkey(old_master, b"campus-db:v1").hex()
    old_fin_key = _subkey(old_master, b"finance-db:v1").hex()
    old_sec_key = _subkey(old_master, b"secrets:v1")

    new_salt = os.urandom(16)
    new_master = _derive_master(new_passphrase, new_salt)
    new_campus_key = _subkey(new_master, b"campus-db:v1").hex()
    new_fin_key = _subkey(new_master, b"finance-db:v1").hex()
    new_sec_key = _subkey(new_master, b"secrets:v1")

    cur_scope = str(meta.get("scope") or "full")
    if cur_scope == "full" and db_path.is_file() and _is_encrypted_sqlite(db_path):
        _rekey_sqlcipher(db_path, old_campus_key, new_campus_key)

    if finance_db_path.is_file() and _is_encrypted_sqlite(finance_db_path):
        _rekey_sqlcipher(finance_db_path, old_fin_key, new_fin_key)
        _reseal_finance_fields(
            finance_db_path,
            new_fin_key,
            unseal_fn=lambda s: _unseal_with_key(old_sec_key, s) if s.startswith(VLOCK_PREFIX) else s,
            seal_fn=lambda s: _seal_with_key(new_sec_key, s),
        )

    _reseal_secrets_file(
        ddir,
        unseal_fn=lambda s: _unseal_with_key(old_sec_key, s) if s.startswith(VLOCK_PREFIX) else s,
        seal_fn=lambda s: _seal_with_key(new_sec_key, s),
    )

    acct_dir = ddir / "accounts"
    if cur_scope == "full" and acct_dir.is_dir():
        for adb in sorted(acct_dir.glob("*.db")):
            if _is_encrypted_sqlite(adb):
                old_ak = _subkey(old_master, f"account-db:v1:{adb.stem}".encode("utf-8")).hex()
                new_ak = _subkey(new_master, f"account-db:v1:{adb.stem}".encode("utf-8")).hex()
                _rekey_sqlcipher(adb, old_ak, new_ak)

    new_meta = _build_meta(
        new_master,
        new_salt,
        auto_lock_minutes=auto_lock,
        acl_hardened=bool(meta.get("acl_hardened")),
        created_at=meta.get("created_at"),
        scope=cur_scope,
    )
    _write_meta(ddir, new_meta)
    _store_unlocked(ddir, new_master, auto_lock)
    return status(ddir, db_path=db_path, finance_db_path=finance_db_path)


def disable_passphrase(
    data_dir: Path | str,
    passphrase: str,
    *,
    db_path: Path,
    finance_db_path: Path,
) -> dict[str, Any]:
    from secretary.store import finance_db

    ddir = Path(data_dir)
    master, _meta = _verify_passphrase(ddir, passphrase)
    cur_scope = str(_meta.get("scope") or "full")
    old_campus_key = _subkey(master, b"campus-db:v1").hex()
    old_fin_key = _subkey(master, b"finance-db:v1").hex()
    old_sec_key = _subkey(master, b"secrets:v1")

    def _unseal_old(s: str) -> str:
        return _unseal_with_key(old_sec_key, s) if s.startswith(VLOCK_PREFIX) else s

    if cur_scope == "full" and db_path.is_file() and _is_encrypted_sqlite(db_path):
        _migrate_sqlcipher_to_plain(db_path, old_campus_key)

    if finance_db_path.is_file() and _is_encrypted_sqlite(finance_db_path):
        # Create a fresh device-bound key (DPAPI / Keychain / plain_file) for finance.db.
        import secrets as _secrets

        new_fin_key = _secrets.token_hex(32)
        kfile = finance_db.key_file_for(finance_db_path)
        kfile.parent.mkdir(parents=True, exist_ok=True)
        kfile.write_text(
            finance_db._KEYCHAIN_MARKER if finance_db._keychain_save(finance_db_path, new_fin_key)
            else finance_db.seal(new_fin_key),
            encoding="utf-8",
        )
        try:
            os.chmod(kfile, 0o600)
        except OSError:
            pass
        _rekey_sqlcipher(finance_db_path, old_fin_key, new_fin_key)
        _reseal_finance_fields(
            finance_db_path,
            new_fin_key,
            unseal_fn=_unseal_old,
            seal_fn=lambda s: finance_db.seal(s),
        )

    _reseal_secrets_file(
        ddir,
        unseal_fn=_unseal_old,
        seal_fn=lambda s: finance_db.seal(s),
    )

    acct_dir = ddir / "accounts"
    if cur_scope == "full" and acct_dir.is_dir():
        import secrets as _secrets

        for adb in sorted(acct_dir.glob("*.db")):
            if _is_encrypted_sqlite(adb):
                old_ak = _subkey(master, f"account-db:v1:{adb.stem}".encode("utf-8")).hex()
                new_ak = _secrets.token_hex(32)
                kfile = finance_db.key_file_for(adb)
                kfile.write_text(finance_db.seal(new_ak), encoding="utf-8")
                try:
                    os.chmod(kfile, 0o600)
                except OSError:
                    pass
                _rekey_sqlcipher(adb, old_ak, new_ak)

    secure_shred(meta_path(ddir))
    lock(ddir)
    return status(ddir, db_path=db_path, finance_db_path=finance_db_path)
