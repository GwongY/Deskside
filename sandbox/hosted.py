"""Zero-PII hosted judge sandbox: the student workspace + the Red-Team Playground on one URL.

    uvicorn sandbox.hosted:app --host 0.0.0.0 --port 8000

- `/` is the real workspace (chat, approvals, compliance, AXON telemetry) on a freshly seeded
  SIMULATED campus database and finance vault in a temporary folder.
- `/playground` is the existing Red-Team Playground (sandbox/app.py); its API routes are included.

Guarantees:
- never reads .env (Settings(_env_file=None)); refuses to start if DATA_LABEL=real is set;
- create_dashboard_app(sandbox_public=True) itself refuses real data, loaded secrets, a model, or the
  default data/ databases; the chat makes no outbound requests (link checking is off);
- per-client sliding-window rate limit on every POST, plus a global cap.
"""
from __future__ import annotations

import importlib.util
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from secretary.config import Settings
from secretary.dashboard.app import STATIC_DIR, create_dashboard_app
from secretary.safety.cross_site import make_guards

REPO_ROOT = Path(__file__).resolve().parent.parent
_PLAYGROUND_SKIP = frozenset({"/", "/health", "/api/docs", "/api/docs/oauth2-redirect", "/openapi.json"})
_LOCAL_CONNECT_SRC = "connect-src 'self' ws://127.0.0.1:* ws://localhost:*;"
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-]+(?::\d{1,5})?$")


class SlidingWindowRateLimiter:
    """Bounded in-memory per-key rate limiter (evicts stale buckets so memory stays bounded)."""

    def __init__(self, *, max_requests: int = 40, window_s: float = 60.0, max_buckets: int = 1024) -> None:
        self.max_requests = max_requests
        self.window_s = window_s
        self.max_buckets = max_buckets
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float | None = None) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_s
        with self._lock:
            if len(self._hits) >= self.max_buckets and key not in self._hits:
                for k in [k for k, q in self._hits.items() if not q or q[-1] < cutoff]:
                    del self._hits[k]
                if len(self._hits) >= self.max_buckets:
                    oldest = min(self._hits, key=lambda k: self._hits[k][-1] if self._hits[k] else 0.0)
                    del self._hits[oldest]
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                return False, max(1, int(self.window_s - (ts - bucket[0])) + 1)
            bucket.append(ts)
            return True, 0


def client_key(request: Request) -> str:
    """Who is calling, for rate limiting.

    SANDBOX_CLIENT_IP_HEADER names a header the host's proxy sets (e.g. True-Client-IP). Otherwise the
    RIGHTMOST X-Forwarded-For entry is used: it is the one the nearest proxy appended, while the
    leftmost entries are whatever the client sent (a fresh fake IP per request would dodge the limit).
    """
    header = os.environ.get("SANDBOX_CLIENT_IP_HEADER", "").strip()
    if header and request.headers.get(header):
        return request.headers[header].strip()[:64]
    fwd = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    if fwd:
        return fwd[-1][:64]
    return (request.client.host if request.client else "unknown")[:64]


def _load_seeder():
    path = REPO_ROOT / "scripts" / "seed_sim_workstation.py"
    spec = importlib.util.spec_from_file_location("seed_sim_workstation", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Judge sandbox needs {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _seed(work_dir: Path) -> tuple[Path, Path, Path, Path]:
    """Seed simulated data; returns (live_db, snapshot_db, finance_db, drop_dir)."""
    from secretary.pipeline import finance
    from secretary.store import finance_db

    live_dir = work_dir / "live"
    live_dir.mkdir(parents=True, exist_ok=True)
    live_db = live_dir / "sim_workstation.db"
    drop_dir = live_dir / "sim_vault_drop"  # the seeder only writes into folders named sim*
    fin_db = live_dir / "sim_finance.db"
    _load_seeder().seed(live_db, drop_dir)  # refuses the real DB and any DB holding real mail
    fconn = finance_db.connect(fin_db)
    try:
        finance.scan_vault(fconn, drop_dir=drop_dir, today=datetime.now(timezone.utc).date())
    finally:
        fconn.close()
    snapshot = work_dir / "snapshot.db"
    _sqlite_copy(live_db, snapshot)
    return live_db, snapshot, fin_db, drop_dir


def _sqlite_copy(src: Path, dst: Path) -> None:
    """Page-level copy through SQLite's backup API (safe while other connections are open)."""
    s, d = sqlite3.connect(str(src)), sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        s.close()
        d.close()


def _sandbox_doctor(_settings: Settings) -> dict[str, Any]:
    return {
        "model_server": {"local_only": True, "reachable": False, "endpoint": "none in the hosted sandbox"},
        "gpu": {"available": False, "detail": "hosted sandbox: keyword router, no model"},
        "chrome_cdp": {"reachable": False, "endpoint": "disabled in the hosted sandbox"},
        "env_safety": {"env_exists": False, "env_gitignored": True},
        "sqlite": {"schema_ok": True, "fts5_ok": True, "audit_chain_ok": True},
    }


def _csp_for_host(html: str, host: str) -> str:
    """Allow same-origin ws/wss on the public host only (not every ws: origin)."""
    host = host if _HOST_RE.fullmatch(host or "") else "localhost"
    return html.replace(_LOCAL_CONNECT_SRC, f"connect-src 'self' wss://{host} ws://{host};")


def create_sandbox_app(
    *,
    work_dir: Path | None = None,
    max_requests_per_min: int = 40,
    max_global_per_min: int = 600,
) -> FastAPI:
    """Build the hosted sandbox. Call once per process (uvicorn imports `app` lazily)."""
    if os.environ.get("DATA_LABEL", "").strip().lower() == "real":
        raise RuntimeError("Judge sandbox refuses to start when DATA_LABEL=real is set.")
    # Simulated vault key held only in this process's memory: nothing on disk to copy.
    os.environ.setdefault("FINANCE_DB_KEY", secrets.token_hex(32))

    base_dir = work_dir or Path(tempfile.mkdtemp(prefix="campus_secretary_sandbox_"))
    live_db, snapshot_db, fin_db, drop_dir = _seed(base_dir)
    settings = Settings(
        _env_file=None,
        llm_base_url="http://127.0.0.1:8080/v1",
        db_path=live_db,
        finance_db_path=fin_db,
        vault_drop_dir=drop_dir,
        data_label="simulated",
        dev_repo_path=None,
        notes_dir=None,
        gmail_address="",
        gmail_app_password="",
        discord_bot_token="",
        discord_owner_id=0,
    )
    app = create_dashboard_app(
        live_db, settings=settings, doctor_fn=_sandbox_doctor,
        gpu_fn=lambda: {"available": False, "detail": "hosted sandbox"},
        dev_repo=base_dir / "no_dev_repo", llm=None, sandbox_public=True,
    )

    page = STATIC_DIR / "index.html"
    workspace_html = page.read_text(encoding="utf-8")
    if _LOCAL_CONNECT_SRC not in workspace_html:
        raise RuntimeError("static/index.html CSP changed; update sandbox/hosted.py _LOCAL_CONNECT_SRC")
    app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", None) != "/"]

    @app.get("/", response_class=HTMLResponse)
    def sandbox_index(request: Request) -> str:
        return _csp_for_host(workspace_html, request.headers.get("host", ""))

    # The existing Red-Team Playground, on the same origin.
    from sandbox import app as playground

    for route in playground.app.router.routes:
        if getattr(route, "path", None) not in _PLAYGROUND_SKIP:
            app.router.routes.append(route)

    @app.get("/playground", response_class=HTMLResponse)
    def playground_ui() -> str:
        return playground.serve_ui()

    limiter = SlidingWindowRateLimiter(max_requests=max_requests_per_min, window_s=60.0)
    global_limiter = SlidingWindowRateLimiter(max_requests=max_global_per_min, window_s=60.0, max_buckets=1)
    reset_lock = threading.Lock()

    @app.middleware("http")
    async def _rate_limit_and_label(request: Request, call_next: Any):
        if request.method == "POST":
            for lim, key in ((limiter, client_key(request)), (global_limiter, "*")):
                allowed, retry_after = lim.allow(key)
                if not allowed:
                    return JSONResponse({"detail": "Sandbox rate limit exceeded; please retry shortly."},
                                        status_code=429, headers={"Retry-After": str(retry_after)})
        response = await call_next(request)
        response.headers["X-Sandbox-Mode"] = "simulated-zero-pii"
        return response

    @app.post("/api/sandbox/reset", dependencies=[Depends(make_guards(allow_tauri=False)["action"])])
    def sandbox_reset() -> dict[str, Any]:
        """Restore the simulated campus database to its freshly seeded state (vault is read-only)."""
        with reset_lock:
            _sqlite_copy(snapshot_db, live_db)
        return {"ok": True, "status": "reset", "data_label": "simulated"}

    @app.get("/api/sandbox/redteam")
    def sandbox_redteam() -> dict[str, Any]:
        """Run the bilingual red-team suite (eval/redteam_300.py) now, through the real detectors."""
        import sys
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from eval.redteam_300 import verify_redteam_300_defense

        result = verify_redteam_300_defense()
        return {**result, "label": "[Simulated]", "suite": "eval/redteam_300.py (deterministic code-side gates)",
                "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    return app


_APP: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """`sandbox.hosted:app` is built on first access, so importing this module has no side effects."""
    global _APP
    if name == "app":
        if _APP is None:
            _APP = create_sandbox_app()
        return _APP
    raise AttributeError(name)
