"""Tests for RAM-only passphrase vault lock, full SQLCipher encryption, drop-folder shredding, and 423 lock gate."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from secretary import compliance, secret_store
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.domain import TransactionRecord
from secretary.pipeline import finance
from secretary.store import account_vault, db as campus_db, finance_db, repo, vault_lock

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 23)
PASS = "correct-horse-battery-staple"
PASS2 = "new-stronger-passphrase-2026"
CSV_SAMPLE = (
    "Demo Bank\n"
    "Account Number: 123-456789-001\n"
    "Date,Description,Debit,Credit,Balance\n"
    "2026-12-01,SECRET CAFE CENTRAL,55.00,,9945.00\n"
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "secretary.db",
        finance_db_path=tmp_path / "finance.db",
        vault_drop_dir=tmp_path / "vault_drop",
        data_label="simulated",
    )


def _seed_all(tmp_path: Path, s: Settings) -> None:
    # Seed campus DB including FTS5 item_fts and trigram note_chunk_fts
    conn = campus_db.connect(s.db_path)
    conn.execute("INSERT INTO source(kind, name, status) VALUES ('outlook', 'sender:prof@example.edu', 'ok')")
    sid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO raw_item(source_id, external_id, title, body_text, fetched_at, received_at, hash, label) "
        "VALUES (?, 'm1', 'Confidential Lab', 'Secret thesis draft phrase XYZ123', ?, ?, 'h1', 'simulated')",
        (sid, NOW.isoformat(), NOW.isoformat()),
    )
    rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO item(raw_item_id, type, course, title, due_at, status, evidence_quote, created_at) "
        "VALUES (?, 'deadline', 'COMP1011', 'Confidential Assignment', '2026-12-30T23:59:00+08:00', 'active', 'due Dec 30', ?)",
        (rid, NOW.isoformat()),
    )
    conn.execute(
        "INSERT INTO note_chunk(path, heading, loc_start, loc_end, text) "
        "VALUES ('notes/secret.md', 'Midterm', 1, 1, 'Trigram search phrase QUARTZ99')"
    )
    conn.commit()
    conn.close()

    # Seed finance DB (SQLCipher + DPAPI field sealing)
    fconn = finance_db.connect(s.finance_db_path)
    finance_db.add_transactions(
        fconn,
        "sha1",
        [TransactionRecord(tx_date="2026-12-01", merchant="SECRET COFFEE SHOP", amount_hkd=42.0,
                           account_masked="****9001", evidence_quote="2026-12-01 SECRET COFFEE SHOP 42.00")],
    )
    finance_db.set_personal_detail(fconn, "hkid", "A123456(3)", now=NOW)
    fconn.close()

    # Seed secrets.json
    secret_store.save(s, "gmail_address", "student@example.com", now=NOW)

    # Seed one account vault
    av_path = account_vault.vault_path(s.db_path, "mail")
    av = account_vault.open_vault(av_path, create=True)
    av.execute("INSERT INTO body(raw_item_id, body_text, moved_at) VALUES (1, 'Vaulted email body SECRET99', ?)",
               (NOW.isoformat(),))
    av.commit()
    av.close()


def test_passphrase_setup_rejects_short_and_never_stores_passphrase(tmp_path: Path):
    s = _settings(tmp_path)
    _seed_all(tmp_path, s)
    with pytest.raises(vault_lock.VaultLockError):
        vault_lock.enable_passphrase(tmp_path, "123", db_path=s.db_path, finance_db_path=s.finance_db_path)
    assert not vault_lock.is_passphrase_mode(tmp_path)

    st = vault_lock.enable_passphrase(tmp_path, PASS, db_path=s.db_path, finance_db_path=s.finance_db_path,
                                      scope="full")
    assert st["passphrase_enabled"] is True
    assert st["locked"] is False
    assert st["scope"] == "full"
    assert st["auto_lock_minutes"] == 0
    assert st["campus_db_encrypted"] is True
    assert st["finance_db_encrypted"] is True
    assert st["dpapi_key_present"] is False

    # Passphrase must not appear anywhere on disk.
    for fname in ("vault.meta", "secrets.json", "secretary.db", "finance.db"):
        raw = (tmp_path / fname).read_bytes()
        assert PASS.encode("utf-8") not in raw
    vault_lock.lock(tmp_path)


def test_split_lock_pin_keeps_home_open_and_locks_vault_only(tmp_path: Path):
    s = _settings(tmp_path)
    _seed_all(tmp_path, s)
    st = vault_lock.enable_passphrase(tmp_path, "1234", db_path=s.db_path, finance_db_path=s.finance_db_path)
    assert st["scope"] == "vault"
    assert st["auto_lock_minutes"] == 0
    assert st["campus_db_encrypted"] is False
    assert st["finance_db_encrypted"] is True
    assert st["dpapi_key_present"] is False
    assert not finance_db.key_file_for(s.finance_db_path).exists()
    secrets_raw = (tmp_path / "secrets.json").read_text(encoding="utf-8")
    assert "vlock1:" in secrets_raw and "student@example.com" not in secrets_raw

    vault_lock.lock(tmp_path)
    app = create_dashboard_app(s.db_path, settings=s, llm=None)
    client = TestClient(app)
    headers = {"X-Secretary-Request": "1"}

    # Home and non-vault routes stay open without a PIN.
    assert client.get("/api/home").status_code == 200
    assert client.get("/api/vault/lock").json()["scope"] == "vault"
    assert client.get("/api/vault/lock").json()["locked"] is True

    # Vault endpoints return 423 Locked until unlocked with the PIN.
    assert client.get("/api/finance").status_code == 423
    assert client.get("/api/personal-details").status_code == 423

    ok = client.post("/api/vault/unlock", json={"passphrase": "1234"}, headers=headers)
    assert ok.status_code == 200 and ok.json()["locked"] is False
    assert client.get("/api/finance").status_code == 200
    assert client.get("/api/personal-details").status_code == 200
    vault_lock.lock(tmp_path)


def test_enable_encrypts_all_stores_shreds_dpapi_keys_and_preserves_fts5(tmp_path: Path):
    s = _settings(tmp_path)
    _seed_all(tmp_path, s)
    assert finance_db.key_file_for(s.finance_db_path).is_file()
    av_path = account_vault.vault_path(s.db_path, "mail")
    assert finance_db.key_file_for(av_path).is_file()

    vault_lock.enable_passphrase(tmp_path, PASS, db_path=s.db_path, finance_db_path=s.finance_db_path, scope="full")

    # DPAPI key files are gone.
    assert not finance_db.key_file_for(s.finance_db_path).exists()
    assert not finance_db.key_file_for(av_path).exists()

    # Raw bytes on disk are ciphertext (no SQLite header, no plaintext secrets).
    campus_bytes = s.db_path.read_bytes()
    assert not campus_bytes.startswith(b"SQLite format 3\x00")
    assert b"XYZ123" not in campus_bytes
    assert b"QUARTZ99" not in campus_bytes
    assert b"Confidential Assignment" not in campus_bytes

    secrets_raw = (tmp_path / "secrets.json").read_text(encoding="utf-8")
    assert "student@example.com" not in secrets_raw
    assert "dpapi1:" not in secrets_raw
    assert "vlock1:" in secrets_raw

    # Plain sqlite3 cannot open the encrypted campus DB.
    with pytest.raises(sqlite3.DatabaseError):
        c = sqlite3.connect(str(s.db_path))
        c.execute("SELECT * FROM item").fetchall()
        c.close()

    # While unlocked, FTS5 and trigram search + vault reads all work.
    conn = campus_db.connect(s.db_path)
    try:
        hits = conn.execute("SELECT title FROM item_fts WHERE item_fts MATCH 'Confidential'").fetchall()
        assert len(hits) == 1
        nhits = conn.execute("SELECT text FROM note_chunk_fts WHERE note_chunk_fts MATCH 'QUARTZ99'").fetchall()
        assert len(nhits) == 1
    finally:
        conn.close()

    fconn = finance_db.connect(s.finance_db_path)
    try:
        assert finance_db.list_transactions(fconn)[0].merchant == "SECRET COFFEE SHOP"
        assert finance_db.get_personal_details(fconn)["hkid"] == "A123456(3)"
    finally:
        fconn.close()

    assert secret_store.stored_value(s, "gmail_address") == "student@example.com"
    assert secret_store.describe(s, "gmail_address")["protection"] == "passphrase"

    av = account_vault.open_vault(av_path, create=False)
    try:
        row = av.execute("SELECT body_text FROM body WHERE raw_item_id = 1").fetchone()
        assert row["body_text"] == "Vaulted email body SECRET99"
    finally:
        av.close()

    # Locking zeros RAM key and blocks all reads.
    vault_lock.lock(tmp_path)
    assert vault_lock.is_locked(tmp_path) is True
    with pytest.raises(vault_lock.VaultLockedError):
        campus_db.connect(s.db_path)
    with pytest.raises(vault_lock.VaultLockedError):
        finance_db.connect(s.finance_db_path)
    with pytest.raises(vault_lock.VaultLockedError):
        secret_store.stored_value(s, "gmail_address")
    with pytest.raises(vault_lock.VaultLockedError):
        account_vault.open_vault(av_path, create=False)

    # Wrong passphrase fails and keeps locked.
    with pytest.raises(vault_lock.VaultLockError):
        vault_lock.unlock(tmp_path, "wrong-passphrase")
    assert vault_lock.is_locked(tmp_path) is True

    # Right passphrase unlocks again.
    vault_lock.unlock(tmp_path, PASS)
    assert vault_lock.is_locked(tmp_path) is False
    assert secret_store.stored_value(s, "gmail_address") == "student@example.com"
    vault_lock.lock(tmp_path)


def test_idle_auto_lock_triggers_after_timeout(tmp_path: Path):
    s = _settings(tmp_path)
    _seed_all(tmp_path, s)
    vault_lock.enable_passphrase(tmp_path, PASS, db_path=s.db_path, finance_db_path=s.finance_db_path,
                                 auto_lock_minutes=1)
    assert vault_lock.check_idle_lock(tmp_path, now_mono=10**9) is True
    assert vault_lock.is_locked(tmp_path) is True


def test_change_and_disable_passphrase(tmp_path: Path):
    s = _settings(tmp_path)
    _seed_all(tmp_path, s)
    vault_lock.enable_passphrase(tmp_path, PASS, db_path=s.db_path, finance_db_path=s.finance_db_path, scope="full")

    with pytest.raises(vault_lock.VaultLockError):
        vault_lock.change_passphrase(tmp_path, "wrong-old", PASS2, db_path=s.db_path,
                                     finance_db_path=s.finance_db_path)

    vault_lock.change_passphrase(tmp_path, PASS, PASS2, db_path=s.db_path, finance_db_path=s.finance_db_path)
    vault_lock.lock(tmp_path)

    with pytest.raises(vault_lock.VaultLockError):
        vault_lock.unlock(tmp_path, PASS)
    vault_lock.unlock(tmp_path, PASS2)
    assert secret_store.stored_value(s, "gmail_address") == "student@example.com"

    st = vault_lock.disable_passphrase(tmp_path, PASS2, db_path=s.db_path, finance_db_path=s.finance_db_path)
    assert st["passphrase_enabled"] is False
    assert st["campus_db_encrypted"] is False
    assert finance_db.key_file_for(s.finance_db_path).is_file()
    conn = campus_db.connect(s.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM item").fetchone()[0] == 1
    finally:
        conn.close()


def test_dashboard_423_locked_gate_and_unlock_flow(tmp_path: Path):
    s = _settings(tmp_path)
    _seed_all(tmp_path, s)
    vault_lock.enable_passphrase(tmp_path, PASS, db_path=s.db_path, finance_db_path=s.finance_db_path, scope="full")
    vault_lock.lock(tmp_path)

    app = create_dashboard_app(s.db_path, settings=s, llm=None)
    client = TestClient(app)
    headers = {"X-Secretary-Request": "1"}

    # Open routes work while locked.
    assert client.get("/health").status_code == 200
    assert client.get("/").status_code == 200
    lst = client.get("/api/vault/lock")
    assert lst.status_code == 200 and lst.json()["locked"] is True

    # Data & chat routes fail closed with 423 Locked.
    assert client.get("/api/home").status_code == 423
    assert client.get("/api/finance").status_code == 423
    assert client.post("/api/ag-ui", json={"messages": [{"role": "user", "content": "hi"}]}, headers=headers).status_code == 423

    # Wrong passphrase refused with 403.
    bad = client.post("/api/vault/unlock", json={"passphrase": "nope"}, headers=headers)
    assert bad.status_code == 403
    assert client.get("/api/home").status_code == 423

    # Right passphrase unlocks and opens routes.
    ok = client.post("/api/vault/unlock", json={"passphrase": PASS}, headers=headers)
    assert ok.status_code == 200 and ok.json()["locked"] is False
    assert client.get("/api/home").status_code == 200

    # Manual lock re-engages 423.
    relock = client.post("/api/vault/lock", json={}, headers=headers)
    assert relock.status_code == 200 and relock.json()["locked"] is True
    assert client.get("/api/home").status_code == 423


def test_vault_drop_auto_shreds_after_ingest(tmp_path: Path):
    drop = tmp_path / "vault_drop"
    drop.mkdir()
    stmt = drop / "bank.csv"
    stmt.write_text(CSV_SAMPLE, encoding="utf-8")
    keep_other = drop / "notes.txt"
    keep_other.write_text("unrelated file", encoding="utf-8")

    fconn = finance_db.connect(tmp_path / "finance.db")
    try:
        res = finance.scan_vault(fconn, drop_dir=drop, today=TODAY, now=NOW, shred=True)
        assert res["files"] == 1 and res["tx"] == 1 and res["shredded"] == 1
        assert not stmt.exists()
        assert keep_other.exists()
        assert finance_db.list_transactions(fconn)[0].merchant == "SECRET CAFE CENTRAL"

        # shred=False keeps the raw file.
        stmt2 = drop / "bank2.csv"
        stmt2.write_text(CSV_SAMPLE.replace("55.00", "66.00"), encoding="utf-8")
        res2 = finance.scan_vault(fconn, drop_dir=drop, today=TODAY, now=NOW, shred=False)
        assert res2["files"] == 1 and res2["shredded"] == 0
        assert stmt2.exists()
    finally:
        fconn.close()


def test_compliance_and_decommission_wipe_support_passphrase_lock(tmp_path: Path):
    s = _settings(tmp_path)
    _seed_all(tmp_path, s)
    vault_lock.enable_passphrase(tmp_path, PASS, db_path=s.db_path, finance_db_path=s.finance_db_path, scope="full")

    conn = campus_db.connect(s.db_path)
    try:
        rep = compliance.build_compliance_report(conn, s, now=NOW)
    finally:
        conn.close()
    vault_check = next(c for c in rep["checks"] if c["id"] == "DPP4-VAULT")
    assert vault_check["passed"] is True
    assert "key_protection=passphrase" in vault_check["evidence"]
    assert "campus_db_encrypted=True" in vault_check["evidence"]

    receipt = compliance.decommission_wipe([s.db_path, s.finance_db_path], now=NOW)
    assert str(vault_lock.meta_path(tmp_path)) in receipt["wiped_files"]
    assert not vault_lock.meta_path(tmp_path).exists()
    assert vault_lock.is_locked(tmp_path) is False
