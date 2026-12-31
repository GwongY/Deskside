"""Offline tests for the local-first MCP client (secretary/mcp_client.py) and /api/connectors routes."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from secretary import mcp_client
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.store.db import connect

NOW = datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc)
HDR = {"X-Secretary-Request": "1"}


@pytest.mark.parametrize("name,desc,expected", [
    ("get_messages", "Read inbox messages", "T0"),
    ("list_events", "List calendar events", "T0"),
    ("search_notes", "Search local notes", "T0"),
    ("create_draft", "Save an email draft", "T2"),
    ("add_event", "Create a calendar event", "T2"),
    ("delete_email", "Delete a message", "T3"),
    ("send_payment", "Pay an invoice", "T3"),
    ("run_shell", "Run a shell command", "T3"),
    ("get_secret", "Fetch stored token", "T3"),
])
def test_classify_tool_tiers(name: str, desc: str, expected: str) -> None:
    assert mcp_client.classify_tool(name, desc) == expected


def test_validate_connector_enforces_loopback_and_safe_stdio() -> None:
    ok_stdio = mcp_client.validate_connector({
        "name": "Gmail (MCP)",
        "transport": "stdio",
        "command": ["npx", "-y", "@gongrzhe/server-gmail-autoauth-mcp"],
    })
    assert ok_stdio["transport"] == "stdio" and ok_stdio["command"][0] == "npx"

    ok_http = mcp_client.validate_connector({
        "name": "Local server",
        "transport": "http",
        "url": "http://127.0.0.1:8000/mcp",
    })
    assert ok_http["url"] == "http://127.0.0.1:8000/mcp"

    with pytest.raises(mcp_client.ConnectorError):
        mcp_client.validate_connector({
            "name": "Remote",
            "transport": "http",
            "url": "https://evil.example/mcp",
        })

    with pytest.raises(mcp_client.ConnectorError):
        mcp_client.validate_connector({
            "name": "Bad cmd",
            "transport": "stdio",
            "command": ["cmd;rm"],
        })


class _FakeSession:
    async def list_tools(self):
        return SimpleNamespace(tools=[
            SimpleNamespace(name="list_messages", description="List recent mail"),
            SimpleNamespace(name="create_draft", description="Draft a reply"),
            SimpleNamespace(name="delete_message", description="Delete mail permanently"),
        ])

    async def call_tool(self, tool_name: str, arguments: dict):
        return SimpleNamespace(
            isError=False,
            content=[SimpleNamespace(text=f"result for {tool_name} ({arguments})")],
        )


@asynccontextmanager
async def _fake_session_factory():
    yield _FakeSession()


def test_list_tools_and_call_tool_gating() -> None:
    conn_cfg = {"name": "TestMCP", "transport": "stdio", "command": ["echo", "ok"]}
    tools = asyncio.run(mcp_client.list_tools(conn_cfg, session_factory=_fake_session_factory))
    assert [(t["name"], t["tier"]) for t in tools] == [
        ("list_messages", "T0"),
        ("create_draft", "T2"),
        ("delete_message", "T3"),
    ]

    with pytest.raises(PermissionError, match="T3"):
        asyncio.run(mcp_client.call_tool(conn_cfg, "delete_message", session_factory=_fake_session_factory))

    with pytest.raises(PermissionError, match="T2"):
        asyncio.run(mcp_client.call_tool(conn_cfg, "create_draft", session_factory=_fake_session_factory))

    res_t2 = asyncio.run(mcp_client.call_tool(
        conn_cfg, "create_draft", {"to": "a@b.edu"}, approved_t2=True, session_factory=_fake_session_factory
    ))
    assert res_t2["tier"] == "T2" and "<<<UNTRUSTED-" in res_t2["output"]

    res_t0 = asyncio.run(mcp_client.call_tool(
        conn_cfg, "list_messages", {"q": "polyu"}, session_factory=_fake_session_factory
    ))
    assert res_t0["tier"] == "T0"
    assert "<<<UNTRUSTED-" in res_t0["output"]
    assert "source=mcp:TestMCP:list_messages" in res_t0["output"]


def test_connectors_routes_crud_and_sandbox_block(tmp_path) -> None:
    db = tmp_path / "conn.db"
    settings = Settings(_env_file=None, db_path=db)
    client = TestClient(create_dashboard_app(db, settings=settings, now_fn=lambda: NOW))

    r0 = client.get("/api/connectors")
    assert r0.status_code == 200 and r0.json()["connectors"] == [] and r0.json()["templates"]

    bad = client.post("/api/connectors", json={"name": "Bad", "transport": "http", "url": "https://evil.example/mcp"}, headers=HDR)
    assert bad.status_code == 400

    saved = client.post("/api/connectors", json={"name": "Local", "transport": "http", "url": "127.0.0.1:9001/mcp"}, headers=HDR)
    assert saved.status_code == 200 and saved.json()["ok"] is True
    cid = saved.json()["connector"]["id"]
    assert saved.json()["connector"]["url"] == "http://127.0.0.1:9001/mcp"

    tog = client.post(f"/api/connectors/{cid}/toggle", json={"enabled": False}, headers=HDR)
    assert tog.status_code == 200 and tog.json()["connector"]["enabled"] is False

    deleted = client.delete(f"/api/connectors/{cid}", headers={**HDR, "Content-Type": "application/json"})
    assert deleted.status_code == 200 and deleted.json()["connectors"] == []

    # public sandbox refuses mutations
    pub_db = tmp_path / "pub.db"
    pub_settings = Settings(_env_file=None, db_path=pub_db, finance_db_path=tmp_path / "pub_fin.db", data_label="simulated")
    pub_client = TestClient(create_dashboard_app(pub_db, settings=pub_settings, sandbox_public=True))
    assert pub_client.get("/api/connectors").json() == {"connectors": [], "templates": []}
    assert pub_client.post("/api/connectors", json={"name": "X", "transport": "http", "url": "127.0.0.1:9001/mcp"}, headers=HDR).status_code == 403


def test_ms365_template_and_multi_account_connectors(tmp_path) -> None:
    tpl_ids = [t["id"] for t in mcp_client.TEMPLATES]
    assert "ms365-mcp" in tpl_ids
    conn = connect(tmp_path / "mc.db")
    try:
        a = mcp_client.save_connector(conn, {
            "name": "Microsoft 365 (MCP)",
            "transport": "stdio",
            "command": ["npx", "-y", "@softeria/ms-365-mcp-server"],
            "template": "ms365-mcp",
            "account": "School",
        }, now=NOW)
        b = mcp_client.save_connector(conn, {
            "name": "Microsoft 365 (MCP)",
            "transport": "stdio",
            "command": ["npx", "-y", "@softeria/ms-365-mcp-server"],
            "template": "ms365-mcp",
            "account": "Personal",
        }, now=NOW)
        assert a["id"] != b["id"]
        assert [c["account"] for c in mcp_client.list_connectors(conn)] == ["School", "Personal"]
    finally:
        conn.close()


class _FakeHttpResp:
    def __init__(self, payload: dict):
        import json as _json

        self._raw = _json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_connector_oauth_one_click_env_and_sealed_tokens(tmp_path, monkeypatch) -> None:
    from secretary.collectors import connector_oauth

    settings = Settings(_env_file=None, db_path=tmp_path / "sec.db", finance_db_path=tmp_path / "fin.db")
    monkeypatch.delenv("DESKSIDE_GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("DESKSIDE_GOOGLE_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("DESKSIDE_MS365_CLIENT_ID", "ms-app-1234567890")
    monkeypatch.setenv("DESKSIDE_NOTION_CLIENT_ID", "notion-app-123")
    monkeypatch.setenv("DESKSIDE_NOTION_CLIENT_SECRET", "notion-sec-xyz")

    st_all = connector_oauth.all_statuses(settings)
    assert st_all["ms365"]["client_configured"] is True
    assert st_all["notion"]["client_configured"] is True
    assert st_all["gcal"]["client_configured"] is False

    # Exchange + store + native OAuth tool call for MS365 & Notion
    def _fake_opener(req, timeout=20):
        url = req.full_url
        if "login.microsoftonline.com" in url:
            return _FakeHttpResp({"access_token": "ms-acc-1", "refresh_token": "ms-ref-1", "expires_in": 3600})
        if "graph.microsoft.com/v1.0/me/messages" in url:
            return _FakeHttpResp({"value": [{"subject": "COMP2021 Lab", "receivedDateTime": "2026-12-31T08:00:00Z"}]})
        if "graph.microsoft.com/v1.0/me" in url:
            return _FakeHttpResp({"mail": "student@connect.polyu.hk"})
        if "api.notion.com/v1/oauth/token" in url:
            return _FakeHttpResp({
                "access_token": "ntn-acc-1",
                "workspace_name": "Study Hub",
                "owner": {"user": {"person": {"email": "bosco@example.com"}}},
            })
        if "api.notion.com/v1/search" in url:
            return _FakeHttpResp({"results": [{"id": "page-1", "object": "page"}]})
        raise AssertionError(f"Unexpected URL: {url}")

    tok, label, ws = connector_oauth._exchange_code(
        settings, "ms365", code="c1", verifier="v1", redirect_uri="http://127.0.0.1:1/callback", opener=_fake_opener
    )
    connector_oauth._save_account_tokens(
        settings, "ms365", address=label, refresh_token=tok["refresh_token"], access_token=tok["access_token"]
    )
    assert label == "student@connect.polyu.hk"
    assert connector_oauth.status(settings, "ms365")["connected"] is True

    ntok, nlabel, nws = connector_oauth._exchange_code(
        settings, "notion", code="c2", verifier="", redirect_uri="http://127.0.0.1:2/callback", opener=_fake_opener
    )
    connector_oauth._save_account_tokens(
        settings, "notion", address=nlabel, refresh_token="", access_token=ntok["access_token"], workspace_name=nws
    )
    assert nws == "Study Hub"

    # Secrets must not appear in plain text in connector_oauth.json (DPAPI-sealed on Windows)
    import sys
    raw_file = (tmp_path / "connector_oauth.json").read_text(encoding="utf-8")
    if sys.platform == "win32":
        assert "ms-ref-1" not in raw_file
        assert "ntn-acc-1" not in raw_file

    # Native OAuth MCP list_tools and call_tool (no npx required)
    conn = connect(tmp_path / "sec.db")
    try:
        ms_conn = mcp_client.ensure_oauth_connector(conn, "ms365-mcp", label, now=NOW)
        assert ms_conn["transport"] == "oauth"
        tools = asyncio.run(mcp_client.list_tools(ms_conn, settings=settings))
        assert [t["name"] for t in tools] == ["list_messages", "list_events", "list_files"]
        res = asyncio.run(mcp_client.call_tool(
            ms_conn, "list_messages", {"limit": 5}, settings=settings, opener=_fake_opener
        ))
        assert "COMP2021 Lab" in res["output"]
        assert "<<<UNTRUSTED-" in res["output"]

        n_conn = mcp_client.ensure_oauth_connector(conn, "notion-mcp", nlabel, now=NOW)
        n_res = asyncio.run(mcp_client.call_tool(
            n_conn, "search_pages", {"query": "COMP2021"}, settings=settings, opener=_fake_opener
        ))
        assert "page-1" in n_res["output"]
    finally:
        conn.close()

    # Disconnect single account
    connector_oauth.disconnect(settings, "ms365", address=label)
    assert connector_oauth.status(settings, "ms365")["connected"] is False


def test_connectors_oauth_dashboard_routes(tmp_path) -> None:
    settings = Settings(db_path=tmp_path / "d.db", finance_db_path=tmp_path / "f.db")
    connect(settings.db_path).close()
    app = create_dashboard_app(settings.db_path, settings=settings)
    client = TestClient(app)

    r = client.get("/api/connectors/oauth")
    assert r.status_code == 200
    assert set(r.json()["oauth"].keys()) == {"gmail", "gcal", "ms365", "notion"}

    cfg = client.post(
        "/api/connectors/oauth/ms365/config",
        json={"client_id": "ms-client-id-123"},
        headers=HDR,
    )
    assert cfg.status_code == 200
    assert cfg.json()["oauth"]["ms365"]["client_configured"] is True

    start = client.post("/api/connectors/oauth/ms365/start", json={"open_browser": False}, headers=HDR)
    assert start.status_code == 200
    assert "login.microsoftonline.com" in start.json()["auth_url"]

    disc = client.post("/api/connectors/oauth/ms365/disconnect", json={}, headers=HDR)
    assert disc.status_code == 200
    assert disc.json()["ok"] is True


def test_run_connector_query_and_chat_use_connector_intent(tmp_path) -> None:
    from secretary.chat.intents import UseConnectorIntent
    from secretary.chat.service import UnifiedChatService
    from secretary.collectors import connector_oauth

    settings = Settings(db_path=tmp_path / "chat_conn.db", finance_db_path=tmp_path / "fin.db")
    conn = connect(settings.db_path)
    try:
        connector_oauth._save_account_tokens(
            settings,
            "notion",
            address="bosco@example.com",
            refresh_token="",
            access_token="ntn-tok",
            workspace_name="Study Hub",
        )
        mcp_client.ensure_oauth_connector(conn, "notion-mcp", "bosco@example.com", now=NOW)
        res = asyncio.run(mcp_client.run_connector_query(
            conn,
            settings,
            "find my Notion notes for COMP2021",
            opener=lambda req, timeout=20: _FakeHttpResp({"results": [{"id": "n-page-42"}]}),
        ))
        assert res["ok"] is True
        assert res["tool"] == "search_pages"
        assert "n-page-42" in res["output"]
    finally:
        conn.close()

    svc = UnifiedChatService(settings=settings, db_path=settings.db_path)
    # No enabled connectors on a fresh DB returns a clear message instead of crashing
    empty_db = tmp_path / "empty.db"
    connect(empty_db).close()
    svc_empty = UnifiedChatService(settings=settings, db_path=empty_db)
    out = asyncio.run(svc_empty.execute_safe_intent(UseConnectorIntent(query="check notion")))
    assert "No enabled MCP connectors" in out.summary_text
