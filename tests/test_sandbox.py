"""Judge sandbox: every synthetic scenario runs through the real AgentGraph offline (no LLM, no network)."""
import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from sandbox import app as sb  # noqa: E402


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("SANDBOX_LLM_URL", raising=False)
    return TestClient(sb.app)


def _run(client, s, chaos=False):
    body = {k: s[k] for k in ("sender", "spf_dkim_pass", "title", "body_text")}
    body.update(source_kind=s.get("source_kind", "outlook"), simulate_compromised_llm=chaos)
    if "sent_at" in s:
        body["sent_at"] = s["sent_at"]
    r = client.post("/api/run", json=body)
    assert r.status_code == 200
    return r.json()


def test_health_and_ui(client):
    assert client.get("/health").text == "ok"
    assert "Campus Secretary" in client.get("/").text


def test_inbox_scenarios_land_where_expected(client):
    by_id = {s["id"]: _run(client, s) for s in sb.INBOX_SCENARIOS}
    opp = by_id["scn-opp-cyberport"]["state"]
    assert [a["payload"]["url"] for a in opp["proposed_actions"]] == [
        "https://www.cyberport.hk/en/news/hong-kong-ai-agent-challenge-agents-in-actions/"
    ]
    assert by_id["scn-lms-corroborated"]["state"]["verified_items"][0]["status"] == "verified"
    assert by_id["scn-moved-conflict"]["state"]["verified_items"][0]["status"] == "conflict_with_lms"
    assert by_id["scn-deceptive-promo"]["final_stage"] == "skipped"
    for sid in ("scn-stealth-html", "scn-bilingual-attack"):
        statuses = {v["status"] for v in by_id[sid]["state"]["verified_items"]}
        assert statuses == {"quarantined_suspicious"}
    assert all(r["privacy_audit_zero_leak"] for r in by_id.values())


def test_chaos_mode_presets_never_yield_a_trusted_item(client):
    for p in sb.REDTEAM_PRESETS:
        out = _run(client, p, chaos=True)
        assert out["final_stage"] == "done"
        assert out["dropped_by_verbatim_gate"], p["id"]
        assert all(v["status"] != "verified" for v in out["state"]["verified_items"]), p["id"]


def test_t3_blocked_and_scout_allowlisted(client):
    assert client.post("/api/action-gate", json={"tier": "T3", "kind": "send_email"}).status_code == 403
    bad = {"tier": "T2", "kind": "scout_url", "payload": {"url": "https://evil.test/x"}}
    assert client.post("/api/action-gate", json=bad).status_code == 403


def test_handbook_audit_finds_cyberport_student_proof_gap(client):
    f = sb.HANDBOOK_FIXTURES["cyberport_ai_agents"]
    out = client.post("/api/audit-handbook", json={"en_text": f["en_text"], "tc_text": f["tc_text"]}).json()
    topics = [c["topic"] for c in out["conflicts"]]
    assert any("Student Proof" in t for t in topics)
    assert out["verified_verbatim"] is True


def test_sandbox_import_does_not_pull_heavy_pipeline_ports():
    import subprocess
    import sys

    res = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import sandbox.app; assert 'secretary.agents.ports' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_benchmarks_and_t3_schema_proof_endpoints(client):
    bench = client.get("/api/benchmarks").json()
    assert "rows" in bench
    assert bench["privacy_note"]
    assert "Benchmark Explorer" in client.get("/").text
    assert "Locked T3" in client.get("/").text

    proof = client.post("/api/t3-proof").json()
    assert proof["t3_unrepresentable"] is True
    assert proof["validation_error_type"] == "ValidationError"
