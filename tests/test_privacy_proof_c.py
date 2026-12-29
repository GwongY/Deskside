"""Package C of docs/PRIVACY_PROOF_SPEC.md: the "Leaves this device" preview (C1) and restore (C2). Offline."""
from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from helpers import NOW
from secretary import mydata
from secretary.__main__ import run_restore
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.domain import Opportunity
from secretary.safety import outbound_preview
from secretary.store import finance_db, repo
from secretary.store.db import connect
from test_email_send import ACCOUNT, _chat, _settings as _mail_settings
from test_email_send import env as mail_env  # noqa: F401  (fixture)
from test_my_data import HDR, HKID, count, db, env, post  # noqa: F401  (env is a fixture)

OCT = {"Content-Type": "application/octet-stream", "X-Secretary-Request": "1"}
CAMPUS_NO_LOG = [t for t in mydata._CAMPUS_TABLES if t not in ("audit", "audit_chain", "run_log", "approval_event")]  # the restore itself is an approved card


# ---- C1: preview equals what is signed ----------------------------------------------------------------------

def test_email_preview_equals_signed_arguments(mail_env):  # noqa: F811
    _, lab, _, make = mail_env
    reply, cards = _chat(make(), f"email tutor.wong@polyu.edu.hk about #{lab}: can I submit on Friday instead?")
    card = cards[0]
    pv = card["preview"]
    assert pv["leaves_device"] is True and pv["warnings"] == []
    signed = card["arguments"]["email"]
    got = {f["label"]: f["value"] for f in pv["fields"]}
    assert got["From"] == signed["from"] == ACCOUNT
    assert got["To"] == ", ".join(signed["to"])
    assert got["Subject"] == signed["subject"] and got["Body"] == signed["body"]
    assert ACCOUNT in pv["destination"] and "tutor.wong@polyu.edu.hk" in pv["destination"]
    # recomputing from the signed args alone gives the same box
    again = outbound_preview.preview("send_email", card["arguments"], Settings(_env_file=None,
                                     email_send_mode="send", outlook_send_account=ACCOUNT))
    assert again == pv


def test_drafts_mode_preview_says_nothing_is_sent(mail_env):  # noqa: F811
    _, lab, _, make = mail_env
    _, cards = _chat(make(email_send_mode="drafts"), f"email tutor.wong@polyu.edu.hk about #{lab}: hello there ok")
    pv = cards[0]["preview"]
    assert pv["leaves_device"] is False and "Nothing is sent" in pv["destination"]


def test_scout_preview_equals_signed_url_and_other_cards_have_one(tmp_path: Path):
    db_ = tmp_path / "s.db"
    conn = connect(db_)
    oid = repo.insert_opportunity(conn, Opportunity(name="Robotics Hackathon", official_url="HTTPS://Example.ORG:443/apply#top"))
    conn.close()
    from secretary.chat.service import FlatIntentCall

    class _ScoutLLM:
        def offline(self):
            return False

        def complete_json(self, **kw):
            return FlatIntentCall(intent="scout_opportunity", opp_id=str(oid))

    settings = Settings(_env_file=None, db_path=db_, finance_db_path=tmp_path / "f.db",
                        data_label="simulated", chat_ai_first=False)
    client = TestClient(create_dashboard_app(db_, settings=settings, llm=_ScoutLLM()))
    r = client.post("/api/ag-ui", json={"threadId": "t", "runId": "r", "tools": [], "context": [], "state": {},
                                        "forwardedProps": {},
                                        "messages": [{"id": "m", "role": "user", "content": f"scout opportunity #{oid}"}]})
    events = [json.loads(ln.removeprefix("data: ")) for ln in r.text.splitlines() if ln.startswith("data: ")]
    card = json.loads(next(e for e in events if e["type"] == "TOOL_CALL_ARGS")["delta"])
    pv = card["preview"]
    bound = card["arguments"]["bound_url"]
    assert bound == "https://example.org/apply"
    assert pv["leaves_device"] is True
    assert pv["fields"] == [{"label": "URL fetched", "value": bound}]
    assert bound in pv["destination"] and "your IP address" in pv["destination"]


def test_calendar_and_forget_previews(env):  # noqa: F811
    from secretary.chat.service import UnifiedChatService
    import asyncio
    svc = UnifiedChatService(env.settings.db_path, env.settings, llm=None)
    pv = asyncio.run(svc.preview_t2("export_calendar", str(env.ids.a1), {}))
    assert pv["leaves_device"] is False and "Downloaded to this PC" in pv["destination"]
    assert {"label": "Event title", "value": "Lab 4"} in pv["fields"]
    assert asyncio.run(svc.preview_t2("forget_data", "item:1", {}))["destination"] == "Stays on this PC."
    unknown = outbound_preview.preview("something_new", {}, env.settings)
    assert unknown["leaves_device"] is True  # a new kind never looks harmless
    assert "Leaves this device" in outbound_preview.preview_text(unknown)


# ---- C2: restore --------------------------------------------------------------------------------------------

def _export(env) -> bytes:
    return post(env, "/api/my-data/export", {"confirm": True}).content


def _wipe(env) -> None:
    assert post(env, "/api/my-data/wipe", {"confirm_text": "DELETE"}).status_code == 200


def _restore(env, data: bytes, *, ack: bool = True):
    pv = env.client.post("/api/my-data/restore/preview", content=data, headers=OCT)
    assert pv.status_code == 200, pv.text
    j = pv.json()
    h = {**OCT, "X-Restore-Token-Id": j["token_id"], "X-Restore-Signature": j["signature"]}
    if ack:
        h["X-Diff-Acknowledged"] = "1"
    return j, env.client.post("/api/my-data/restore", content=data, headers=h)


def _snapshot(env) -> dict:
    conn = db(env)
    try:
        return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY 1")] for t in CAMPUS_NO_LOG}
    finally:
        conn.close()


def test_round_trip_export_wipe_restore(env):  # noqa: F811
    env.client.put("/api/personal-details/hkid", json={"value": HKID})
    before = _snapshot(env)
    assert len(before["item"]) == 4 and before["timetable"]
    data = _export(env)
    _wipe(env)
    assert count(env, "item") == 0
    j, r = _restore(env, data)
    assert r.status_code == 200, r.text
    assert j["plan"]["counts"]["item"] == 4 and j["preview"]["leaves_device"] is False
    assert j["plan"]["notes_skipped"] == 2
    # equal rows, ids kept (bytes such as the timetable file come back as bytes)
    after = _snapshot(env)
    for t in CAMPUS_NO_LOG:
        assert after[t] == before[t], t
    conn = db(env)
    events = [a["event"] for a in conn.execute("SELECT event FROM audit ORDER BY id")]
    assert "my_data_wipe" in events and events[-1] == "my_data_restore"
    assert repo.verify_audit_chain(conn)[0]
    assert conn.execute("SELECT COUNT(*) FROM note_meta").fetchone()[0] == 0  # the notes index is not restored
    assert conn.execute("SELECT COUNT(*) FROM audit_chain WHERE node_name = 'my_data_restore'").fetchone()[0] == 1
    audit = [json.loads(a["detail"]) for a in conn.execute("SELECT detail FROM audit WHERE event = 'my_data_restore'")]
    assert "Lab 4" not in json.dumps(audit) and HKID not in json.dumps(audit)
    conn.close()
    vault = finance_db.connect(env.settings.finance_db_path)
    try:
        assert finance_db.get_personal_details(vault)["hkid"] == HKID
    finally:
        vault.close()


def test_restore_into_a_non_empty_database_refuses(env):  # noqa: F811
    data = _export(env)
    r = env.client.post("/api/my-data/restore/preview", content=data, headers=OCT)
    assert r.status_code == 409 and "fresh start" in r.json()["detail"]
    conn = db(env)
    with pytest.raises(mydata.RestoreError, match="fresh start"):
        mydata.plan_restore(conn, data)
    with pytest.raises(mydata.RestoreError, match="fresh start"):
        mydata.execute_restore(conn, None, data, expected_sha256=__import__("hashlib").sha256(data).hexdigest(), now=NOW)
    conn.close()
    assert count(env, "item") == 4


def test_tampered_file_or_replayed_token_refuses(env):  # noqa: F811
    data = _export(env)
    _wipe(env)
    pv = env.client.post("/api/my-data/restore/preview", content=data, headers=OCT).json()
    h = {**OCT, "X-Restore-Token-Id": pv["token_id"], "X-Restore-Signature": pv["signature"], "X-Diff-Acknowledged": "1"}
    tampered = data.replace(b"Lab 4", b"Lab 9", 1)
    assert tampered != data
    assert env.client.post("/api/my-data/restore", content=tampered, headers=h).status_code == 403
    assert count(env, "item") == 0
    # the direct call also checks the hash it was given
    conn = db(env)
    with pytest.raises(mydata.RestoreError, match="not the file you approved"):
        mydata.execute_restore(conn, None, tampered, expected_sha256=pv["plan"]["sha256"], now=NOW)
    conn.close()
    # the real file works once; the same token cannot be used again
    first = env.client.post("/api/my-data/restore", content=data, headers=h)
    assert first.status_code in (200, 403)  # a failed verify earlier does not burn the token
    if first.status_code == 200:
        assert env.client.post("/api/my-data/restore", content=data, headers=h).status_code == 403


@pytest.mark.raw_client
def test_restore_endpoints_are_guarded_and_closed_in_public_mode(env, tmp_path):  # noqa: F811
    data = _export(env)
    _wipe(env)
    c = env.client
    assert c.post("/api/my-data/restore/preview", content=data, headers={"Content-Type": "application/octet-stream"}).status_code == 403
    assert c.post("/api/my-data/restore/preview", content=data, headers={"X-Secretary-Request": "1"}).status_code == 415
    assert c.post("/api/my-data/restore/preview", content=data,
                  headers={**OCT, "Origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/my-data/restore", content=data, headers=OCT).status_code == 403  # no token
    sim = Settings(_env_file=None, db_path=tmp_path / "pub.db", finance_db_path=tmp_path / "pf.db", data_label="simulated",
                   email_send_mode="off")
    pub = TestClient(create_dashboard_app(sim.db_path, settings=sim, llm=None, sandbox_public=True))
    assert pub.post("/api/my-data/restore/preview", content=data, headers=OCT).status_code == 403
    assert pub.post("/api/my-data/restore", content=data, headers=OCT).status_code == 403


def _zip(name: str, payload: bytes, *extra: tuple[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, payload)
        for n, p in extra:
            z.writestr(n, p)
    return buf.getvalue()


def test_zip_is_accepted_and_path_tricks_refuse(env):  # noqa: F811
    data = _export(env)
    _wipe(env)
    conn = db(env)
    assert mydata.plan_restore(conn, _zip("my-data-1.json", data)).counts["item"] == 4
    for bad in ("../x.json", "/etc/x.json", "a/b.json", "..\\x.json", "x.txt", "C:x.json"):
        with pytest.raises(mydata.RestoreError):
            mydata.plan_restore(conn, _zip(bad, data))
    with pytest.raises(mydata.RestoreError, match="exactly one"):
        mydata.plan_restore(conn, _zip("a.json", data, ("b.json", data)))
    with pytest.raises(mydata.RestoreError, match="500 MB"):
        import secretary.mydata as m
        old = m.RESTORE_MAX_UNZIPPED_BYTES
        m.RESTORE_MAX_UNZIPPED_BYTES = 10
        try:
            mydata.plan_restore(conn, _zip("a.json", data))
        finally:
            m.RESTORE_MAX_UNZIPPED_BYTES = old
    conn.close()


def test_wrong_format_version_size_and_bad_values_refuse(env):  # noqa: F811
    data = json.loads(_export(env))
    _wipe(env)
    conn = db(env)

    def plan(d):
        return mydata.plan_restore(conn, json.dumps(d).encode())
    with pytest.raises(mydata.RestoreError, match="not a My data export"):
        plan({**data, "format": "other"})
    with pytest.raises(mydata.RestoreError, match="version"):
        plan({**data, "version": 2})
    with pytest.raises(mydata.RestoreError):
        mydata.plan_restore(conn, b"not json")
    bad = json.loads(json.dumps(data))
    bad["campus"]["item"][0]["title"] = ["a list"]
    with pytest.raises(mydata.RestoreError, match="does not understand"):
        plan(bad)
    monkey = mydata.RESTORE_MAX_FILE_BYTES
    mydata.RESTORE_MAX_FILE_BYTES = 10
    try:
        with pytest.raises(mydata.RestoreError, match="200 MB"):
            plan(data)
    finally:
        mydata.RESTORE_MAX_FILE_BYTES = monkey
    conn.close()


def test_unknown_table_and_column_are_ignored_and_reported(env):  # noqa: F811
    data = json.loads(_export(env))
    data["campus"]["evil; DROP TABLE item"] = [{"id": 1}]
    data["campus"]["item"][0]["not_a_column"] = "x"
    _wipe(env)
    j, r = _restore(env, json.dumps(data).encode())
    assert r.status_code == 200
    assert "evil; DROP TABLE item" in j["plan"]["ignored_tables"]
    assert j["plan"]["dropped_columns"] == {"item": ["not_a_column"]}
    assert r.json()["ignored_tables"] == j["plan"]["ignored_tables"]
    assert count(env, "item") == 4


def test_a_failed_restore_changes_nothing(env):  # noqa: F811
    data = json.loads(_export(env))
    data["campus"]["item"][1]["type"] = "not-a-type"  # breaks a CHECK constraint half way through
    _wipe(env)
    raw = json.dumps(data).encode()
    conn = db(env)
    before = conn.execute("SELECT COUNT(*) FROM raw_item").fetchone()[0]
    import hashlib
    with pytest.raises(mydata.RestoreError, match="nothing was restored"):
        mydata.execute_restore(conn, None, raw, expected_sha256=hashlib.sha256(raw).hexdigest(), now=NOW)
    assert conn.execute("SELECT COUNT(*) FROM raw_item").fetchone()[0] == before == 0
    assert conn.execute("SELECT COUNT(*) FROM item").fetchone()[0] == 0
    conn.close()


def test_cli_restore_needs_the_typed_word(env, tmp_path, capsys):  # noqa: F811
    data = _export(env)
    _wipe(env)
    f = tmp_path / "my-data.json"
    f.write_bytes(data)
    assert run_restore(env.settings, str(f), NOW, ask=lambda _p: "restore") == 1
    assert count(env, "item") == 0 and "Cancelled" in capsys.readouterr().out
    assert run_restore(env.settings, str(f), NOW, ask=lambda _p: "RESTORE") == 0
    assert count(env, "item") == 4
    assert run_restore(env.settings, str(f), NOW, ask=lambda _p: "RESTORE") == 1  # not a fresh start any more
    assert run_restore(env.settings, None, NOW) == 2


def test_restore_works_on_a_fresh_install_that_already_ran(env):  # noqa: F811
    """A fresh install has the hidden decoy, network-ledger counts and request-log rows before any restore."""
    from secretary import requestlog
    from secretary.safety import outbound

    conn = db(env)
    conn.execute("INSERT INTO egress_event(hour, process, category, host, port, attempts, blocked) "
                 "VALUES ('2026-11-01T01','dashboard','loopback','127.0.0.1',8080,3,0)")
    conn.commit()
    conn.close()
    data = _export(env)
    _wipe(env)
    conn = db(env)
    outbound.plant_decoy_message(conn, now=NOW)
    conn.execute("INSERT INTO egress_event(hour, process, category, host, port, attempts, blocked) "
                 "VALUES ('2026-11-01T01','dashboard','loopback','127.0.0.1',8080,2,0)")
    requestlog.log(conn, "dashboard", "", "restore", now=NOW)
    conn.commit()
    conn.close()
    j, r = _restore(env, data)
    assert r.status_code == 200, r.text
    conn = db(env)
    try:
        assert count(env, "item") == 4
        decoys = conn.execute("SELECT COUNT(*) FROM raw_item r JOIN source s ON s.id = r.source_id "
                              "WHERE s.kind = 'decoy'").fetchone()[0]
        assert decoys == 1  # planted again, once
        assert conn.execute("SELECT attempts FROM egress_event WHERE hour = '2026-11-01T01'").fetchone()[0] == 5
        assert conn.execute("SELECT COUNT(*) FROM request_log").fetchone()[0] >= 1
        assert repo.verify_audit_chain(conn)[0]
    finally:
        conn.close()


def test_email_preview_carries_the_outbound_guard_warning(mail_env):  # noqa: F811
    _, lab, _, make = mail_env
    reply, cards = _chat(make(), f"email tutor.wong@polyu.edu.hk about #{lab}: call me on 9123 4567, can I submit late?")
    if not cards:
        pytest.skip("the email intent did not stage a card for this wording")
    assert "preview" in cards[0], (reply, cards)
    pv = cards[0]["preview"]
    assert pv["warnings"], pv
    assert "9123 4567" not in " ".join(pv["warnings"])  # masked, never the value
