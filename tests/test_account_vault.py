"""B4 of docs/LOYAL_UPGRADES_SPEC.md: per-account vaults."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from secretary import compliance, mydata
from secretary.config import Settings
from secretary.domain import ItemRow
from secretary.store import account_vault as av
from secretary.store import finance_db, repo
from secretary.store.db import connect

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)
BODY = "Lab report 4 for ABCT2326 is due on Friday 23:59. Submit on Blackboard."
ADDR = "student@example.edu"


def _mail(conn, *, sender="Dr Chan <chan@example.edu>", title="Lab 4", body=BODY, kind="outlook", processed=True,
          days_ago=1, ext=None):
    sid = repo.upsert_source(conn, kind, f"{kind}:{sender}")
    rid, _ = repo.insert_raw_item(conn, source_id=sid, external_id=ext or f"{sender}-{title}", title=title,
                                  body_text=body, url=None, fetched_at=NOW - timedelta(days=days_ago),
                                  label="simulated")
    if processed:
        conn.execute("UPDATE raw_item SET extracted_at = ? WHERE id = ?", (repo.utc_iso(NOW), rid))
        repo.insert_item(conn, rid, ItemRow(type="deadline", title=title, evidence_quote="due on Friday 23:59",
                                            course="ABCT2326", due_at=NOW + timedelta(days=3)), now=NOW)
    conn.commit()
    return rid


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "secretary.db")
    yield conn, tmp_path
    conn.close()


def test_accounts_are_one_per_mailbox_lms_and_site():
    a = av.account_for("outlook", "outlook:A <a@x>", ADDR)
    assert a == av.account_for("outlook", "outlook:B <b@y>", ADDR) and a.startswith("mail-")
    assert av.account_for("outlook", "outlook:A <a@x>", "other@example.edu") != a
    assert av.account_for("canvas", "canvas:ABCT2326") == "canvas"
    assert av.account_for("portal", "portal:eStudent PolyU") == "site-estudent-polyu"
    assert av.account_for("decoy", "decoy:x") is None
    assert "student" not in a and av.label_for(a, ADDR) == "Mail s***@example.edu"


def test_move_encrypts_and_every_reader_still_sees_the_text(db):
    conn, tmp = db
    rid = _mail(conn)
    pending = _mail(conn, title="New mail", processed=False)
    dry = av.move_processed(conn, now=NOW, mail_address=ADDR, dry_run=True)
    assert dry.total == 1 and conn.execute("SELECT body_text FROM raw_item WHERE id=?", (rid,)).fetchone()[0] == BODY
    res = av.move_processed(conn, now=NOW, mail_address=ADDR, backup=True)
    acc = av.account_for("outlook", "", ADDR)
    assert res.per_account == {acc: 1} and res.backup and (tmp / "backup" / res.backup).is_file()
    stored = conn.execute("SELECT body_text FROM raw_item WHERE id=?", (rid,)).fetchone()[0]
    assert stored == av.marker(acc)
    # the unprocessed mail stays in the main database for the next extraction
    assert conn.execute("SELECT body_text FROM raw_item WHERE id=?", (pending,)).fetchone()[0] == BODY
    vault_file = tmp / "accounts" / f"{acc}.db"
    assert vault_file.is_file() and (tmp / "accounts" / f"{acc}.key").is_file()
    if av.encrypted():
        assert not finance_db.is_plaintext_sqlite(vault_file) and b"ABCT2326" not in vault_file.read_bytes()
    # readers go through vault_body
    assert repo.raw_item_mail(conn, rid)["body_text"] == BODY
    item_id = conn.execute("SELECT id FROM item WHERE raw_item_id=?", (rid,)).fetchone()[0]
    from secretary.pipeline import model_input
    assert BODY in json.dumps(model_input.build(conn, Settings(_env_file=None, db_path=tmp / "secretary.db"),
                                                item_id, now=NOW), ensure_ascii=False)
    export = mydata.build_export(conn, Settings(_env_file=None, db_path=tmp / "secretary.db",
                                                finance_db_path=tmp / "f.db"), None, now=NOW)
    assert any(r["body_text"] == BODY for r in export["campus"]["raw_item"])
    # a fresh connection reads it too, and moving again is a no-op
    other = connect(tmp / "secretary.db")
    assert repo.raw_item_mail(other, rid)["body_text"] == BODY
    other.close()
    assert av.move_processed(conn, now=NOW, mail_address=ADDR).total == 0


def test_same_mail_again_is_still_deduplicated_after_the_move(db):
    conn, _ = db
    rid = _mail(conn, ext="m1")
    av.move_processed(conn, now=NOW, mail_address=ADDR)
    sid = conn.execute("SELECT source_id FROM raw_item WHERE id=?", (rid,)).fetchone()[0]
    again, is_new = repo.insert_raw_item(conn, source_id=sid, external_id="m1", title="Lab 4", body_text=BODY,
                                         url=None, fetched_at=NOW, label="simulated")
    assert again == rid and not is_new


def test_rollback_puts_every_body_back_and_removes_vault_files(db):
    conn, tmp = db
    rid = _mail(conn)
    _mail(conn, kind="portal", sender="eStudent", title="Fees", body="Pay the fee by 31 Dec.")
    assert av.move_processed(conn, now=NOW, mail_address=ADDR).total == 2
    assert len(av.list_accounts(conn, mail_address=ADDR)) == 2
    r = av.rollback(conn, now=NOW)
    assert r == {"restored": 2, "missing": 0, "deleted_vaults": 2}
    assert conn.execute("SELECT body_text FROM raw_item WHERE id=?", (rid,)).fetchone()[0] == BODY
    assert not list((tmp / "accounts").glob("*.db")) and not list((tmp / "accounts").glob("*.key"))


def test_rollback_keeps_vault_files_when_a_body_is_missing(db):
    conn, tmp = db
    _mail(conn)
    rid2 = _mail(conn, title="Quiz", body="Quiz on Monday.")
    av.move_processed(conn, now=NOW, mail_address=ADDR)
    acc = av.account_for("outlook", "", ADDR)
    v = av.open_vault(tmp / "accounts" / f"{acc}.db")
    v.execute("DELETE FROM body WHERE raw_item_id = ?", (rid2,))
    v.commit()
    v.close()
    r = av.rollback(conn, now=NOW)
    assert r["missing"] == 1 and r["deleted_vaults"] == 0 and (tmp / "accounts" / f"{acc}.db").is_file()


def test_missing_vault_reads_as_a_blanked_message(db):
    conn, tmp = db
    rid = _mail(conn)
    av.move_processed(conn, now=NOW, mail_address=ADDR)
    av.delete_vault_files(tmp / "secretary.db", av.account_for("outlook", "", ADDR))
    fresh = connect(tmp / "secretary.db")
    assert repo.raw_item_mail(fresh, rid)["body_text"] == compliance.RETENTION_PLACEHOLDER
    fresh.close()


def test_retention_and_delete_also_delete_the_vault_copy(db):
    conn, tmp = db
    old = _mail(conn, title="Old", days_ago=400)
    keep = _mail(conn, title="New")
    av.move_processed(conn, now=NOW, mail_address=ADDR)
    compliance.prune_expired_raw_bodies(conn, retention_days=180, now=NOW)
    acc = av.account_for("outlook", "", ADDR)
    v = av.open_vault(tmp / "accounts" / f"{acc}.db")
    ids = {r[0] for r in v.execute("SELECT raw_item_id FROM body")}
    v.close()
    assert ids == {keep}
    item_id = conn.execute("SELECT id FROM item WHERE raw_item_id=?", (keep,)).fetchone()[0]
    plan = mydata.plan_delete(conn, "item", str(item_id))
    mydata.execute_delete(conn, None, plan.arguments(), now=NOW, tier="T2", mute_threshold=3, run_ref="t")
    v = av.open_vault(tmp / "accounts" / f"{acc}.db")
    assert v.execute("SELECT COUNT(*) FROM body").fetchone()[0] == 0
    v.close()
    assert old


def test_forget_account_counts_first_then_deletes_rows_file_and_key(db):
    conn, tmp = db
    _mail(conn)
    _mail(conn, sender="Library <lib@example.edu>", title="Books")
    site = _mail(conn, kind="portal", sender="eStudent", title="Fees", body="Pay the fee by 31 Dec.")
    av.move_processed(conn, now=NOW, mail_address=ADDR)
    acc = av.account_for("outlook", "", ADDR)
    dry = av.forget_account(conn, acc, now=NOW, mail_address=ADDR)
    assert dry["confirm_needed"] and dry["counts"]["messages"] == 2 and dry["counts"]["items"] == 2
    assert conn.execute("SELECT COUNT(*) FROM raw_item").fetchone()[0] == 3
    done = av.forget_account(conn, acc, now=NOW, mail_address=ADDR, confirm=True)
    assert done["ok"] and conn.execute("SELECT COUNT(*) FROM raw_item").fetchone()[0] == 1
    assert not (tmp / "accounts" / f"{acc}.db").exists() and not (tmp / "accounts" / f"{acc}.key").exists()
    assert repo.raw_item_mail(conn, site)["body_text"] == "Pay the fee by 31 Dec."  # other account untouched
    assert repo.muted_senders(conn, threshold=1) == [] or "chan" not in " ".join(repo.muted_senders(conn, threshold=1))
    row = conn.execute("SELECT detail FROM audit WHERE event = 'account_vault_forget'").fetchone()
    assert "@" not in row["detail"]
    assert not av.forget_account(conn, "nope", now=NOW)["ok"]
    assert not av.forget_account(conn, "../x", now=NOW)["ok"]


def test_bad_account_names_never_reach_the_file_system(tmp_path):
    with pytest.raises(ValueError):
        av.vault_path(tmp_path / "s.db", "../../etc")
    assert av.account_of_marker("[IN_ACCOUNT_VAULT:../x]") is None


def test_collect_moves_only_when_the_switch_is_on(db):
    from secretary.pipeline.collect import ingest
    from secretary.llm.client import JsonLLM  # noqa: F401 - type only

    conn, tmp = db
    rid = _mail(conn)
    s_off = Settings(_env_file=None, db_path=tmp / "secretary.db", account_vaults=False)
    s_on = Settings(_env_file=None, db_path=tmp / "secretary.db", account_vaults=True, gmail_address=ADDR)
    ingest(conn, None, s_off, [], now=NOW)
    assert conn.execute("SELECT body_text FROM raw_item WHERE id=?", (rid,)).fetchone()[0] == BODY
    stats = ingest(conn, None, s_on, [], now=NOW)
    assert stats["vaulted"] == 1


@pytest.mark.raw_client  # checks the cross-site guard: sends the header itself
def test_accounts_api_lists_and_forgets_with_confirm(tmp_path):
    from secretary.dashboard.app import create_dashboard_app

    settings = Settings(_env_file=None, db_path=tmp_path / "secretary.db", finance_db_path=tmp_path / "f.db",
                        data_label="simulated", gmail_address=ADDR)
    conn = connect(settings.db_path)
    _mail(conn)
    av.move_processed(conn, now=NOW, mail_address=ADDR)
    conn.close()
    hdr = {"X-Secretary-Request": "1"}
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW))
    d = client.get("/api/accounts").json()
    acc = d["accounts"][0]
    assert acc["bodies"] == 1 and acc["label"] == "Mail s***@example.edu" and "path" not in acc
    assert str(tmp_path) not in json.dumps(d)
    assert client.post("/api/accounts/forget", json={"account": acc["account"]}).status_code == 403
    p = client.post("/api/accounts/forget", json={"account": acc["account"]}, headers=hdr).json()
    assert p["confirm_needed"]
    assert client.post("/api/accounts/forget", json={"account": acc["account"], "confirm": True},
                       headers=hdr).json()["ok"]
    assert client.get("/api/accounts").json()["accounts"] == []
    assert client.post("/api/accounts/forget", json={"account": "nope"}, headers=hdr).status_code == 404
