"""Test attack, telemetry panels, notes, quarantine, dead letters and the live sockets."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket

from secretary.collectors.notes_cortex import passage_view
from secretary.dashboard import events as ev
from secretary.dashboard.data import NODE_DEFS
from secretary.dashboard.finance_adapter import get_finance_panel
from secretary.dashboard.parts import DashboardParts
from secretary.dashboard.payloads import SandboxInjectPayload
from secretary.dashboard.test_attack import run_test_attack
from secretary.safety.untrusted import detect_injection, should_auto_quarantine, strip_hidden_content
from secretary.store import repo
from secretary.store.db import connect


def register(app: FastAPI, parts: DashboardParts) -> None:
    _now = parts._now
    bus = parts.bus
    collector = parts.collector
    db_path = parts.db_path
    guard_action = parts.guard_action
    guard_mutation = parts.guard_mutation
    sandbox_public = parts.sandbox_public
    settings = parts.settings
    telemetry_interval = parts.telemetry_interval

    @app.post("/api/sandbox/inject", dependencies=[Depends(guard_mutation)])
    def api_sandbox_inject(body: SandboxInjectPayload) -> dict[str, Any]:
        """Judge sandbox: scan a pasted attack payload with the real detectors (simulated data only).

        Nothing is stored and no model is called; it only shows what the ingest guards would do."""
        if settings.data_label != "simulated":
            raise HTTPException(status_code=403, detail="Sandbox injection test is disabled on real data.")
        cleaned, stripped_fragments, stealth_hits = strip_hidden_content(body.payload_text)
        auto_q, reason = should_auto_quarantine(body.payload_text)
        detected = detect_injection(body.payload_text)
        bus.publish(node="quarantine" if detected else "ingest", status="quarantined" if detected else "ok",
                    tier="T0", counts={"stealth_hits": stealth_hits, "stripped": len(stripped_fragments)})
        return {
            "source": body.source,
            "detected": detected,
            "auto_quarantined": auto_q,
            "reason": reason or ("pattern_match" if detected else "clean"),
            "stealth_hits": stealth_hits,
            "stripped_fragments_count": len(stripped_fragments),
            "cleaned_preview": cleaned[:300],
        }

    @app.post("/api/sandbox/test-attack", dependencies=[Depends(guard_action)])
    def api_sandbox_test_attack() -> dict[str, Any]:
        """Judge sandbox: push one synthetic poisoned mail through the real AgentGraph (no model call).

        Simulated data only. The mail is stored as a simulated, quarantined item, so the count rises."""
        if settings.data_label != "simulated":
            raise HTTPException(status_code=403, detail="Test attack is disabled on real data.")
        return run_test_attack(db_path, settings, bus, now=_now())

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
        # no connection passed: the summary opens data/finance.db itself (a campus-DB connection here
        # made every query fail with "no such table" and the panel always said "not configured")
        return get_finance_panel(settings)

    @app.get("/api/dev")
    def api_dev() -> dict[str, Any]:
        return collector.panel_dev()

    @app.get("/api/memory")
    def api_memory() -> dict[str, Any]:
        return collector.panel_memory()

    @app.get("/api/notes")
    def api_notes(q: str = Query("", max_length=200), limit: int = 5) -> dict[str, Any]:
        return collector.search_notes(q, limit)

    @app.get("/api/notes/passage/{chunk_id}")
    def api_note_passage(chunk_id: int) -> dict[str, Any]:
        """One note passage with the passage before and after it. File names are relative to the notes folder,
        never absolute paths; the text is untrusted and the page shows it with textContent only."""
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Not available in the public sandbox.")
        conn = collector.conn()
        try:
            view = passage_view(conn, chunk_id)
        finally:
            conn.close()
        if view is None:
            raise HTTPException(status_code=404, detail="That passage is no longer in the index.")
        return view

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

    @app.post("/api/quarantine/{item_id}/release", dependencies=[Depends(guard_mutation)])
    def release_quarantine_item(item_id: int) -> dict[str, Any]:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Not available in the public sandbox.")
        now = _now()
        conn = connect(db_path)
        try:
            row = conn.execute(
                "SELECT id, raw_item_id, title FROM item WHERE id = ? AND suspicious = 1",
                (item_id,),
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Quarantined item not found.")
            conn.execute("UPDATE item SET suspicious = 0 WHERE id = ?", (item_id,))
            repo.audit(
                conn,
                "owner",
                "quarantine_released",
                {"item_id": item_id, "raw_item_id": row["raw_item_id"]},
                now=now,
            )
            repo.append_audit_chain(
                conn,
                run_id=f"quarantine-release-{item_id}",
                node_name="quarantine_released",
                tier="T1",
                status="ok",
                now=now,
            )
            conn.commit()
            return {"ok": True, "item_id": item_id, "message": "Marked as fine."}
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

    @app.post("/api/dead-letters/{raw_item_id}/retry", dependencies=[Depends(guard_action)])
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
