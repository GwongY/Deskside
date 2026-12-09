"""In-process pub/sub for AgentGraph node events (stdlib only, privacy-safe by construction).

The graph calls `default_bus.publish(...)` through a tiny optional hook. The bus is DISABLED until a
dashboard process calls `enable()`, so in the bot / collect processes the hook is a single boolean
check. Events are sanitised through an allowlist: node, status, tier, counts (ints only), latency and
timestamps. Mail text, quotes, names, amounts and merchants can never appear in an event.

Cross-process note: the bot and the dashboard are separate processes, so the dashboard also tails the
`audit_chain` table (`db_events_since`) which carries the same privacy-safe fields.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable

# Stage names as used by the UI. `quarantine` and `dead_letter` are virtual terminal nodes.
NODES: tuple[str, ...] = (
    "ingest", "triage", "extract", "verify", "scout_propose", "commit", "quarantine", "dead_letter",
)
STATUSES: frozenset[str] = frozenset({"running", "ok", "retry", "dead_letter", "quarantined", "skipped"})
TIERS: frozenset[str] = frozenset({"T0", "T1", "T2"})

# audit_chain.node_name (graph NodeSpec.name) -> UI stage
NODE_NAME_TO_STAGE: dict[str, str] = {
    "ingest_normalizer": "ingest",
    "hybrid_triage": "triage",
    "campus_slm_extractor": "extract",
    "verifier_critic": "verify",
    "opportunity_scout_proposer": "scout_propose",
    "sqlite_commit": "commit",
    "graph_guard": "dead_letter",
}

ACTIVE_TTL_S = 60.0
_COUNT_KEYS = frozenset({"candidates", "verified", "proposed", "quarantined", "dropped", "committed", "items"})
_RUN_ID_RE = re.compile(r"[^A-Za-z0-9_.:-]")

Listener = Callable[[dict[str, Any]], None]


def stage_for_node_name(node_name: str) -> str | None:
    if node_name in NODES:
        return node_name
    return NODE_NAME_TO_STAGE.get(node_name)


def sanitize_event(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Allowlist filter. Returns None if the node is unknown. Drops every other key."""
    node = stage_for_node_name(str(raw.get("node", "")))
    if node is None:
        return None
    status = str(raw.get("status", "ok"))
    if status not in STATUSES:
        status = "ok"
    tier = raw.get("tier")
    tier = str(tier) if tier in TIERS else None
    latency = raw.get("latency_ms")
    latency = int(latency) if isinstance(latency, (int, float)) and not isinstance(latency, bool) else None
    counts: dict[str, int] = {}
    for k, v in (raw.get("counts") or {}).items():
        if k in _COUNT_KEYS and isinstance(v, int) and not isinstance(v, bool):
            counts[k] = max(0, min(int(v), 10_000_000))
    ts = raw.get("ts")
    ts = ts if isinstance(ts, str) and len(ts) <= 40 else datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    run_id = _RUN_ID_RE.sub("", str(raw.get("run_id", "")))[:40]
    error_type = raw.get("error_type")
    error_type = _RUN_ID_RE.sub("", str(error_type))[:60] if error_type else None
    source = "db" if raw.get("source") == "db" else "bus"
    return {
        "type": "node",
        "ts": ts,
        "run_id": run_id,
        "node": node,
        "status": status,
        "tier": tier,
        "latency_ms": latency,
        "counts": counts,
        "error_type": error_type,
        "source": source,
    }


class EventBus:
    def __init__(self, maxlen: int = 500) -> None:
        self._lock = threading.Lock()
        self._buffer: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._listeners: list[Listener] = []
        self._enabled = False
        self._seq = 0
        self._active: tuple[str, float] | None = None
        self._runs: deque[str] = deque(maxlen=200)

    # -- lifecycle -----------------------------------------------------------------
    def enable(self) -> None:
        self._enabled = True

    def disable(self) -> None:
        self._enabled = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    def reset(self) -> None:
        with self._lock:
            self._buffer.clear()
            self._listeners.clear()
            self._active = None
            self._runs.clear()
            self._seq = 0
            self._enabled = False

    # -- pub/sub -------------------------------------------------------------------
    def subscribe(self, listener: Listener) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return unsubscribe

    def publish(self, **fields: Any) -> dict[str, Any] | None:
        """No-op (returns None) unless enabled. Never raises into the caller."""
        if not self._enabled:
            return None
        try:
            ev = sanitize_event(fields)
            if ev is None:
                return None
            with self._lock:
                self._seq += 1
                ev["seq"] = self._seq
                self._buffer.append(ev)
                if ev["run_id"]:
                    self._runs.append(ev["run_id"])
                if ev["status"] == "running":
                    self._active = (ev["node"], time.monotonic())
                elif self._active and self._active[0] == ev["node"]:
                    self._active = None
                listeners = list(self._listeners)
            for fn in listeners:
                try:
                    fn(ev)
                except Exception:
                    pass
            return ev
        except Exception:
            return None

    # -- queries -------------------------------------------------------------------
    def recent(self, limit: int = 50, since_seq: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            out = [e for e in self._buffer if e["seq"] > since_seq]
        return out[-limit:]

    def active_node(self) -> str | None:
        with self._lock:
            if self._active and time.monotonic() - self._active[1] < ACTIVE_TTL_S:
                return self._active[0]
            return None

    def known_run(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._runs


default_bus = EventBus()


def publish_node_event(**fields: Any) -> None:
    """Hook entry point used by AgentGraph. Cheap no-op when the dashboard is not running."""
    if default_bus.enabled:
        default_bus.publish(**fields)


def db_events_since(conn: Any, last_id: int, *, limit: int = 100, skip_runs: Callable[[str], bool] | None = None
                    ) -> tuple[list[dict[str, Any]], int]:
    """Privacy-safe events derived from audit_chain rows with id > last_id. Returns (events, new_last_id)."""
    rows = conn.execute(
        "SELECT id, run_id, node_name, tier, latency_ms, status, error_type, created_at "
        "FROM audit_chain WHERE id > ? ORDER BY id ASC LIMIT ?", (int(last_id), int(limit)),
    ).fetchall()
    events: list[dict[str, Any]] = []
    new_last = last_id
    for r in rows:
        new_last = max(new_last, int(r["id"]))
        if skip_runs and skip_runs(str(r["run_id"])):
            continue  # the same-process bus already carried this run
        ev = sanitize_event({
            "node": r["node_name"], "status": r["status"], "tier": r["tier"], "latency_ms": r["latency_ms"],
            "run_id": r["run_id"], "ts": r["created_at"], "error_type": r["error_type"], "source": "db",
            "counts": {},
        })
        if ev is not None:
            ev["seq"] = 0
            ev["chain_id"] = int(r["id"])
            events.append(ev)
    return events, new_last
