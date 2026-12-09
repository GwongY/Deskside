"""Localhost-only (127.0.0.1) FastAPI owner trace, quarantine, and dead-letter viewer."""
from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from secretary.store import repo
from secretary.store.db import connect

LOCAL_BIND_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Campus Secretary — Local Owner Dashboard</title></head>
<body style="font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;padding:24px;">
  <h1>Campus Secretary — Local Owner Diagnostics (127.0.0.1 Only)</h1>
  <p>Inspect AgentGraph hash-chained traces, quarantined items, and dead-letter retries.</p>
  <pre id="out">Loading...</pre>
  <script>
    Promise.all([fetch('/api/traces').then(r=>r.json()), fetch('/api/quarantine').then(r=>r.json()), fetch('/api/dead-letters').then(r=>r.json())])
      .then(([t,q,d])=>{ document.getElementById('out').textContent = JSON.stringify({traces:t, quarantine:q, dead_letters:d}, null, 2); });
  </script>
</body>
</html>"""


def assert_loopback_bind(host: str) -> None:
    h = (host or "").strip().lower()
    if h in LOCAL_BIND_HOSTS:
        return
    try:
        if ipaddress.ip_address(h).is_loopback:
            return
    except ValueError:
        pass
    raise ValueError(f"Dashboard must bind strictly to loopback (127.0.0.1), refused '{host}'")


def create_dashboard_app(db_path: Path | str) -> FastAPI:
    app = FastAPI(title="Campus Secretary Local Dashboard")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "bind": "127.0.0.1"}

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _DASHBOARD_HTML

    @app.get("/api/traces")
    def get_traces(limit: int = 50) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            ok, count = repo.verify_audit_chain(conn)
            rows = [dict(r) for r in repo.recent_audit_chain(conn, limit=limit)]
            return {"chain_valid": ok, "total_entries": count, "traces": rows}
        finally:
            conn.close()

    @app.get("/api/quarantine")
    def get_quarantine() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            rows = conn.execute(
                "SELECT id, raw_item_id, type, title, course, suspicious, status, created_at "
                "FROM item WHERE suspicious = 1 ORDER BY id DESC LIMIT 50"
            ).fetchall()
            return {"items": [dict(r) for r in rows]}
        finally:
            conn.close()

    @app.get("/api/dead-letters")
    def get_dead_letters() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            rows = [dict(r) for r in repo.recent_dead_letters(conn, limit=30)]
            return {"dead_letters": rows}
        finally:
            conn.close()

    @app.post("/api/dead-letters/{raw_item_id}/retry")
    def retry_dead_letter(raw_item_id: int) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            requeued = repo.retry_dead_letter(conn, raw_item_id)
            if not requeued:
                raise HTTPException(status_code=404, detail="raw_item not found")
            return {"ok": True, "raw_item_id": raw_item_id}
        finally:
            conn.close()

    return app


def serve_dashboard(db_path: Path | str, *, host: str = "127.0.0.1", port: int = 8765) -> None:
    import uvicorn

    assert_loopback_bind(host)
    uvicorn.run(create_dashboard_app(db_path), host=host, port=port)
