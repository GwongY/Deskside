"""Phase 9: AXON-style local workstation dashboard (offline: FastAPI TestClient, no model, no network)."""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from secretary.dashboard.page import page_html
from secretary.agents.graph import AgentGraph, NodeSpec
from secretary.agents.state import AgentStage, AgentState, RawDocument, SourceKind
from secretary.config import Settings
from secretary.dashboard import events as ev
from secretary.dashboard import finance_adapter
from secretary.dashboard.app import STATIC_DIR, assert_loopback_bind, create_dashboard_app, scope_is_loopback
from secretary.store import repo
from secretary.store.db import connect

ROOT = Path(__file__).resolve().parents[1]
LOCAL = "http://127.0.0.1:8765"
FORBIDDEN_EVENT_KEYS = {"body", "body_text", "text", "quote", "evidence_quote", "title", "sender", "name",
                        "amount", "merchant", "subject", "description", "payload"}


def _load_seed():
    spec = importlib.util.spec_from_file_location("seed_sim_workstation", ROOT / "scripts" / "seed_sim_workstation.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["seed_sim_workstation"] = mod
    spec.loader.exec_module(mod)
    return mod


def fake_doctor(_settings):
    return {
        "model_server": {"local_only": True, "reachable": True, "endpoint": "x", "model": "m"},
        "gpu": {"available": False},
        "chrome_cdp": {"reachable": False, "endpoint": "x"},
        "env_safety": {"env_exists": True, "env_gitignored": True},
        "sqlite": {"schema_ok": True, "fts5_ok": True, "audit_chain_ok": True, "audit_chain_entries": 0},
    }


def fake_gpu():
    return {"available": True, "gpu": "Fake GPU", "used_mb": 1024, "total_mb": 8192}


@pytest.fixture
def seeded(tmp_path):
    seed = _load_seed()
    db = tmp_path / "sim_workstation.db"
    drop = tmp_path / "sim_vault_drop"
    seed.seed(db, drop)
    return db, drop


@pytest.fixture
def bus():
    b = ev.EventBus()
    yield b
    b.reset()


@pytest.fixture
def client(seeded, bus):
    db, _ = seeded
    settings = Settings(db_path=db, data_label="simulated")
    app = create_dashboard_app(db, settings=settings, bus=bus, doctor_fn=fake_doctor, gpu_fn=fake_gpu,
                               dev_repo=ROOT, telemetry_interval=0.05)
    return TestClient(app, base_url=LOCAL, client=("127.0.0.1", 50000))


# ---------------------------------------------------------------- loopback enforcement

def test_bind_refuses_non_loopback_hosts():
    for bad in ("0.0.0.0", "192.168.1.5", "example.com", ""):
        with pytest.raises(ValueError):
            assert_loopback_bind(bad)
    for good in ("127.0.0.1", "localhost", "::1"):
        assert_loopback_bind(good)


def test_requests_from_non_loopback_peer_or_host_are_rejected(seeded, bus):
    db, _ = seeded
    app = create_dashboard_app(db, settings=Settings(db_path=db), bus=bus, doctor_fn=fake_doctor, gpu_fn=fake_gpu)
    remote = TestClient(app, base_url=LOCAL, client=("203.0.113.9", 4444))
    assert remote.get("/health").status_code == 403
    assert remote.get("/api/telemetry").status_code == 403
    rebinding = TestClient(app, base_url="http://evil.example:8765", client=("127.0.0.1", 4444))
    assert rebinding.get("/health").status_code == 403
    ok = TestClient(app, base_url=LOCAL, client=("127.0.0.1", 4444))
    assert ok.get("/health").status_code == 200
    # cross-origin websocket (browser page on another site) is refused
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with ok.websocket_connect("/ws/telemetry", headers={"origin": "http://evil.example"}):
            pass
    with pytest.raises(WebSocketDisconnect):
        with remote.websocket_connect("/ws/graph"):
            pass


def test_scope_helper_checks_ipv6_and_origin():
    base = {"type": "http", "client": ("::1", 1), "headers": [(b"host", b"[::1]:8765")]}
    assert scope_is_loopback(base)
    base["headers"].append((b"origin", b"http://localhost:8765"))
    assert scope_is_loopback(base)
    base["headers"][-1] = (b"origin", b"http://evil.example")
    assert not scope_is_loopback(base)


# ---------------------------------------------------------------- REST shapes

def test_rest_endpoints_return_expected_shapes(client):
    health = client.get("/health").json()
    assert {k: health[k] for k in ("status", "bind")} == {"status": "ok", "bind": "127.0.0.1"}
    assert health["data_label"] in ("real", "simulated")  # the UI shows the sandbox button only when simulated
    nodes = client.get("/api/nodes").json()
    assert {n["id"] for n in nodes["nodes"]} >= {"inbox", "calendar", "finance", "dev", "memory", "ingest",
                                                    "triage", "extract", "verify", "commit", "quarantine"}
    inbox = client.get("/api/inbox").json()
    assert inbox["raw_items"] >= 6 and isinstance(inbox["recent"], list)
    assert all("suspicious" not in r and "evidence_quote" not in r for r in inbox["recent"])
    cal = client.get("/api/calendar").json()
    assert cal["upcoming"] and len(cal["clashes"]) == 1
    q = client.get("/api/quarantine").json()
    assert len(q["items"]) == 1 and "Phishing" in q["items"][0]["title"]
    pipe = client.get("/api/pipeline").json()
    assert {s["stage"] for s in pipe["stages"]} >= {"ingest", "triage", "extract", "verify", "commit"}
    assert pipe["dead_letters"] == 1
    dev = client.get("/api/dev").json()
    assert dev["is_git_repo"] in (True, False) and "todo_count" in dev and "path" not in dev
    mem = client.get("/api/memory").json()
    assert mem == {"indexed_notes": 0, "index_present": False, "search_endpoint": "/api/notes?q="}
    assert client.get("/api/notes", params={"q": "anything"}).json() == {"query": "anything", "hits": []}
    traces = client.get("/api/traces").json()
    assert traces["chain_valid"] is True and traces["total_entries"] > 20


def test_notes_search_uses_notes_cortex(seeded, bus, tmp_path):
    from secretary.collectors import notes_cortex

    db, _ = seeded
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "a.md").write_text("# Synthetic Note\nthe quokka study plan\n", encoding="utf-8")
    conn = connect(db)
    notes_cortex.index_notes(conn, notes)
    conn.close()
    app = create_dashboard_app(db, settings=Settings(db_path=db), bus=bus, doctor_fn=fake_doctor, gpu_fn=fake_gpu)
    c = TestClient(app, base_url=LOCAL, client=("127.0.0.1", 1))
    assert c.get("/api/memory").json()["indexed_notes"] == 1
    hits = c.get("/api/notes", params={"q": "quokka"}).json()["hits"]
    assert len(hits) == 1 and hits[0]["title"] == "Synthetic Note"


def test_telemetry_rest_matches_required_keys(client):
    t = client.get("/api/telemetry").json()
    _assert_telemetry(t)


def _assert_telemetry(t):
    for key in ("status", "hkt", "hkt_time", "systems", "localhost", "gpu", "model", "audit", "counters", "t3",
                "data_label"):
        assert key in t, key
    assert t["status"]["state"] in ("STANDING BY", "ACTIVE")
    assert t["systems"] == {"linked": 3, "total": 5, "checks": {
        "model_server": True, "gpu": False, "chrome_cdp": False, "env_guard": True, "sqlite": True}}
    assert t["gpu"] == {"name": "Fake GPU", "used_mb": 1024, "total_mb": 8192}
    assert re.fullmatch(r"[0-9a-f]{64}", t["audit"]["head"]) and t["audit"]["chain_valid"] is True
    assert t["audit"]["head_short"] == t["audit"]["head"][:12]
    c = t["counters"]
    assert c["t2_pending"] == 2 and c["quarantined"] == 1 and c["t0_executed"] > 0 and c["t1_executed"] > 0
    assert t["t3"] == {"locked": True, "label": "T3 PAYMENTS / PORTALS", "state": "UNIMPLEMENTED"}
    assert t["data_label"] == "SIMULATED"
    assert t["localhost"]["bind"] == "127.0.0.1"


def test_gpu_missing_degrades_to_none(seeded, bus):
    db, _ = seeded
    app = create_dashboard_app(db, settings=Settings(db_path=db), bus=bus, doctor_fn=fake_doctor,
                               gpu_fn=lambda: {"available": False, "detail": "nvidia-smi not found"})
    t = TestClient(app, base_url=LOCAL, client=("127.0.0.1", 1)).get("/api/telemetry").json()
    assert t["gpu"] is None


# ---------------------------------------------------------------- websockets

def test_ws_telemetry_sends_frame_with_required_keys_and_t3_lock(client):
    with client.websocket_connect("/ws/telemetry") as ws:
        frame = json.loads(ws.receive_text())
        _assert_telemetry(frame)
        assert frame["t3"]["locked"] is True
        second = json.loads(ws.receive_text())  # keeps streaming
        assert second["type"] == "telemetry"


def test_ws_graph_relays_published_event_and_strips_forbidden_fields(client, bus):
    with client.websocket_connect("/ws/graph") as ws:
        hello = json.loads(ws.receive_text())
        assert hello["type"] == "hello" and any(n["id"] == "quarantine" for n in hello["nodes"])
        assert hello["backlog"]  # recent audit_chain rows of the seeded DB
        bus.publish(node="extract", status="running", run_id="run-xyz", tier="T0",
                    counts={"candidates": 2, "items": 1},
                    body_text="SECRET MAIL BODY", evidence_quote="a quote", sender="Dr. Real Person",
                    merchant="SIM CAFE", amount=12.5, title="Quiz")
        got = None
        for _ in range(20):
            msg = json.loads(ws.receive_text())
            if msg.get("source") == "bus":
                got = msg
                break
        assert got is not None
        assert got["node"] == "extract" and got["status"] == "running" and got["counts"] == {"candidates": 2, "items": 1}
        assert got["ts"] and got["seq"] >= 1 and got["tier"] == "T0"
        assert not (FORBIDDEN_EVENT_KEYS & set(got))
        assert "SECRET" not in json.dumps(got) and "Dr. Real" not in json.dumps(got)


def test_event_sanitizer_allowlist_and_unknown_node():
    assert ev.sanitize_event({"node": "not_a_node", "status": "ok"}) is None
    out = ev.sanitize_event({"node": "sqlite_commit", "status": "weird", "counts": {"items": 3, "secret": 9, "x": "a"},
                             "run_id": "r1; DROP", "latency_ms": "no"})
    assert out["node"] == "commit" and out["status"] == "ok" and out["counts"] == {"items": 3}
    assert out["latency_ms"] is None and " " not in out["run_id"] and ";" not in out["run_id"]
    assert set(out) == {"type", "ts", "run_id", "node", "status", "tier", "latency_ms", "counts", "error_type", "source"}


def test_graph_polling_fallback_endpoint(client, bus):
    first = client.get("/api/graph/events").json()
    assert first["last_chain"] > 0 and first["events"]
    assert all(not (FORBIDDEN_EVENT_KEYS & set(e)) for e in first["events"])
    bus.publish(node="verify", status="ok", run_id="live-1", counts={"verified": 1})
    again = client.get("/api/graph/events", params={"since_seq": 0, "since_chain": first["last_chain"]}).json()
    assert [e["node"] for e in again["events"] if e["source"] == "bus"] == ["verify"]
    assert again["last_seq"] == 1


# ---------------------------------------------------------------- AgentGraph hook

def _tiny_graph():
    def mk(stage, nxt):
        return NodeSpec(stage=stage, name=f"n_{stage.value}", handler=lambda s, nxt=nxt: (s, nxt),
                        allowed_next=frozenset({nxt}))

    return AgentGraph([mk(AgentStage.INGEST, AgentStage.TRIAGE), mk(AgentStage.TRIAGE, AgentStage.DONE)])


def _state():
    doc = RawDocument(raw_item_id=1, source_kind=SourceKind.OUTLOOK, external_id="x", content_hash="h" * 16,
                      sent_at="2026-12-01T00:00:00+08:00", title="PRIVATE TITLE", body_text="PRIVATE BODY")
    return AgentState(run_id="run-hook-1", doc=doc)


def test_graph_hook_is_noop_without_dashboard_and_publishes_with_one():
    ev.default_bus.reset()
    try:
        _tiny_graph().run(_state())  # disabled bus: must not buffer anything
        assert ev.default_bus.recent() == []
        ev.default_bus.enable()
        _tiny_graph().run(_state())
        events = ev.default_bus.recent()
        assert [(e["node"], e["status"]) for e in events] == [
            ("ingest", "running"), ("ingest", "ok"), ("triage", "running"), ("triage", "ok")]
        blob = json.dumps(events)
        assert "PRIVATE" not in blob
        assert all(not (FORBIDDEN_EVENT_KEYS & set(e)) for e in events)
    finally:
        ev.default_bus.reset()


def test_graph_hook_reports_dead_letter():
    ev.default_bus.reset()
    ev.default_bus.enable()
    try:
        def boom(_s):
            raise SecurityError_like()

        class SecurityError_like(Exception):
            pass

        g = AgentGraph([NodeSpec(stage=AgentStage.INGEST, name="n_ingest", handler=boom,
                                 allowed_next=frozenset({AgentStage.DONE}))])
        out = g.run(_state())
        assert out.stage == AgentStage.DEAD_LETTER
        statuses = [(e["node"], e["status"], e["error_type"]) for e in ev.default_bus.recent()]
        assert ("ingest", "dead_letter", "SecurityError_like") in statuses
    finally:
        ev.default_bus.reset()


def test_active_node_tracking(bus):
    bus.enable()
    assert bus.active_node() is None
    bus.publish(node="triage", status="running", run_id="r")
    assert bus.active_node() == "triage"
    bus.publish(node="triage", status="ok", run_id="r")
    assert bus.active_node() is None


# ---------------------------------------------------------------- finance adapter

def test_finance_adapter_not_configured_when_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "secretary.pipeline.finance", None)  # import raises ImportError
    panel = finance_adapter.get_finance_panel(SimpleNamespace())
    assert panel["configured"] is False and panel["read_only"] is True and "FINANCE VAULT" in panel["label"]


def test_finance_adapter_missing_function_and_failing_function(monkeypatch):
    mod = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "secretary.pipeline.finance", mod)
    assert finance_adapter.get_finance_panel(SimpleNamespace())["configured"] is False
    mod.dashboard_summary = lambda settings, conn=None: (_ for _ in ()).throw(RuntimeError("boom with /secret/path"))
    panel = finance_adapter.get_finance_panel(SimpleNamespace())
    assert panel["configured"] is False and "/secret/path" not in json.dumps(panel)


def test_finance_adapter_scrubs_transaction_level_keys(monkeypatch):
    mod = SimpleNamespace(dashboard_summary=lambda settings, conn=None: {
        "txn_count": 3, "transactions": [{"merchant": "X"}], "categories": {"food": 1.0},
        "accounts": [{"label": "SIM ****0001", "merchant": "leak"}]})
    monkeypatch.setitem(sys.modules, "secretary.pipeline.finance", mod)
    panel = finance_adapter.get_finance_panel(SimpleNamespace())
    assert panel["configured"] is True
    assert "transactions" not in panel["summary"] and "merchant" not in json.dumps(panel)
    assert panel["summary"]["txn_count"] == 3


def test_finance_endpoint_degrades_gracefully(client):
    body = client.get("/api/finance").json()
    assert set(body) >= {"configured", "label", "read_only"}
    assert body["read_only"] is True


# ---------------------------------------------------------------- static page

def test_index_has_no_external_resources_and_escapes_data(client):
    html = page_html()
    assert not re.search(r"""(?:src|href|action)\s*=\s*["']\s*(?:https?:)?//""", html, re.I)
    assert not re.search(r"https?://", html)  # no network URL of any kind
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert banned not in html, banned
    assert "<link" not in html.lower()
    assert re.search(r"<script(?![^>]*\bsrc=)", html)
    csp = re.search(r'Content-Security-Policy" content="([^"]+)"', html).group(1)
    assert csp.startswith("default-src 'none'") and "font-src 'self'" in csp
    assert "img-src 'self' data:" in csp and "form-action 'none'" in csp and "base-uri 'none'" in csp
    assert "connect-src 'self' ws://127.0.0.1:* ws://localhost:*" in csp
    served = client.get("/").text
    assert served == html and "<title>Campus Secretary</title>" in served
    assert "Local Owner Diagnostics" not in html
    for label in ("Campus Secretary", "On this PC", "Sending email", "Only after you approve", "To Outlook Drafts only", "Paying and transfers",
                  "Not built in", "Test injection attack", "Expand live graph", "This PC only, 127.0.0.1",
                  "Quarantined", "Waiting for you", "Ask in English, 中文 or 廣東話", "Moving background", "tabindex"):
        assert label in html, label
    for gone in ("T3 LOCKED", "STANDING BY", "100% LOCALHOST", "DEV CORTEX", "MEMORY CORTEX"):
        assert gone not in html, gone
    assert "/fonts/NotoSansHK.woff2" in html


def test_index_follows_the_design_rules():
    html = page_html()
    css = html.split("<style>", 1)[1].split("</style>", 1)[0]
    sizes = [int(n) for n in re.findall(r"font-size:\s*(\d+)px", css)]
    assert sizes and min(sizes) >= 16  # 16 px is the floor for any text
    assert "italic" not in css and "uppercase" not in css and "letter-spacing:.1" not in css
    for value in re.findall(r"border-radius:\s*([^;}]+)", css):  # one radius: 14px, or a round mark
        assert all(tok in {"var(--r)", "inherit", "50%", "0"} for tok in value.split()), value
    assert "--r: 14px" in css
    assert "prefers-reduced-motion" in css and "prefers-color-scheme" in html and "focus-visible" in css
    assert "max-width: 879px" in css and "max-width: 1100px" in css
    # Full-height flex layout: hidden #codes-banner must not push <main class="view"> into an auto row.
    assert "grid-template-rows: 80px auto minmax(0, 1fr)" not in css
    assert ".app { position: relative; z-index: 1; height: 100vh; display: flex; flex-direction: column;" in css
    assert ".view { flex: 1 1 0; min-height: 0; }" in css
    for hash_route in ("home", "schedule", "vault", "settings", "graph"):
        assert f'data-view="{hash_route}"' in html or hash_route == "graph"
    assert "WebGL" in html or "webgl2" in html


def test_home_and_sandbox_endpoints_are_wired_in_the_page():
    html = page_html()
    for path in ("/api/home", "/api/sandbox/test-attack", "/api/ag-ui", "/api/approvals/confirm", "/ws/telemetry",
                 "/ws/graph", "/api/graph/events", "/api/telemetry"):
        assert path in html, path
    for token_field in ("token_id", "signature", "action_type", "target", "arguments", "diff_acknowledged"):
        assert token_field in html
    for wording in ("I checked it", "Nothing was done", "Not sent. Paste it into Outlook yourself.", "Copy draft",
                    "Send this email from Outlook", "T2S", "Caught at"):
        assert wording in html, wording


# ---------------------------------------------------------------- seed script

def test_seed_writes_only_synthetic_data_to_tmp_path(tmp_path):
    seed = _load_seed()
    db, drop = tmp_path / "sim.db", tmp_path / "sim_vault_drop"
    counts = seed.seed(db, drop)
    assert counts["items"] == 6 and counts["csv_files"] == 3
    conn = connect(db)
    try:
        labels = {r[0] for r in conn.execute("SELECT DISTINCT label FROM raw_item")}
        assert labels == {"simulated"}
        assert conn.execute("SELECT COUNT(*) FROM item WHERE suspicious = 1").fetchone()[0] == 1
        assert repo.verify_audit_chain(conn)[0] is True
        blob = " ".join(str(tuple(r)) for r in conn.execute("SELECT title, body_text, external_id FROM raw_item"))
    finally:
        conn.close()
    assert "SIM" in blob and not re.search(r"@(?!sim\.invalid)\w+\.\w+", blob)
    files = sorted(drop.glob("*.csv"))
    assert len(files) == 3
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert "FAKE BANK OF NOWHERE (SIMULATED)" in text and re.search(r"\*{4}\d{4}", text)
        assert not re.search(r"\b\d{8,}\b", text)  # no long (real-looking) account numbers


def test_seed_refuses_real_db_paths_and_real_data(tmp_path):
    seed = _load_seed()
    for bad in (ROOT / "data" / "secretary.db", tmp_path / "secretary.db", Path("data/secretary.db")):
        with pytest.raises(seed.RefusedPath):
            seed.check_db_path(bad)
    assert seed.main(["--db", str(tmp_path / "secretary.db"), "--drop-dir", str(tmp_path / "sim_drop")]) == 2
    assert not (tmp_path / "secretary.db").exists()
    with pytest.raises(seed.RefusedPath):
        seed.check_drop_dir(tmp_path / "vault_drop")  # must be named sim*
    # a DB holding a real raw_item is never overwritten
    other = tmp_path / "other.db"
    conn = connect(other)
    sid = repo.upsert_source(conn, "outlook", "real mail")
    repo.insert_raw_item(conn, source_id=sid, external_id="e", title="t", body_text="b", url=None,
                         fetched_at=datetime.now(timezone.utc), label="real")
    conn.close()
    with pytest.raises(seed.RefusedPath):
        seed.check_db_path(other)
    assert time.time() > 0
