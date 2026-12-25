"""A2/A3/A4/A5 of docs/PRIVACY_PROOF_SPEC.md: outbound guard, Discord detail, privacy report. Offline."""
from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from helpers import NOW, TZ
from secretary.dashboard.page import page_html
from secretary import mydata, privacy_report
from secretary.bot import commands, messages
from secretary.chat.intents import SetDiscordDetailIntent, detect_discord_detail
from secretary.compliance import build_compliance_report
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.safety import egress, outbound
from secretary.store import finance_db, repo
from secretary.store.db import connect

HDR = {"X-Secretary-Request": "1"}
HKID = "A123456(3)"


def settings_for(tmp_path: Path, **kw) -> Settings:
    base = dict(db_path=tmp_path / "s.db", finance_db_path=tmp_path / "f.db", data_label="simulated",
                notes_dir=tmp_path / "MyNotes")
    base.update(kw)
    return Settings(_env_file=None, **base)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCE_DB_ENCRYPT", "0")
    v = finance_db.connect(tmp_path / "f.db")
    finance_db.set_personal_detail(v, "hkid", HKID)
    yield v
    v.close()


# ---- A2 guard -------------------------------------------------------------------------------------

def test_stored_personal_detail_blocks_discord_but_only_warns_on_email(conn, vault):
    text = f"my id is {HKID.replace('(', ' ').replace(')', '')}"
    d = outbound.check_outbound(conn, vault, text, channel="discord")
    assert not d.ok and "personal_detail" in d.kinds and HKID not in " ".join(d.hits)
    e = outbound.check_outbound(conn, vault, text, channel="email")
    assert e.ok and e.warn


def test_shapes_and_clean_text(conn):
    assert not outbound.check_outbound(conn, None, "call me on 9123 4567", channel="discord").ok
    assert not outbound.check_outbound(conn, None, "card 4539 1488 0343 6467", channel="discord").ok
    assert outbound.check_outbound(conn, None, "3 deadlines in the next 48 hours", channel="discord").ok
    assert outbound.check_outbound(conn, None, "https://example.edu/apply/12345678", channel="scout_url").ok


def test_decoy_blocks_every_channel_including_email(conn):
    d = outbound.ensure_decoys(conn)
    for ch in ("discord", "email", "scout_url"):
        v = outbound.check_outbound(conn, None, f"hello {d['student_id']}", channel=ch)
        assert not v.ok and "decoy" in v.kinds
    assert not outbound.check_outbound(conn, None, f"mail {d['email']}", channel="email").ok


def test_canary_and_delimiters_block(conn):
    assert not outbound.check_outbound(conn, None, "<<<UNTRUSTED-abcdef012345 source=x>>>", channel="discord").ok
    assert not outbound.check_outbound(conn, None, "token CANARY-0123456789ab", channel="email").ok


def test_record_block_audits_channel_and_kinds_only(conn):
    fixed = {"student_id": "10987654D", "email": "decoy.fixed@campus-canary.invalid"}
    conn.execute(
        "INSERT OR REPLACE INTO setting(key, value) VALUES (?, ?)",
        (outbound.DECOY_SETTING, json.dumps(fixed)),
    )
    conn.commit()
    d = outbound.ensure_decoys(conn)
    assert d == fixed
    v = outbound.check_outbound(conn, None, d["student_id"], channel="discord")
    outbound.record_block(conn, "discord", v, now=NOW)
    row = conn.execute("SELECT detail FROM audit WHERE event = 'outbound_blocked'").fetchone()
    assert json.loads(row["detail"]) == {"channel": "discord", "kinds": ["decoy"]}
    assert d["student_id"] not in row["detail"]


def test_scout_run_is_blocked_on_a_decoy_in_the_link(conn):
    d = outbound.ensure_decoys(conn)
    v = outbound.check_outbound(conn, None, f"https://example.edu/?id={d['student_id']}", channel="scout_url")
    assert not v.ok


# ---- decoy stays invisible -----------------------------------------------------------------------

def test_decoy_is_planted_hidden_and_kept(conn, tmp_path):
    outbound.plant_decoy_message(conn, now=NOW)
    outbound.plant_decoy_message(conn, now=NOW)
    assert outbound.decoys_planted(conn)
    assert conn.execute("SELECT COUNT(*) FROM raw_item").fetchone()[0] == 1
    assert repo.list_sources(conn) == []
    assert repo.pending_raw_items(conn) == [] if hasattr(repo, "pending_raw_items") else True
    inv = mydata.inventory(conn, settings_for(tmp_path), None)
    assert inv["totals"]["messages"] == 0
    assert "decoy" not in json.dumps(inv).lower().replace("decoys", "")
    # retention never blanks the decoy body
    from secretary.compliance import prune_expired_raw_bodies

    prune_expired_raw_bodies(conn, retention_days=1, now=NOW + timedelta(days=400))
    assert outbound.decoys_planted(conn)


def test_decoy_not_in_export_or_home(tmp_path):
    settings = settings_for(tmp_path)
    conn = connect(settings.db_path)
    d = outbound.ensure_decoys(conn)
    outbound.plant_decoy_message(conn, now=NOW)
    conn.close()
    client = TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW))
    assert d["student_id"] not in client.get("/api/home").text
    assert d["student_id"] not in client.get("/api/timeline").text
    conn = connect(settings.db_path)
    export = mydata.build_export(conn, settings, None, now=NOW)
    assert d["student_id"] not in json.dumps(export, default=str)
    conn.close()


# ---- choke point ---------------------------------------------------------------------------------

def test_every_discord_send_goes_through_bot_send():
    bot_dir = Path(__file__).resolve().parents[1] / "secretary" / "bot"
    bad = []
    for path in bot_dir.glob("*.py"):
        if path.name == "send.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("send", "send_message")
                    and not (isinstance(node.func.value, ast.Name) and node.func.value.id == "out")):
                bad.append(f"{path.name}:{node.lineno}")
    assert not bad, f"direct sends outside bot/send.py: {bad}"


# ---- A3 Discord detail ---------------------------------------------------------------------------

def test_detect_discord_detail_patterns():
    assert detect_discord_detail("discord minimal") == SetDiscordDetailIntent(level="minimal")
    assert detect_discord_detail("make discord counts only") == SetDiscordDetailIntent(level="minimal")
    assert detect_discord_detail("discord full") == SetDiscordDetailIntent(level="full")
    assert detect_discord_detail("discord not minimal") == SetDiscordDetailIntent(level="full")
    assert detect_discord_detail("what is minimal?") is None
    assert detect_discord_detail("discord is nice") is None


def test_toggle_sets_and_audits(conn, tmp_path):
    s = settings_for(tmp_path)
    assert messages.detail_level(conn, s) == "full"
    commands.cmd_discord_detail(conn, "minimal", now=NOW)
    assert messages.detail_level(conn, s) == "minimal"
    row = conn.execute("SELECT detail FROM audit WHERE event = 'discord_detail'").fetchone()
    assert json.loads(row["detail"])["level"] == "minimal"
    with pytest.raises(ValueError):
        commands.cmd_discord_detail(conn, "loud", now=NOW)
    assert messages.detail_level(conn, settings_for(tmp_path, discord_detail="minimal")) == "minimal"


def test_minimal_digest_has_counts_and_no_titles(conn, add_item):
    add_item(title="Secret Project Report COMP9999", due=NOW + timedelta(hours=5))
    text = messages.build_minimal_digest(conn, now=NOW, tz=TZ)
    assert "1 deadline" in text and "COMP9999" not in text and "Secret" not in text
    assert "COMP9999" not in messages.build_minimal_weekly(conn, now=NOW, tz=TZ)
    assert "COMP9999" not in messages.build_minimal_alert("urgent", 1)


@pytest.mark.raw_client
def test_discord_detail_endpoints_and_sandbox(tmp_path):
    settings = settings_for(tmp_path)
    app = create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW)
    c = TestClient(app)
    assert c.get("/api/discord-detail").json()["level"] == "full"
    assert c.post("/api/discord-detail", json={"level": "minimal"}).status_code in (403, 400, 422)  # no guard header
    assert c.post("/api/discord-detail", json={"level": "minimal"}, headers=HDR).status_code == 200
    assert c.get("/api/discord-detail").json()["level"] == "minimal"
    assert c.post("/api/discord-detail", json={"level": "x"}, headers=HDR).status_code == 422
    sb = TestClient(create_dashboard_app(settings.db_path, settings=settings, sandbox_public=True))
    assert sb.get("/api/discord-detail").status_code == 403
    assert sb.get("/api/privacy-report").status_code == 403
    assert sb.post("/api/privacy-report/selftest", json={"confirm": True}, headers=HDR).status_code == 403


# ---- A4 privacy report ---------------------------------------------------------------------------

def test_empty_ledger_says_no_data_yet(conn):
    n = privacy_report.network_section(conn, now=NOW, days=7)
    assert n["has_data"] is False and "No data yet" in n["headline"] and n["unexpected_count"] is None


def test_unexpected_row_shows_in_headline(conn):
    conn.execute("INSERT INTO egress_event(hour, process, category, host, port, attempts, blocked) VALUES "
                 "(?, 'collect', 'unexpected', '203.0.113.5', 443, 2, 1)", (NOW.astimezone(timezone.utc).strftime("%Y-%m-%dT%H"),))
    conn.commit()
    n = privacy_report.network_section(conn, now=NOW, days=7)
    assert n["has_data"] and n["unexpected_count"] == 2 and "2" in n["headline"] and "Unexpected" in n["headline"]


def test_remote_resource_scan(tmp_path):
    assert privacy_report.remote_resources('<script src="https://cdn.example.com/x.js"></script>')
    assert privacy_report.remote_resources('<p>see https://example.com in text</p>') == []
    assert privacy_report.remote_resources(page_html()) == []


def test_static_check_fails_on_remote_resource(conn, tmp_path):
    page = tmp_path / "index.html"
    page.write_text('<script src="https://cdn.example.com/x.js"></script>', encoding="utf-8")
    checks = privacy_report.static_checks(conn, settings_for(tmp_path), index_html=page)
    by = {c["id"]: c for c in checks}
    assert by["no-remote-resource"]["status"] == "FAIL"


def test_selftest_runs_offline_with_zero_attempts(tmp_path):
    res = privacy_report.run_selftest(settings_for(tmp_path), now=NOW)
    assert res["label"] == "[Simulated]"
    if res["ran"]:
        assert res["attempted"] == 0 and res["passed"] == res["total"] and res["total"] >= 5
        # the control proves the zero means something: a deliberate outside connect was refused and counted
        assert res["control"]["blocked"] is True and res["control"]["attempts"] == 1
        assert "NOT blocked" not in res["headline"]
    else:
        assert "not run" in res["headline"].lower()


def test_control_probe_reports_a_scope_that_does_not_hold(monkeypatch):
    from secretary.safety import egress

    class Leaky:  # a scope that neither blocks nor counts
        def __enter__(self):
            return egress.ScopeLedger()

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(egress, "offline_scope", Leaky)
    monkeypatch.setattr(privacy_report, "CONTROL_ADDRESS", ("127.0.0.1", 9))  # refused locally, never leaves
    c = privacy_report._control_probe()
    assert c["blocked"] is False and "NOT blocked" in c["detail"]


@pytest.mark.raw_client
def test_privacy_report_endpoint_and_selftest_guard(tmp_path):
    settings = settings_for(tmp_path)
    c = TestClient(create_dashboard_app(settings.db_path, settings=settings, now_fn=lambda: NOW))
    d = c.get("/api/privacy-report").json()
    assert d["network"]["has_data"] is False and d["selftest"] is None and d["static_checks"]
    assert c.post("/api/privacy-report/selftest", json={"confirm": True}).status_code in (400, 403)
    assert c.post("/api/privacy-report/selftest", json={"confirm": False}, headers=HDR).status_code == 400
    md = privacy_report.render_markdown(d)
    assert "Network ledger" in md


# ---- A5 compliance -------------------------------------------------------------------------------

def _net(conn, now=NOW):
    r = build_compliance_report(conn, Settings(_env_file=None), now=now)
    return r, {c["id"]: c for c in r["checks"]}["NET-EGRESS"]


def test_compliance_network_check_states(conn):
    report, chk = _net(conn)
    assert chk["passed"] is None and "No data yet" in chk["evidence"]
    assert "/" in report["score"] and report["score"].split("/")[1] == str(len(report["checks"]) - 1)
    hour = NOW.astimezone(timezone.utc).strftime("%Y-%m-%dT%H")
    conn.execute("INSERT INTO egress_event(hour, process, category, host, port, attempts, blocked) "
                 "VALUES (?, 'bot', 'loopback', '127.0.0.1', 8080, 5, 0)", (hour,))
    conn.commit()
    assert _net(conn)[1]["passed"] is True
    conn.execute("INSERT INTO egress_event(hour, process, category, host, port, attempts, blocked) "
                 "VALUES (?, 'bot', 'unexpected', '203.0.113.5', 443, 1, 1)", (hour,))
    conn.commit()
    assert _net(conn)[1]["passed"] is False
