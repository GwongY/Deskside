"""Local MCP connectors management routes (Settings -> Websites & Mail -> Connectors (MCP))."""
from __future__ import annotations

from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from secretary import mcp_client
from secretary.collectors import connector_oauth
from secretary.dashboard.parts import DashboardParts
from secretary.store import repo
from secretary.store.db import connect


class ConnectorPayload(BaseModel):
    id: str = ""
    name: str = Field("", max_length=60)
    transport: str = "stdio"
    command: list[str] | str = Field(default_factory=list)
    url: str = Field("", max_length=300)
    enabled: bool = True
    template: str = Field("", max_length=40)
    account: str = Field("", max_length=80)


class ConnectorTogglePayload(BaseModel):
    enabled: bool


def register(app: FastAPI, parts: DashboardParts) -> None:
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    _now = parts._now
    db_path = parts.db_path
    guard_mutation = parts.guard_mutation
    sandbox_public = parts.sandbox_public
    settings = parts.settings

    @app.get("/api/connectors")
    def api_connectors_list() -> dict[str, Any]:
        if sandbox_public:
            return {"connectors": [], "templates": []}
        conn = connect(db_path)
        try:
            return {
                "connectors": mcp_client.list_connectors(conn),
                "templates": mcp_client.TEMPLATES,
                "oauth": connector_oauth.all_statuses(settings),
            }
        finally:
            conn.close()

    @app.post("/api/connectors", dependencies=[Depends(guard_mutation)])
    def api_connectors_save(body: ConnectorPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            item = mcp_client.save_connector(conn, body.model_dump(), now=_now())
            return {
                "ok": True,
                "connector": item,
                "connectors": mcp_client.list_connectors(conn),
                "message": "Connector saved.",
            }
        except mcp_client.ConnectorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        finally:
            conn.close()

    @app.delete("/api/connectors/{cid}", dependencies=[Depends(guard_mutation)])
    def api_connectors_delete(cid: str) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            gone = mcp_client.delete_connector(conn, cid, now=_now())
            if not gone:
                raise HTTPException(status_code=404, detail="Connector not found.")
            return {"ok": True, "connectors": mcp_client.list_connectors(conn), "message": "Connector removed."}
        finally:
            conn.close()

    @app.post("/api/connectors/{cid}/toggle", dependencies=[Depends(guard_mutation)])
    def api_connectors_toggle(cid: str, body: ConnectorTogglePayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            updated = mcp_client.set_enabled(conn, cid, body.enabled, now=_now())
            if updated is None:
                raise HTTPException(status_code=404, detail="Connector not found.")
            return {"ok": True, "connector": updated, "connectors": mcp_client.list_connectors(conn)}
        finally:
            conn.close()

    @app.post("/api/connectors/{cid}/test", dependencies=[Depends(guard_mutation)])
    async def api_connectors_test(cid: str) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            connector = mcp_client.get_connector(conn, cid)
        finally:
            conn.close()
        if connector is None:
            raise HTTPException(status_code=404, detail="Connector not found.")
        try:
            tools = await mcp_client.list_tools(connector, settings=settings)
            return {"ok": True, "tools": tools, "message": f"Found {len(tools)} tools."}
        except Exception as exc:  # noqa: BLE001 - never leak internal paths/env
            return {"ok": False, "tools": [], "message": mcp_client.detect_auth_hint(connector, exc)}

    @app.get("/api/connectors/oauth")
    def api_connectors_oauth_status() -> dict[str, Any]:
        if sandbox_public:
            return {"oauth": {}}
        return {"oauth": connector_oauth.all_statuses(settings)}

    @app.post("/api/connectors/oauth/{provider}/config", dependencies=[Depends(guard_mutation)])
    def api_connectors_oauth_config(provider: str, body: dict[str, Any]) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            st = connector_oauth.save_client_config(
                settings,
                provider,
                str(body.get("client_id") or ""),
                str(body.get("client_secret") or ""),
            )
            conn = connect(db_path)
            try:
                repo.audit(conn, "owner", "connector_oauth_config", {"provider": provider}, now=_now())
                conn.commit()
            finally:
                conn.close()
            return {"ok": True, "status": st, "oauth": connector_oauth.all_statuses(settings)}
        except connector_oauth.ConnectorOAuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/api/connectors/oauth/{provider}/start", dependencies=[Depends(guard_mutation)])
    def api_connectors_oauth_start(provider: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        open_browser = False if body is None else bool(body.get("open_browser", False))
        tpl_map = {
            "gmail": "gmail-mcp",
            "gcal": "gcal-mcp",
            "ms365": "ms365-mcp",
            "notion": "notion-mcp",
        }

        def _on_connected(prov: str, account_label: str) -> None:
            tpl_id = tpl_map.get(prov)
            if not tpl_id:
                return
            c2 = connect(db_path)
            try:
                mcp_client.ensure_oauth_connector(c2, tpl_id, account_label, now=_now())
            finally:
                c2.close()

        try:
            res = connector_oauth.start_oauth_flow(
                settings,
                provider,
                open_browser=open_browser,
                on_connected=_on_connected,
            )
            conn = connect(db_path)
            try:
                repo.audit(conn, "owner", "connector_oauth_started", {"provider": provider}, now=_now())
                conn.commit()
            finally:
                conn.close()
            return res
        except (connector_oauth.ConnectorOAuthError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/api/connectors/oauth/{provider}/disconnect", dependencies=[Depends(guard_mutation)])
    def api_connectors_oauth_disconnect(provider: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        addr = str((body or {}).get("address") or "").strip()
        try:
            st = connector_oauth.disconnect(settings, provider, address=addr)
        except connector_oauth.ConnectorOAuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        tpl_map = {"gmail": "gmail-mcp", "gcal": "gcal-mcp", "ms365": "ms365-mcp", "notion": "notion-mcp"}
        tpl_id = tpl_map.get(provider.lower(), "")
        conn = connect(db_path)
        try:
            if tpl_id:
                for c in mcp_client.list_connectors(conn):
                    if c.get("template") == tpl_id and c.get("transport") == "oauth":
                        if not addr or (c.get("account") or "").casefold() == addr.casefold():
                            mcp_client.delete_connector(conn, str(c["id"]), now=_now())
            repo.audit(conn, "owner", "connector_oauth_disconnected", {"provider": provider}, now=_now())
            conn.commit()
            return {
                "ok": True,
                "message": "Disconnected.",
                "status": st,
                "oauth": connector_oauth.all_statuses(settings),
                "connectors": mcp_client.list_connectors(conn),
            }
        finally:
            conn.close()
