"""Delete everything also removes what lies beside the databases: Discord pairing, pasted secrets, mail vaults."""
from __future__ import annotations

from datetime import datetime, timezone

from secretary import mydata, secret_store
from secretary.bot.pairing import PairingStore, decide
from secretary.config import Settings
from secretary.store import account_vault
from secretary.store.db import connect

NOW = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)


def test_wipe_removes_pairing_secrets_and_mail_vaults(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", data_label="simulated")
    store = PairingStore.for_settings(s)
    code = store.request_code(77, "friend", now=NOW)
    assert store.approve(code, now=NOW).user_id == 77
    assert store.request_code(78, "waiting", now=NOW)
    conn = connect(s.db_path)
    backup = account_vault.backup_main(conn, s.db_path, NOW)
    conn.close()
    vault = account_vault.vault_path(s.db_path, "student-example")
    account_vault.open_vault(vault).close()
    secrets_file = tmp_path / secret_store.FILE_NAME
    secrets_file.write_text("{}", encoding="utf-8")
    notes = tmp_path / "my-notes.md"
    notes.write_text("mine", encoding="utf-8")

    out = mydata.wipe_everything(s, now=NOW)

    assert not store.is_approved(77) and store.list_pending(now=NOW) == []
    assert decide(s, 77, is_dm=True) != "allow"
    left = {p.name for p in tmp_path.rglob("*") if p.is_file()}
    assert left <= {"s.db", "s.db-wal", "s.db-shm", "my-notes.md"}, left  # s.db is the new, empty one
    assert notes.read_text(encoding="utf-8") == "mine"
    assert {"discord-approved.json", ".pairing_key", "secrets.json", backup.name, vault.name} <= set(out["wiped_files"])


def test_wipe_with_nothing_beside_the_databases(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", data_label="simulated")
    connect(s.db_path).close()
    assert "s.db" in mydata.wipe_everything(s, now=NOW)["wiped_files"]
