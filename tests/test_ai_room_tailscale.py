"""Offline unit tests for read-only Tailscale status checker."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from starlette.testclient import TestClient

from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.friends.tailscale_check import check_tailscale


def _fake_runner(status_payload: dict | None, funnel_out: str = "No serve config", funnel_rc: int = 0):
    def _run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if "status" in cmd and "--json" in cmd:
            if status_payload is None:
                return subprocess.CompletedProcess(cmd, 1, "", "not running")
            return subprocess.CompletedProcess(cmd, 0, json.dumps(status_payload), "")
        if "funnel" in cmd and "status" in cmd:
            return subprocess.CompletedProcess(cmd, funnel_rc, funnel_out, "")
        raise AssertionError(f"Unexpected non-read-only command: {cmd}")

    return _run


def test_tailscale_not_installed() -> None:
    res = check_tailscale(port=8771, bin_path="", run_fn=_fake_runner(None))
    assert res["installed"] is False
    assert res["https_enabled"] is False
    assert res["open_cmd"] == "tailscale funnel --bg 8771"


def test_magic_dns_on_but_https_cert_domains_empty() -> None:
    payload = {
        "BackendState": "Running",
        "Self": {"DNSName": "boscoleung.tailb91822.ts.net.", "Capabilities": ["https://tailscale.com/cap/is-admin"]},
        "CertDomains": None,
    }
    res = check_tailscale(port=8771, bin_path="tailscale", run_fn=_fake_runner(payload))
    assert res["installed"] is True
    assert res["running"] is True
    assert res["magic_dns"] is True
    assert res["dns_name"] == "boscoleung.tailb91822.ts.net"
    assert res["https_enabled"] is False
    assert res["funnel_active"] is False
    assert "CertDomains is empty" in res["summary"]
    assert res["mcp_url"] == "https://boscoleung.tailb91822.ts.net/mcp"


def test_ready_and_funnel_active() -> None:
    payload = {
        "BackendState": "Running",
        "Self": {"DNSName": "boscoleung.tailb91822.ts.net.", "Capabilities": ["https://tailscale.com/cap/funnel"]},
        "CertDomains": ["boscoleung.tailb91822.ts.net"],
    }
    res_ready = check_tailscale(port=8771, bin_path="tailscale", run_fn=_fake_runner(payload, "No serve config"))
    assert res_ready["https_enabled"] is True
    assert res_ready["funnel_allowed"] is True
    assert res_ready["funnel_active"] is False
    assert "tailscale funnel --bg 8771" in res_ready["summary"]

    res_open = check_tailscale(
        port=8771,
        bin_path="tailscale",
        run_fn=_fake_runner(payload, "https://boscoleung.tailb91822.ts.net (Funnel on)\n|-- / proxy http://127.0.0.1:8771"),
    )
    assert res_open["funnel_active"] is True
    assert "Funnel is open!" in res_open["summary"]


def test_tailscale_status_endpoint(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "ts_route.db"
    settings = Settings(db_path=db_path, llm_base_url="http://127.0.0.1:1/v1", _env_file=None)
    monkeypatch.setattr(
        "secretary.friends.tailscale_check.check_tailscale",
        lambda *, port=8771: {"installed": True, "https_enabled": False, "summary": "ok", "steps": [], "port": port},
    )
    app = create_dashboard_app(db_path, settings=settings)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        r = client.get("/api/ai-groups/tailscale-status")
        assert r.status_code == 200
        assert r.json()["installed"] is True
