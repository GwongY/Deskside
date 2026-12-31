"""Package C of docs/EXPLAIN_CORRECT_SPEC.md: password-protected export with chosen categories (C1) and the
"needs" table, app version and test time in the privacy report (C2). Offline."""
from __future__ import annotations

import base64
import hashlib
import json

import pytest

from helpers import NOW
from secretary import mydata, privacy_report
from secretary.__main__ import run_restore
from secretary.safety import outbound
from test_my_data import HKID, count, db, env, post, settings_for  # noqa: F401  (env is a fixture)
from test_privacy_proof_c import OCT, _snapshot, _wipe  # noqa: F401

PW = "correct horse battery"


def _enc_export(env, **body) -> bytes:
    r = post(env, "/api/my-data/export", {"confirm": True, "encrypt": True, "password": PW, **body})
    assert r.status_code == 200, r.text
    return r.content


def _pw_header(pw: str) -> dict:
    return {"X-Export-Password-B64": base64.b64encode(pw.encode("utf-8")).decode("ascii")}


def _preview(env, data: bytes, pw: str | None = None):
    h = {**OCT, **(_pw_header(pw) if pw else {})}
    return env.client.post("/api/my-data/restore/preview", content=data, headers=h)


def _restore_enc(env, data: bytes, pw: str):
    pv = _preview(env, data, pw)
    assert pv.status_code == 200, pv.text
    j = pv.json()
    h = {**OCT, **_pw_header(pw), "X-Restore-Token-Id": j["token_id"], "X-Restore-Signature": j["signature"],
         "X-Diff-Acknowledged": "1"}
    return j, env.client.post("/api/my-data/restore", content=data, headers=h)


def _tables(env, **body) -> dict:
    conn = db(env)
    try:
        return mydata.build_export(conn, env.settings, None, now=NOW, **body)
    finally:
        conn.close()


# ---- C1: file format ----------------------------------------------------------------------------------------

@pytest.mark.real_kdf  # the header names the app's real scrypt cost
def test_encrypted_file_has_a_json_header_line_and_no_readable_data(env):
    data = _enc_export(env)
    line, _, body = data.partition(b"\n")
    h = json.loads(line)
    assert h["format"] == "campus-secretary-my-data-encrypted" and h["version"] == 1 and h["kdf"] == "scrypt"
    assert (h["n"], h["r"], h["p"]) == (32768, 8, 1)
    assert len(base64.b64decode(h["salt"])) == 16 and len(base64.b64decode(h["nonce"])) == 12
    assert h["categories"] == list(mydata.ALL_CATEGORIES) and h["created_at"]
    base64.b64decode(body, validate=True)
    for needle in (b"Lab 4", b"chan@polyu", b"Rotaract", b"campus-secretary-my-data\""):
        assert needle not in data
    r = post(env, "/api/my-data/export", {"confirm": True, "encrypt": True, "password": PW})
    assert 'filename="my-data-' in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.secretary-export"')


def test_round_trip_export_wipe_restore_with_password(env):
    before = _snapshot(env)
    data = _enc_export(env)
    _wipe(env)
    j, r = _restore_enc(env, data, PW)
    assert r.status_code == 200, r.text
    assert j["plan"]["encrypted"] is True and j["plan"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert _snapshot(env) == before


def test_wrong_or_missing_password_fails_cleanly_and_changes_nothing(env):
    data = _enc_export(env)
    _wipe(env)
    gone = _snapshot(env)
    assert _preview(env, data).status_code == 409  # no password given
    assert "password" in _preview(env, data).json()["detail"].lower()
    bad = _preview(env, data, "not the password")
    assert bad.status_code == 409 and "Wrong password" in bad.json()["detail"]
    assert PW not in bad.text and "not the password" not in bad.text
    conn = db(env)
    with pytest.raises(mydata.PasswordRequired):
        mydata.plan_restore(conn, data)
    with pytest.raises(mydata.RestoreError, match="Wrong password"):
        mydata.execute_restore(conn, None, data, expected_sha256=hashlib.sha256(data).hexdigest(), now=NOW,
                               password="another wrong one")
    conn.close()
    assert _snapshot(env) == gone


def test_tampered_ciphertext_or_header_fails(env):
    data = _enc_export(env)
    line, _, body = data.partition(b"\n")
    ct = bytearray(base64.b64decode(body))
    ct[len(ct) // 2] ^= 1
    flipped = line + b"\n" + base64.b64encode(bytes(ct))
    header = json.loads(line)
    header["categories"] = ["preferences"]  # the header is bound to the ciphertext
    edited = json.dumps(header, sort_keys=True, separators=(",", ":")).encode() + b"\n" + body
    conn = db(env)
    for bad in (flipped, edited, data[: len(data) - 40]):
        with pytest.raises(mydata.RestoreError):
            mydata.plan_restore(conn, bad, password=PW)
    conn.close()
    for bad in (flipped, edited):
        assert _preview(env, bad, PW).status_code == 409


def test_unknown_kdf_settings_are_refused(env):
    data = _enc_export(env)
    line, _, body = data.partition(b"\n")
    header = json.loads(line)
    header["n"] = 2 ** 20
    bad = json.dumps(header, sort_keys=True, separators=(",", ":")).encode() + b"\n" + body
    conn = db(env)
    with pytest.raises(mydata.RestoreError, match="settings this app cannot open"):
        mydata.plan_restore(conn, bad, password=PW)
    conn.close()


def test_short_password_is_refused_and_password_is_never_stored(env):
    r = post(env, "/api/my-data/export", {"confirm": True, "encrypt": True, "password": "short"})
    assert r.status_code == 400 and "at least 8" in r.json()["detail"]
    r = post(env, "/api/my-data/export", {"confirm": True, "encrypt": True})
    assert r.status_code == 400
    marker = "zebra-quartz-9921"
    data = _enc_export(env, password=marker)
    assert marker.encode() not in data
    conn = db(env)
    for table in ("action", "audit", "audit_chain", "request_log", "run_log", "setting", "undo_entry"):
        blob = json.dumps([tuple(x) for x in conn.execute(f"SELECT * FROM {table}")], default=str)
        assert marker not in blob
    act = json.loads(conn.execute("SELECT payload_json FROM action WHERE kind = 'export_my_data'").fetchone()[0])
    assert act["encrypted"] is True
    conn.close()


def test_encryption_can_be_turned_off_and_gives_the_plain_file(env):
    r = post(env, "/api/my-data/export", {"confirm": True, "encrypt": False, "password": PW})
    assert r.status_code == 200 and json.loads(r.content)["format"] == "campus-secretary-my-data"
    assert not mydata.is_encrypted_export(r.content)


def test_password_with_non_ascii_characters_round_trips(env):
    pw = "密碼-correct-馬"
    data = _enc_export(env, password=pw)
    _wipe(env)
    _j, r = _restore_enc(env, data, pw)
    assert r.status_code == 200


def test_encrypted_zip_sized_export_round_trips(env, monkeypatch):
    monkeypatch.setattr(mydata, "EXPORT_ZIP_ABOVE_BYTES", 100)
    data = _enc_export(env)
    _wipe(env)
    _j, r = _restore_enc(env, data, PW)
    assert r.status_code == 200 and count(env, "item") == 4


# ---- C1: categories -----------------------------------------------------------------------------------------

def test_every_campus_table_is_in_exactly_one_category():
    seen: list[str] = []
    for c in mydata.EXPORT_CATEGORIES.values():
        seen += [t for t in c["tables"] if not c.get("optional")]
    assert sorted(seen) == sorted(mydata._CAMPUS_TABLES)


def test_a_category_subset_exports_only_those_tables(env):
    d = _tables(env, categories=["preferences"])
    assert set(d["campus"]) == set(mydata.EXPORT_CATEGORIES["preferences"]["tables"])
    assert d["notes_index"] == [] and d["vault"] is None and d["categories"] == ["preferences"]
    assert {r["key"] for r in d["campus"]["setting"]} and d["campus"]["contact"]
    raw = json.dumps(d)
    assert "Lab 4" not in raw and "note text about lab" not in raw

    d = _tables(env, categories=["notes_index"])
    assert d["campus"] == {} and len(d["notes_index"]) == 2

    d = _tables(env, categories=["mail_items", "study_plans"])
    assert "item" in d["campus"] and "study_block" in d["campus"] and "profile" not in d["campus"]
    assert all(r["action_id"] is None for r in d["campus"]["study_plan"])  # the approval rows are not in the file


def test_subset_export_over_the_api_is_labelled_and_restorable(env):
    data = _enc_export(env, categories=["preferences", "mail_items"])
    assert json.loads(data.partition(b"\n")[0])["categories"] == ["preferences", "mail_items"]
    conn = db(env)
    act = json.loads(conn.execute("SELECT payload_json FROM action WHERE kind = 'export_my_data'").fetchone()[0])
    conn.close()
    assert act["categories"] == ["preferences", "mail_items"]
    _wipe(env)
    j, r = _restore_enc(env, data, PW)
    assert r.status_code == 200 and j["plan"]["categories"] == ["preferences", "mail_items"]
    assert count(env, "item") == 4 and count(env, "study_plan") == 0 and count(env, "note_meta") == 0


def test_bad_category_choices_are_refused(env):
    for cats in ([], ["nope"], ["study_plans"]):
        r = post(env, "/api/my-data/export", {"confirm": True, "categories": cats})
        assert r.status_code == 400, cats
    assert post(env, "/api/my-data/export/preview", {"categories": ["study_plans"]}).status_code == 400


def test_lessons_and_corrections_are_an_export_category(env):
    d = _tables(env, categories=["lessons_corrections"])
    assert d["campus"] == {"lesson": [], "correction": []}  # nothing taught yet: the category exists and is empty
    conn = db(env)
    conn.execute("INSERT INTO lesson(created_at, kind, sender, active) VALUES ('2026-12-13T00:00:00+00:00', 'keep_sender', 'iaee', 1)")
    conn.commit()
    d = mydata.build_export(conn, env.settings, None, now=NOW, categories=["lessons_corrections"])
    inv = mydata.inventory(conn, env.settings)
    conn.close()
    assert [r["sender"] for r in d["campus"]["lesson"]] == ["iaee"] and d["campus"]["correction"] == []
    assert "lessons_corrections" in [c["key"] for c in inv["export_categories"]]


def test_inventory_lists_all_export_categories(env):
    conn = db(env)
    inv = mydata.inventory(conn, env.settings)
    conn.close()
    keys = [c["key"] for c in inv["export_categories"]]
    assert "lessons_corrections" in keys and "finance_vault" in keys
    assert next(c for c in inv["export_categories"] if c["key"] == "study_plans")["requires"] == ["mail_items"]
    assert inv["export_password_warning"] == "Lose the password and the file cannot be opened. We cannot recover it."


def test_manifest_preview_has_counts_and_personal_detail_flag(env):
    env.client.put("/api/personal-details/hkid", json={"value": HKID})
    r = post(env, "/api/my-data/export/preview", {"categories": ["mail_items"]})
    assert r.status_code == 200
    m = r.json()
    assert m["tables"]["item"] == 4 and m["tables"]["raw_item"] == 4 and "profile" not in m["tables"]
    assert m["contains_personal_details"] is False and m["vault_included"] is False
    assert [c["key"] for c in m["categories"]] == ["mail_items"]
    full = post(env, "/api/my-data/export/preview", {}).json()
    assert full["contains_personal_details"] is True and full["vault_included"] is True
    assert full["rows"] > m["rows"]
    # a preview makes no file and records no export
    assert count(env, "action", "kind = 'export_my_data'") == 0
    assert HKID not in json.dumps(full)


@pytest.mark.raw_client
def test_preview_and_export_are_guarded(env):
    for path in ("/api/my-data/export", "/api/my-data/export/preview"):
        assert env.client.post(path, json={"confirm": True}).status_code == 403
        assert env.client.post(path, json={"confirm": True}, headers={"X-Secretary-Request": "1",
                                                                      "Origin": "https://evil.example"}).status_code == 403


def test_decoy_is_never_exported_even_encrypted(env):
    conn = db(env)
    outbound.plant_decoy_message(conn, now=NOW)
    assert conn.execute("SELECT COUNT(*) FROM source WHERE kind = 'decoy'").fetchone()[0] == 1
    conn.close()
    data = _enc_export(env)
    plain = mydata.decrypt_export(data, PW)
    exported = json.loads(plain)
    assert all(s["kind"] != "decoy" for s in exported["campus"]["source"])
    assert "privacy_decoys" not in [s["key"] for s in exported["campus"]["setting"]]
    decoy_sources = {s["name"] for s in db(env).execute("SELECT name FROM source WHERE kind = 'decoy'")}
    assert not decoy_sources & {s["name"] for s in exported["campus"]["source"]}


def test_cli_restore_asks_for_the_password_without_echo(env, tmp_path, capsys):
    data = _enc_export(env)
    _wipe(env)
    f = tmp_path / "x.secretary-export"
    f.write_bytes(data)
    asked = []

    def pw(prompt):
        asked.append(prompt)
        return PW

    assert run_restore(env.settings, str(f), NOW, ask=lambda _p: "RESTORE", ask_password=pw) == 0
    assert len(asked) == 1 and count(env, "item") == 4
    out = capsys.readouterr().out
    assert PW not in out and "password-protected" in out


def test_cli_restore_with_wrong_password_restores_nothing(env, tmp_path, capsys):
    data = _enc_export(env)
    _wipe(env)
    f = tmp_path / "x.secretary-export"
    f.write_bytes(data)
    assert run_restore(env.settings, str(f), NOW, ask=lambda _p: "RESTORE", ask_password=lambda _p: "wrong-one-here") == 1
    assert count(env, "item") == 0
    assert "Wrong password" in capsys.readouterr().err


def test_plain_files_still_restore_without_a_password(env):
    plain = post(env, "/api/my-data/export", {"confirm": True}).content
    _wipe(env)
    pv = env.client.post("/api/my-data/restore/preview", content=plain, headers=OCT)
    assert pv.status_code == 200 and pv.json()["plan"]["encrypted"] is False


# ---- C2: the "needs" table, app version and test time -------------------------------------------------------

def test_every_feature_has_one_of_three_needs_and_unique_keys():
    rows = privacy_report.feature_table(None)
    assert len({r["key"] for r in rows}) == len(rows)
    assert {r["needs"] for r in rows} == {"offline", "local_model", "internet"}
    by = {r["key"]: r for r in rows}
    for k in ("collect", "discord", "email_send", "link_check"):
        assert by[k]["needs"] == "internet"
    assert by["read_deadline"]["needs"] == "local_model" and by["digest"]["needs"] == "offline"


def test_nothing_is_marked_tested_when_the_selftest_did_not_run():
    for st in (None, {"ran": False, "probes": []}):
        rows = privacy_report.feature_table(st)
        assert not any(r["tested"] for r in rows)
        assert {r["result"] for r in rows} <= {"not_run", "no_probe"}


def test_skipped_and_missing_probes_are_not_tested():
    st = {"ran": True, "probes": [{"id": "digest", "status": "passed", "detail": ""},
                                  {"id": "model", "status": "skipped", "detail": "model not running"},
                                  {"id": "phishing", "status": "failed", "detail": "RuntimeError"}]}
    by = {r["key"]: r for r in privacy_report.feature_table(st)}
    assert by["digest"]["tested"] and by["digest"]["result"] == "passed"
    assert by["phishing"]["tested"] and by["phishing"]["result"] == "failed"
    assert not by["read_deadline"]["tested"] and by["read_deadline"]["result"] == "skipped"
    assert not by["notes"]["tested"] and by["notes"]["result"] == "not_run"  # its probe is not in this run
    assert not by["discord"]["tested"] and by["discord"]["result"] == "no_probe"


def test_every_probe_named_in_the_table_exists_in_a_real_selftest(tmp_path):
    res = privacy_report.run_selftest(settings_for(tmp_path), now=NOW)
    if not res["ran"]:
        pytest.skip("seeder not available")
    ids = {p["id"] for p in res["probes"]}
    assert {f[3] for f in privacy_report.FEATURES if f[3]} <= ids
    by = {r["key"]: r for r in res["features"]}
    assert by["my_data"]["result"] == "passed" and by["digest"]["tested"]
    assert by["collect"]["result"] == "no_probe"


def test_report_header_has_version_and_test_time(env, tmp_path):
    conn = db(env)
    rep = privacy_report.build_privacy_report(conn, env.settings, now=NOW, run_selftest=False)
    assert rep["app_version"] and rep["app_version"] != "unknown"
    assert rep["generated_at"].startswith("2026-11-18") and rep["tested_at"] is None
    assert len(rep["features"]) == len(privacy_report.FEATURES)
    md = privacy_report.render_markdown(rep)
    assert f"App version {rep['app_version']}" in md and "Self-test not run." in md
    assert "## What each feature needs" in md and "Needs the internet" in md and "Needs the local model" in md
    assert "not tested (self-test not run)" in md and "tested, passed" not in md
    rep = privacy_report.build_privacy_report(conn, env.settings, now=NOW, run_selftest=True)
    conn.close()
    if rep["selftest"]["ran"]:
        assert rep["tested_at"] == rep["selftest"]["ran_at"]
        md = privacy_report.render_markdown(rep)
        assert f"Self-test run {rep['tested_at']}" in md and "tested, passed" in md


def test_app_version_falls_back_to_pyproject(monkeypatch):
    import tomllib
    from importlib import metadata
    from pathlib import Path

    def missing(name):
        raise metadata.PackageNotFoundError(name)

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    expected = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    monkeypatch.setattr(metadata, "version", missing)
    assert privacy_report.app_version() == expected
