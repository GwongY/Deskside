"""Routes for fast, memory-only Gmail verification codes.

Security & privacy:
- `GET /api/codes` requires `X-Secretary-Request: 1` (and own Origin if sent) and returns
  `Cache-Control: no-store`.
- All mutating endpoints sit behind the standard cross-site guards (`guard_action` / `guard_mutation`).
- Codes are never written to SQLite, logs, audit, telemetry, or exports.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from secretary.dashboard.parts import DashboardParts
from secretary.dashboard.payloads import CodesTogglePayload
from secretary.safety.cross_site import check_cross_site

_CODE_ID_RE = re.compile(r"^[0-9a-f]{12}$")


def register(app: FastAPI, parts: DashboardParts) -> None:
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    _now = parts._now
    codes_clipboard = parts.codes_clipboard
    codes_store = parts.codes_store
    codes_watcher = parts.codes_watcher
    guard_action = parts.guard_action
    guard_mutation = parts.guard_mutation
    sandbox_public = parts.sandbox_public

    @app.get("/api/codes")
    def api_codes_list(request: Request) -> JSONResponse:
        check_cross_site(request, allow_tauri=not sandbox_public)
        now = _now()
        if sandbox_public:
            payload: dict[str, Any] = {
                "enabled": False,
                "codes": [],
                "accounts": [],
                "cooldown_remaining_s": 0.0,
            }
        else:
            entries = codes_store.list_active(now=now)
            payload = {
                "enabled": codes_watcher.is_enabled(),
                "codes": [e.to_api_dict(now=now) for e in entries],
                "accounts": codes_watcher.account_states(),
                "cooldown_remaining_s": round(codes_watcher.check_now_cooldown_remaining(), 1),
            }
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.post("/api/codes/{code_id}/copy", dependencies=[Depends(guard_action)])
    def api_codes_copy(code_id: str) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        if not _CODE_ID_RE.match(code_id or ""):
            raise HTTPException(status_code=404, detail="Code not found or expired.")
        entry = codes_store.get(code_id, now=_now())
        if entry is None:
            raise HTTPException(status_code=404, detail="Code not found or expired.")
        copied = codes_clipboard.copy(entry.code)
        return {"ok": copied, "clear_after_s": 60}

    @app.post("/api/codes/{code_id}/dismiss", dependencies=[Depends(guard_action)])
    def api_codes_dismiss(code_id: str) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        if not _CODE_ID_RE.match(code_id or ""):
            return {"ok": True, "dismissed": False}
        dismissed = codes_store.dismiss(code_id)
        return {"ok": True, "dismissed": dismissed}

    @app.post("/api/codes/check-now", dependencies=[Depends(guard_action)])
    async def api_codes_check_now() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        res = await asyncio.to_thread(codes_watcher.check_now)
        if res.get("rate_limited"):
            raise HTTPException(
                status_code=429,
                detail=f"Wait {res.get('retry_after_s', 5)} s before checking again.",
            )
        return res

    @app.post("/api/codes/toggle", dependencies=[Depends(guard_mutation)])
    async def api_codes_toggle(body: CodesTogglePayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        enabled = await asyncio.to_thread(codes_watcher.set_enabled, body.enabled)
        return {
            "ok": True,
            "enabled": enabled,
            "accounts": codes_watcher.account_states(),
        }
