"""Read-only data builders for the workstation dashboard (telemetry frame + node panels).

Everything here reads the local SQLite DB / local repo only. Counts are computed with SQL, never typed.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from secretary.dashboard.events import NODE_NAME_TO_STAGE
from secretary.store import repo

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ACTIVE_WINDOW_S = 10.0
DOCTOR_TTL_S = 10.0
DEV_TTL_S = 30.0
GPU_TTL_S = 5.0  # nvidia-smi is a separate process; do not start it on every telemetry tick

T3_LOCK = {"locked": True, "label": "T3 PAYMENTS / PORTALS", "state": "UNIMPLEMENTED"}

NODE_DEFS: list[dict[str, Any]] = [
    {"id": "inbox", "label": "INBOX", "kind": "source"},
    {"id": "calendar", "label": "CALENDAR", "kind": "source"},
    {"id": "finance", "label": "FINANCE VAULT (READ-ONLY)", "kind": "source"},
    {"id": "dev", "label": "DEV CORTEX", "kind": "source"},
    {"id": "memory", "label": "MEMORY CORTEX", "kind": "source"},
    {"id": "ingest", "label": "INGEST", "kind": "stage"},
    {"id": "triage", "label": "TRIAGE", "kind": "stage"},
    {"id": "extract", "label": "EXTRACT", "kind": "stage"},
    {"id": "verify", "label": "VERIFY", "kind": "stage"},
    {"id": "scout_propose", "label": "SCOUT", "kind": "stage"},
    {"id": "commit", "label": "COMMIT", "kind": "stage"},
    {"id": "quarantine", "label": "QUARANTINE", "kind": "stage"},
]


def _systems(rep: dict[str, Any]) -> dict[str, Any]:
    """Map the `secretary doctor` report onto linked/total (same checks, no duplicated probing)."""
    sq = rep.get("sqlite", {})
    checks = {
        "model_server": bool(rep.get("model_server", {}).get("local_only") and rep.get("model_server", {}).get("reachable")),
        "gpu": bool(rep.get("gpu", {}).get("available")),
        "chrome_cdp": bool(rep.get("chrome_cdp", {}).get("reachable")),
        "env_guard": bool(rep.get("env_safety", {}).get("env_gitignored")),
        "sqlite": bool(sq.get("schema_ok") and sq.get("fts5_ok") and sq.get("audit_chain_ok")),
    }
    return {"linked": sum(checks.values()), "total": len(checks), "checks": checks}



class Collector:
    """Builds telemetry frames and panels; owns the small caches (doctor, chain verify, dev scan)."""

    def __init__(self, settings: Any, bus: Any, *, doctor_fn: Callable[[Any], dict] | None = None,
                 gpu_fn: Callable[[], dict] | None = None, dev_repo: Path | str | None = None,
                 connect_fn: Callable[[Any], sqlite3.Connection] | None = None) -> None:
        self.settings = settings
        self.bus = bus
        self._doctor_fn = doctor_fn
        self._gpu_fn = gpu_fn
        from secretary.procutil import frozen

        env_dev = os.environ.get("DASHBOARD_DEV_REPO")
        cfg_dev = getattr(settings, "dev_repo_path", None)
        if dev_repo is not None:
            self.dev_repo: Path | None = Path(dev_repo)
        elif env_dev:
            self.dev_repo = Path(env_dev)
        elif cfg_dev:
            self.dev_repo = Path(cfg_dev)
        elif not frozen() and (PROJECT_ROOT / ".git").exists():
            self.dev_repo = PROJECT_ROOT
        else:
            self.dev_repo = None
        self._connect = connect_fn
        self._lock = threading.Lock()
        self._doctor_cache: tuple[float, dict] | None = None
        self._chain_cache: tuple[tuple[str, int], bool] | None = None
        self._dev_cache: tuple[float, dict] | None = None
        self._gpu_cache: tuple[float, dict[str, Any] | None] | None = None

    # -- plumbing ------------------------------------------------------------------
    def conn(self) -> sqlite3.Connection:
        if self._connect:
            return self._connect(self.settings.db_path)
        from secretary.store.db import connect
        return connect(self.settings.db_path)

    def _doctor(self) -> dict[str, Any]:
        with self._lock:
            if self._doctor_cache and time.monotonic() - self._doctor_cache[0] < DOCTOR_TTL_S:
                return self._doctor_cache[1]
        if self._doctor_fn is not None:
            rep = self._doctor_fn(self.settings)
        else:
            from secretary.__main__ import run_doctor  # reuse the doctor's own checks
            rep = run_doctor(self.settings)
        with self._lock:
            self._doctor_cache = (time.monotonic(), rep)
        return rep

    def _gpu(self) -> dict[str, Any] | None:
        with self._lock:
            cached = self._gpu_cache
        if cached is not None and time.monotonic() - cached[0] < GPU_TTL_S:
            return cached[1]
        value = self._read_gpu()
        with self._lock:
            self._gpu_cache = (time.monotonic(), value)
        return value

    def _read_gpu(self) -> dict[str, Any] | None:
        try:
            if self._gpu_fn is not None:
                g = self._gpu_fn()
            else:
                from secretary.__main__ import _query_gpu_vram
                g = _query_gpu_vram()
        except Exception:
            return None
        if not g or not g.get("available"):
            return None
        return {"name": g.get("gpu"), "used_mb": g.get("used_mb"), "total_mb": g.get("total_mb")}

    # -- telemetry -----------------------------------------------------------------
    def telemetry(self) -> dict[str, Any]:
        now = datetime.now(self.settings.tz)
        conn = self.conn()
        try:
            head = conn.execute(
                "SELECT entry_hash, node_name, created_at FROM audit_chain ORDER BY id DESC LIMIT 1").fetchone()
            n_chain = conn.execute("SELECT COUNT(*) FROM audit_chain").fetchone()[0]
            key = (str(head["entry_hash"]) if head else "", int(n_chain))
            if self._chain_cache and self._chain_cache[0] == key:
                chain_ok = self._chain_cache[1]
            else:
                chain_ok, _ = repo.verify_audit_chain(conn)
                self._chain_cache = (key, chain_ok)
            tiers = {r["tier"]: r["n"] for r in conn.execute(
                "SELECT tier, COUNT(*) AS n FROM audit_chain WHERE status = 'ok' GROUP BY tier")}
            t2_pending = conn.execute("SELECT COUNT(*) FROM action WHERE decision = 'pending'").fetchone()[0]
            quarantined = conn.execute("SELECT COUNT(*) FROM item WHERE suspicious = 1").fetchone()[0]
        finally:
            conn.close()

        node = self.bus.active_node() if self.bus is not None else None
        if node is None and head is not None:
            try:
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(head["created_at"])).total_seconds()
                if age < ACTIVE_WINDOW_S:
                    node = NODE_NAME_TO_STAGE.get(head["node_name"])
            except ValueError:
                pass
        try:
            systems = _systems(self._doctor())
        except Exception:
            systems = {"linked": 0, "total": 5, "checks": {}}
        head_hash = key[0]
        return {
            "type": "telemetry",
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "hkt": now.strftime("%Y-%m-%d %H:%M:%S"),
            "hkt_time": now.strftime("%H:%M:%S"),
            "status": {"state": "ACTIVE" if node else "STANDING BY", "node": node},
            "systems": systems,
            "localhost": {"bind": "127.0.0.1", "label": "100% LOCALHOST (127.0.0.1)"},
            "gpu": self._gpu(),
            "model": self.settings.llm_model,
            "audit": {"head": head_hash or None, "head_short": head_hash[:12] if head_hash else None,
                      "entries": int(n_chain), "chain_valid": bool(chain_ok)},
            "counters": {"t0_executed": int(tiers.get("T0", 0)), "t1_executed": int(tiers.get("T1", 0)),
                         "t2_pending": int(t2_pending), "quarantined": int(quarantined)},
            "t3": dict(T3_LOCK),
            "data_label": str(self.settings.data_label).upper(),
        }

    # -- panels --------------------------------------------------------------------
    def panel_inbox(self) -> dict[str, Any]:
        conn = self.conn()
        try:
            by_type = {r["type"]: r["n"] for r in conn.execute(
                "SELECT type, COUNT(*) AS n FROM item WHERE status = 'active' AND suspicious = 0 GROUP BY type")}
            raw_total = conn.execute(
                "SELECT COUNT(*) FROM raw_item WHERE source_id NOT IN (SELECT id FROM source WHERE kind = 'decoy')"
            ).fetchone()[0]
            raw_filtered = conn.execute(
                "SELECT COUNT(*) FROM raw_item WHERE filtered_reason IS NOT NULL").fetchone()[0]
            rows = conn.execute(
                "SELECT id, type, title, course, due_at, time_known, status FROM item "
                "WHERE status != 'superseded' AND suspicious = 0 AND type != 'noise' ORDER BY id DESC LIMIT 15"
            ).fetchall()
            return {"counts_by_type": by_type, "raw_items": raw_total, "filtered": raw_filtered,
                    "recent": [dict(r) for r in rows]}
        finally:
            conn.close()

    def panel_calendar(self) -> dict[str, Any]:
        from secretary.pipeline import item_care, reminders
        today = datetime.now(self.settings.tz).replace(hour=0, minute=0, second=0, microsecond=0)
        conn = self.conn()
        try:
            rows = conn.execute(
                "SELECT id, type, title, course, due_at, time_known, status, evidence_quote FROM item "
                "WHERE status = 'active' AND suspicious = 0 AND due_at >= ? "
                "AND id NOT IN (SELECT item_id FROM item_extra WHERE for_you = 'no') "
                "ORDER BY due_at ASC LIMIT 60", (repo.utc_iso(today),)).fetchall()
            rows, also = item_care.one_each(conn, rows, tz=self.settings.tz)
            aside = item_care.not_for_you(conn, now=today)
            items = [{**{k: r[k] for k in r.keys() if k != "evidence_quote"}, "also_in": also.get(int(r["id"]), []),
                      "note": item_care.extra(conn, int(r["id"]))["note"], "remind": reminders.of_item(conn, int(r["id"]))} for r in rows[:30]]
        finally:
            conn.close()
        conn = self.conn()
        try:
            from secretary.dashboard.home import source_brief  # "from: ..." line and disagreement badge
            for it in items:
                it.update(source_brief(conn, int(it["id"]), self.settings))
        finally:
            conn.close()
        by_slot: dict[str, list[int]] = {}
        for it in items:
            if it["time_known"]:
                by_slot.setdefault(it["due_at"][:13], []).append(it["id"])  # same UTC hour
        clashes = [{"slot_utc_hour": k, "item_ids": v} for k, v in by_slot.items() if len(v) > 1]
        return {"upcoming": items, "clashes": clashes, "not_for_you": aside}

    def panel_quarantine(self) -> dict[str, Any]:
        conn = self.conn()
        try:
            rows = conn.execute(
                "SELECT id, type, title, course, status, created_at FROM item WHERE suspicious = 1 "
                "ORDER BY id DESC LIMIT 30").fetchall()
            return {"items": [dict(r) for r in rows]}
        finally:
            conn.close()

    def panel_pipeline(self) -> dict[str, Any]:
        conn = self.conn()
        try:
            rows = conn.execute(
                "SELECT node_name, COUNT(*) AS runs, CAST(AVG(latency_ms) AS INTEGER) AS avg_ms, "
                "SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS non_ok FROM audit_chain GROUP BY node_name"
            ).fetchall()
            dead = conn.execute("SELECT COUNT(*) FROM audit WHERE event = 'dead_letter'").fetchone()[0]
            run_log = conn.execute(
                "SELECT step, COUNT(*) AS n, COALESCE(SUM(tokens_in),0) AS tin, COALESCE(SUM(tokens_out),0) AS tout "
                "FROM run_log GROUP BY step").fetchall()
        finally:
            conn.close()
        stages = []
        for r in rows:
            stages.append({"node_name": r["node_name"], "stage": NODE_NAME_TO_STAGE.get(r["node_name"]),
                           "runs": r["runs"], "avg_ms": r["avg_ms"], "non_ok": r["non_ok"]})
        return {"stages": stages, "dead_letters": dead, "run_log": [dict(r) for r in run_log]}

    def panel_dev(self) -> dict[str, Any]:
        if self.dev_repo is None:
            return {"configured": False, "repo_name": None, "branch": None, "dirty_files": 0,
                    "last_failed_tests": None, "todo_count": 0, "todos": [], "commits": [], "error": None}
        with self._lock:
            if self._dev_cache and time.monotonic() - self._dev_cache[0] < DEV_TTL_S:
                return self._dev_cache[1]
        from secretary.collectors.dev_cortex import scan_repo
        snap = scan_repo(self.dev_repo, max_commits=8)
        data = snap.model_dump()
        data["configured"] = True
        data["todo_count"] = len(data["todos"])
        data["todos"] = data["todos"][:10]
        data["repo_name"] = Path(data["path"]).name
        data.pop("path", None)  # absolute local path is not needed in the UI
        with self._lock:
            self._dev_cache = (time.monotonic(), data)
        return data

    def panel_memory(self) -> dict[str, Any]:
        conn = self.conn()
        try:
            has = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'note_meta'").fetchone()
            n = conn.execute("SELECT COUNT(*) FROM note_meta").fetchone()[0] if has else 0
        finally:
            conn.close()
        # the tables now exist on every database; "present" means notes were actually indexed
        return {"indexed_notes": int(n), "index_present": int(n) > 0, "search_endpoint": "/api/notes?q="}

    def search_notes(self, q: str, limit: int = 5) -> dict[str, Any]:
        q = (q or "").strip()[:200]
        conn = self.conn()
        try:
            has = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'note_fts'").fetchone()
            if not q or not has:
                return {"query": q, "hits": []}
            from secretary.collectors.notes_cortex import search_notes
            hits = search_notes(conn, q, limit=max(1, min(limit, 20)))
            return {"query": q, "hits": [{"path": h.path, "title": h.title, "snippet": h.snippet} for h in hits]}
        finally:
            conn.close()
