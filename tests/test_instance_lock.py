"""One backend per database: the second acquire fails while the first holds the lock."""
from __future__ import annotations

import subprocess
import sys

import pytest

from secretary.procutil import NO_WINDOW
from secretary.store.instance_lock import DatabaseInUse, acquire_db_lock

CHILD = (
    "import sys\n"
    "from secretary.store.instance_lock import DatabaseInUse, acquire_db_lock\n"
    "try:\n"
    "    h = acquire_db_lock(sys.argv[1], role=sys.argv[2] if len(sys.argv) > 2 else None)\n"
    "except DatabaseInUse as e:\n"
    "    print('BUSY', e)\n"
    "    sys.exit(3)\n"
    "h.release()\n"
    "print('FREE')\n"
)


def _child(db, role=None):
    args = [sys.executable, "-c", CHILD, str(db)] + ([role] if role else [])
    return subprocess.run(args, capture_output=True, text=True, timeout=60, **NO_WINDOW)


def test_second_process_is_refused_until_release(tmp_path):
    db = tmp_path / "x.db"
    lock = acquire_db_lock(db)
    try:
        assert lock.held
        assert (tmp_path / "x.db.lock").read_text().strip().isdigit()
        busy = _child(db)
        assert busy.returncode == 3 and "BUSY" in busy.stdout
        assert "already using this database" in busy.stdout
        with pytest.raises(DatabaseInUse):
            # flock is per open file description, so even this process cannot take it twice
            acquire_db_lock(db)
    finally:
        lock.release()
    assert not lock.held
    free = _child(db)
    assert free.returncode == 0 and "FREE" in free.stdout
    acquire_db_lock(db).release()


def test_context_manager_releases(tmp_path):
    db = tmp_path / "y.db"
    with acquire_db_lock(db):
        assert _child(db).returncode == 3
    assert _child(db).returncode == 0


def test_roles_do_not_block_each_other(tmp_path):
    db = tmp_path / "z.db"
    with acquire_db_lock(db, role="dashboard"):
        assert _child(db, "bot").returncode == 0
        assert _child(db, "dashboard").returncode == 3


def test_cli_exits_3_when_dashboard_database_is_in_use(tmp_path, monkeypatch, capsys):
    from secretary import __main__ as cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "d.db"))
    monkeypatch.setenv("DATA_LABEL", "simulated")
    monkeypatch.setattr(cli, "make_llm", lambda *a, **k: None)
    with acquire_db_lock(tmp_path / "d.db", role="dashboard"):
        assert cli.main(["dashboard"]) == 3
    assert "Cannot start the dashboard" in capsys.readouterr().err
