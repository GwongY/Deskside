"""Setup checklist: order, states, no secrets, no probes in the public sandbox."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from secretary.dashboard.app import create_dashboard_app
from secretary.dashboard.setup_status import setup_status
from secretary.store import repo
from secretary.store.db import connect
from test_email_send import _settings

IDS = ["model", "gmail", "school", "lms", "email_send", "discord", "timetable", "study_plan", "triage_labels", "notes"]
NOW = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)


def _by_id(res):
    return {c["id"]: c for c in res["checks"]}


def test_every_check_in_order_with_the_expected_shape(tmp_path: Path):
    db = tmp_path / "s.db"
    conn = connect(db)
    calls: list[tuple[str, int]] = []
    res = setup_status(_settings(db, tmp_path, email_send_mode="drafts"), conn,
                       tcp_probe=lambda h, p: calls.append((h, p)) or True)
    assert [c["id"] for c in res["checks"]] == IDS
    assert all(set(c) == {"id", "label", "state", "detail", "fix", "essential"} for c in res["checks"])
    assert all(c["state"] in ("ok", "warn", "off") for c in res["checks"])
    by = _by_id(res)
    assert by["model"]["state"] == "ok" and by["lms"]["state"] == "ok"
    assert calls == [("127.0.0.1", 8080), ("127.0.0.1", 9333)]
    assert by["email_send"] == {**by["email_send"], "state": "ok", "detail": "Drafts only"}
    assert by["gmail"]["state"] == "warn" and by["gmail"]["fix"] == "Settings -> Mail account: press Use Outlook"
    assert by["discord"]["state"] == "off" and by["timetable"]["state"] == "warn"
    assert by["study_plan"]["state"] == "off"
    assert by["triage_labels"]["state"] == "warn"
    assert by["triage_labels"]["fix"] == "Review skipped mail in Settings to add labels"


def test_states_follow_settings_and_data(tmp_path: Path):
    db = tmp_path / "s.db"
    conn = connect(db)
    s = _settings(db, tmp_path, email_send_mode="send", llm_base_url="http://example.com/v1",
                  gmail_address="a@b.c", gmail_app_password="pw", discord_bot_token="tok")
    res = _by_id(setup_status(s, conn, tcp_probe=lambda h, p: False))
    assert res["model"]["state"] == "warn" and res["model"]["fix"] == "Set the AI address back to this PC in Advanced settings"
    assert res["lms"]["state"] == "warn"
    assert res["email_send"]["detail"] == "Sends after your approval"
    assert res["gmail"]["state"] == "ok" and res["discord"]["state"] == "ok"
    from secretary.config import Settings

    default_s = _by_id(setup_status(Settings(_env_file=None, db_path=db), conn, tcp_probe=lambda h, p: False))
    assert default_s["email_send"]["state"] == "ok" and default_s["email_send"]["detail"] == "Drafts only"


def test_labels_count_towards_the_checklist(tmp_path: Path):
    db = tmp_path / "s.db"
    conn = connect(db)
    sid = repo.upsert_source(conn, "outlook", "outlook:x@y.z")
    for i in range(40):
        rid, _ = repo.insert_raw_item(conn, source_id=sid, external_id=f"e{i}", title=f"t{i}", body_text="b",
                                      url=None, fetched_at=NOW, label="simulated")
        repo.mark_filtered(conn, rid, "commercial_sender")
        repo.label_skip(conn, rid, "correct_skip", now=NOW)
    res = _by_id(setup_status(_settings(db, tmp_path), conn, tcp_probe=lambda h, p: True))
    assert res["triage_labels"]["state"] == "ok" and res["triage_labels"]["detail"].startswith("40 label")


def test_endpoint_leaks_no_secrets_or_paths(tmp_path: Path):
    db = tmp_path / "s.db"
    connect(db).close()
    s = _settings(db, tmp_path, gmail_address="owner-secret@example.com",
                  gmail_app_password="APP-PASSWORD-123", discord_bot_token="DISCORD-TOKEN-456")
    c = TestClient(create_dashboard_app(db, settings=s, llm=None))
    r = c.get("/api/setup-status")
    assert r.status_code == 200
    assert [x["id"] for x in r.json()["checks"]] == IDS
    text = json.dumps(r.json())
    for secret in ("owner-secret@example.com", "APP-PASSWORD-123", "DISCORD-TOKEN-456",
                   str(tmp_path), "127.0.0.1", "9333", "8080"):
        assert secret not in text


def test_public_sandbox_skips_the_probes(tmp_path: Path):
    db = tmp_path / "sim.db"
    connect(db).close()
    s = _settings(db, tmp_path, email_send_mode="off", outlook_send_account="")
    probed: list = []
    conn = connect(db)
    res = _by_id(setup_status(s, conn, tcp_probe=lambda h, p: probed.append(1) or True, sandbox_public=True))
    assert probed == []
    for k in ("model", "lms"):
        assert res[k]["state"] == "off" and res[k]["detail"] == "Not checked in the public sandbox"
    c = TestClient(create_dashboard_app(db, settings=s, llm=None, sandbox_public=True))
    body = c.get("/api/setup-status").json()
    assert {x["id"]: x for x in body["checks"]}["model"]["state"] == "off"


def test_outlook_on_the_web_counts_as_mail_set_up(tmp_path):
    """Dec 21: Outlook read in Agent Chrome is mail set up, with no Gmail or app password."""
    from datetime import datetime, timezone

    from secretary.collectors import sites
    from secretary.config import Settings
    from secretary.dashboard.setup_status import setup_status
    from secretary.store.db import connect

    conn = connect(tmp_path / "s.db")
    p = sites.preset("Outlook")
    repo.add_site(conn, sites.new_site(name=p["label"], start_url=p["start_url"], kind=p["kind"],
                                       signin_hosts=p["signin_hosts"]), now=datetime.now(timezone.utc))
    st = setup_status(Settings(_env_file=None, gmail_address="", gmail_app_password=""), conn,
                      tcp_probe=lambda h, p: False)
    mail = next(c for c in st["checks"] if c["id"] == "gmail")
    assert mail["state"] == "ok" and "Outlook" in mail["detail"]
