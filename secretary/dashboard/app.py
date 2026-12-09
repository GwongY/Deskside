"""Localhost-only (127.0.0.1) FastAPI workstation dashboard: telemetry, live graph, node panels.

Hard rules: binds to loopback only; every HTTP/WebSocket request is rejected unless both the peer
address and the Host/Origin headers are loopback; the page loads nothing from the network.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse

from secretary.config import Settings
from secretary.dashboard import events as ev
from secretary.dashboard.data import NODE_DEFS, Collector
from secretary.dashboard.finance_adapter import get_finance_panel
from secretary.store import repo
from secretary.store.db import connect

LOCAL_BIND_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# Sentinels used only by Starlette's TestClient (never a real socket peer / browser Host).
_TEST_PEERS = frozenset({"testclient"})
_TEST_HOSTS = frozenset({"testserver"})
_ORIGIN_RE = re.compile(r"^[a-z][a-z0-9+.-]*://(?:\[([0-9a-f:.]+)\]|([^/:?#@\s]+))(?::\d+)?/?$", re.I)
STATIC_DIR = Path(__file__).parent / "static"
TELEMETRY_INTERVAL_S = 2.0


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


def _is_loopback_name(host: str, extra: frozenset[str] = frozenset()) -> bool:
    h = (host or "").strip().strip("[]").lower()
    if h in LOCAL_BIND_HOSTS or h in extra:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _host_from_header(value: str) -> str:
    v = value.strip()
    if v.startswith("["):
        return v[1:].split("]", 1)[0]
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def scope_is_loopback(scope: dict[str, Any]) -> bool:
    """True only if peer address, Host header and (if present) Origin header are all loopback."""
    client = scope.get("client")
    if not client or not _is_loopback_name(client[0], _TEST_PEERS):
        return False
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
    if not _is_loopback_name(_host_from_header(headers.get("host", "")), _TEST_HOSTS):
        return False
    origin = headers.get("origin")
    if origin is not None:
        m = _ORIGIN_RE.match(origin.strip())  # scheme://host[:port]; "null" and anything odd is refused
        if not m or not _is_loopback_name(m.group(1) or m.group(2) or ""):
            return False
    return True


class LoopbackGuard:
    """Pure-ASGI guard so HTTP and WebSocket scopes are covered by the same check."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket") and not scope_is_loopback(scope):
            if scope["type"] == "http":
                body = b'{"detail":"loopback only"}'
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
            else:
                await send({"type": "websocket.close", "code": 1008})
            return
        await self.app(scope, receive, send)


def _fallback_html() -> str:
    return ("<!doctype html><meta charset=utf-8><title>Local Owner Diagnostics</title>"
            "<p>Local Owner Diagnostics: static/index.html is missing.</p>")


def create_dashboard_app(
    db_path: Path | str,
    *,
    settings: Settings | None = None,
    bus: ev.EventBus | None = None,
    doctor_fn: Any = None,
    gpu_fn: Any = None,
    dev_repo: Path | str | None = None,
    telemetry_interval: float = TELEMETRY_INTERVAL_S,
) -> FastAPI:
    base = settings or Settings()
    settings = base.model_copy(update={"db_path": Path(db_path)})
    bus = bus or ev.default_bus
    bus.enable()  # the graph hook publishes only while a dashboard is alive in this process
    collector = Collector(settings, bus, doctor_fn=doctor_fn, gpu_fn=gpu_fn, dev_repo=dev_repo)

    app = FastAPI(title="Campus Secretary Local Dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(LoopbackGuard)
    app.state.bus = bus
    app.state.collector = collector

    # ---------------- pages & health ----------------
    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "bind": "127.0.0.1"}

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        page = STATIC_DIR / "index.html"
        return page.read_text(encoding="utf-8") if page.is_file() else _fallback_html()

    # ---------------- REST ----------------
    @app.get("/api/telemetry")
    def api_telemetry() -> dict[str, Any]:
        return collector.telemetry()

    @app.get("/api/nodes")
    def api_nodes() -> dict[str, Any]:
        return {"nodes": NODE_DEFS, "pipeline": ["ingest", "triage", "extract", "verify", "scout_propose", "commit"]}

    @app.get("/api/inbox")
    def api_inbox() -> dict[str, Any]:
        return collector.panel_inbox()

    @app.get("/api/calendar")
    def api_calendar() -> dict[str, Any]:
        return collector.panel_calendar()

    @app.get("/api/finance")
    def api_finance() -> dict[str, Any]:
        conn = collector.conn()
        try:
            return get_finance_panel(settings, conn)
        finally:
            conn.close()

    @app.get("/api/dev")
    def api_dev() -> dict[str, Any]:
        return collector.panel_dev()

    @app.get("/api/memory")
    def api_memory() -> dict[str, Any]:
        return collector.panel_memory()

    @app.get("/api/notes")
    def api_notes(q: str = Query("", max_length=200), limit: int = 5) -> dict[str, Any]:
        return collector.search_notes(q, limit)

    @app.get("/api/pipeline")
    def api_pipeline() -> dict[str, Any]:
        return collector.panel_pipeline()

    @app.get("/api/graph/events")
    def api_graph_events(since_seq: int = 0, since_chain: int = 0) -> dict[str, Any]:
        """Polling fallback for /ws/graph (used when no WebSocket library is installed)."""
        conn = collector.conn()
        try:
            db_events, last_chain = ev.db_events_since(conn, since_chain, skip_runs=bus.known_run)
        finally:
            conn.close()
        bus_events = bus.recent(100, since_seq)
        last_seq = max([since_seq] + [e["seq"] for e in bus_events])
        return {"events": bus_events + db_events, "last_seq": last_seq, "last_chain": last_chain}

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

    # ---------------- WebSockets ----------------
    @app.websocket("/ws/telemetry")
    async def ws_telemetry(ws: WebSocket) -> None:
        await ws.accept()
        try:
            while True:
                frame = await asyncio.to_thread(collector.telemetry)
                await ws.send_text(json.dumps(frame))
                await asyncio.sleep(telemetry_interval)
        except Exception:  # client went away (WebSocketDisconnect / RuntimeError)
            pass

    @app.websocket("/ws/graph")
    async def ws_graph(ws: WebSocket) -> None:
        await ws.accept()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)

        def _push(event: dict[str, Any]) -> None:
            def _put() -> None:
                if not queue.full():
                    queue.put_nowait(event)
            loop.call_soon_threadsafe(_put)

        unsubscribe = bus.subscribe(_push)

        def _init() -> tuple[list[dict[str, Any]], int]:
            conn = collector.conn()
            try:
                head = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_chain").fetchone()[0]
                backlog, _ = ev.db_events_since(conn, max(0, head - 12), skip_runs=bus.known_run)
                return backlog, int(head)
            finally:
                conn.close()

        def _tail(last: int) -> tuple[list[dict[str, Any]], int]:
            conn = collector.conn()
            try:
                return ev.db_events_since(conn, last, skip_runs=bus.known_run)
            finally:
                conn.close()

        async def _drain_client() -> None:
            while True:
                await ws.receive_text()  # ignore input; returns/raises on disconnect

        reader: asyncio.Task | None = None
        try:
            backlog, last_chain = await asyncio.to_thread(_init)
            await ws.send_text(json.dumps({
                "type": "hello", "nodes": NODE_DEFS, "backlog": backlog + bus.recent(20),
            }))
            reader = asyncio.create_task(_drain_client())
            while not reader.done():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=min(2.0, max(0.05, telemetry_interval)))
                    await ws.send_text(json.dumps(event))
                except asyncio.TimeoutError:
                    new, last_chain = await asyncio.to_thread(_tail, last_chain)
                    for e in new:
                        await ws.send_text(json.dumps(e))
        except Exception:
            pass
        finally:
            unsubscribe()
            if reader is not None:
                reader.cancel()

    @app.exception_handler(Exception)
    async def _unhandled(_req: Any, exc: Exception) -> JSONResponse:  # never leak internals/paths
        return JSONResponse({"detail": "internal error", "type": type(exc).__name__}, status_code=500)

    return app


def serve_dashboard(db_path: Path | str, *, host: str = "127.0.0.1", port: int = 8765) -> None:
    import uvicorn

    assert_loopback_bind(host)
    uvicorn.run(create_dashboard_app(db_path), host=host, port=port, log_level="warning")
