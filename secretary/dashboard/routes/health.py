"""Dashboard routes for local health summaries (Apple Health export.zip / export.xml).

Strict privacy rules:
- Off in the public sandbox.
- Every mutating route uses a cross-site guard (`guard_mutation`, `guard_action`, `guard_file`).
- Refuses to store anything when SQLCipher encryption is missing or disabled, saying what to install.
- Streams uploads to a temporary file deleted immediately after parsing; never unpacks XML to disk.
- Never deletes the student's export file from their drop folder.
- Never logs health figures, raw records, or health words.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Request

from secretary import settings_edit
from secretary.collectors import health_drop
from secretary.dashboard.parts import DashboardParts
from secretary.dashboard.payloads import (
    ConfirmPayload, HealthSettingsPayload, HealthTypedDeletePayload, HealthTypedPayload,
)
from secretary.pipeline import health as health_pipe
from secretary.pipeline import health_typed
from secretary.store import finance_db, repo
from secretary.store.db import connect

MAX_UPLOAD_BYTES = health_drop.MAX_XML_BYTES


def register(app: FastAPI, parts: DashboardParts) -> None:
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    _now = parts._now
    chat_service = parts.chat_service
    db_path = parts.db_path
    guard_action = parts.guard_action
    guard_file = parts.guard_file
    guard_mutation = parts.guard_mutation
    sandbox_public = parts.sandbox_public
    settings = parts.settings

    manager = health_drop.HealthImportManager()
    app.state.health_import_manager = manager

    def _safe_filename(raw: str) -> str:
        name = Path((raw or "").replace("\\", "/")).name.strip()
        if name.lower().endswith(".xml"):
            return "export.xml"
        return "export.zip"

    def _run_file_import(
        file_path: Path,
        *,
        cleanup_dir: Path | None = None,
    ) -> bool:
        def worker(cancel_ev: threading.Event, on_progress: Callable[[int, int], None]) -> dict[str, Any]:
            try:
                parsed = health_drop.parse_health_file(
                    file_path,
                    cancel_event=cancel_ev,
                    on_progress=on_progress,
                )
                return health_pipe.store_parsed_export(
                    settings.finance_db_path,
                    parsed,
                    now=_now(),
                )
            finally:
                if cleanup_dir is not None:
                    shutil.rmtree(cleanup_dir, ignore_errors=True)

        started = manager.start(worker)
        if not started and cleanup_dir is not None:
            shutil.rmtree(cleanup_dir, ignore_errors=True)
        return started

    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        enc_ok, enc_reason = finance_db.health_encryption_ok(settings.finance_db_path)
        vault = None
        if enc_ok and settings.finance_db_path.exists():
            vault = chat_service.open_vault()
        try:
            card = health_pipe.build_health_card(
                vault,
                encrypted_ok=enc_ok,
                encrypt_reason=enc_reason,
                today=_now().astimezone(settings.tz).date(),
            )
        finally:
            if vault is not None:
                vault.close()
        drop = getattr(settings, "health_drop_dir", None)
        waiting = len(health_drop.find_drop_files(drop)) if drop is not None else 0
        card["import_status"] = manager.status()
        card["drop_dir_configured"] = drop is not None
        card["drop_dir"] = str(drop) if drop is not None else ""
        card["drop_files_waiting"] = waiting
        card["lighter_day_enabled"] = bool(getattr(settings, "health_lighter_day", False))
        return card

    @app.get("/api/health/import-status")
    def api_health_import_status() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        return manager.status()

    @app.post("/api/health/import/cancel", dependencies=[Depends(guard_action)])
    def api_health_import_cancel() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        cancelled = manager.cancel()
        return {"ok": True, "cancelled": cancelled, "status": manager.status()}

    @app.post("/api/health/upload", dependencies=[Depends(guard_file)])
    async def api_health_upload(request: Request) -> dict[str, Any]:
        """Upload export.zip or export.xml. Streams straight to a temp file (deleted right after),
        never unpacks XML to disk, and parses in the background with progress + Cancel."""
        _no_my_data_in_sandbox()
        enc_ok, enc_reason = finance_db.health_encryption_ok(settings.finance_db_path)
        if not enc_ok:
            raise HTTPException(status_code=409, detail=enc_reason)
        if manager.is_running():
            raise HTTPException(status_code=409, detail="An import is already running.")

        tmp_dir = Path(tempfile.mkdtemp(prefix="health_up_"))
        filename = _safe_filename(request.headers.get("x-filename", ""))
        dest = tmp_dir / filename
        total = 0
        try:
            with dest.open("wb") as out:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        raise HTTPException(status_code=413, detail="That file is larger than 4 GB.")
                    out.write(chunk)
        except Exception:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise
        if total == 0:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail="The file is empty.")

        if not _run_file_import(dest, cleanup_dir=tmp_dir):
            raise HTTPException(status_code=409, detail="An import is already running.")
        return {
            "ok": True,
            "started": True,
            "status": manager.status(),
            "file_note": health_drop.UNENCRYPTED_FILE_NOTE,
        }

    @app.post("/api/health/scan", dependencies=[Depends(guard_action)])
    def api_health_scan() -> dict[str, Any]:
        """Import the newest export.zip or export.xml from the configured drop folder.
        Never deletes the student's export file."""
        _no_my_data_in_sandbox()
        enc_ok, enc_reason = finance_db.health_encryption_ok(settings.finance_db_path)
        if not enc_ok:
            raise HTTPException(status_code=409, detail=enc_reason)
        drop = getattr(settings, "health_drop_dir", None)
        if drop is None:
            raise HTTPException(status_code=400, detail="Set a Health export folder in Settings first.")
        files = health_drop.find_drop_files(drop)
        if not files:
            return {
                "ok": False,
                "started": False,
                "message": "No export.zip or export.xml file was found in your Health folder.",
                "file_note": health_drop.UNENCRYPTED_FILE_NOTE,
            }
        if not _run_file_import(files[0], cleanup_dir=None):
            raise HTTPException(status_code=409, detail="An import is already running.")
        return {
            "ok": True,
            "started": True,
            "file_name": files[0].name,
            "status": manager.status(),
            "file_note": health_drop.UNENCRYPTED_FILE_NOTE,
        }

    @app.post("/api/health/delete", dependencies=[Depends(guard_mutation)])
    def api_health_delete(body: ConfirmPayload) -> dict[str, Any]:
        """Delete all stored health summaries and metadata from the encrypted vault."""
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first.")
        vault = chat_service.open_vault()
        if vault is None:
            raise HTTPException(status_code=409, detail="The encrypted vault is closed.")
        try:
            counts = health_pipe.delete_all_health_data(vault)
        finally:
            vault.close()
        rows = counts["health_daily"] + counts["health_typed"]
        conn = connect(db_path)
        try:
            # Record counts only — no health figures or words.
            repo.audit(conn, "owner", "vault_section_cleared", {"rows": rows}, now=_now())
        finally:
            conn.close()
        return {
            "ok": True,
            "deleted_rows": rows,
            "message": "Deleted all stored health data. " + health_drop.UNENCRYPTED_FILE_NOTE,
        }

    def _typed_vault() -> Any:
        enc_ok, enc_reason = finance_db.health_encryption_ok(settings.finance_db_path)
        if not enc_ok:
            raise HTTPException(status_code=409, detail=enc_reason)
        vault = chat_service.open_vault()
        if vault is None:
            raise HTTPException(status_code=409, detail="The encrypted vault is closed.")
        return vault

    @app.post("/api/health/typed", dependencies=[Depends(guard_mutation)])
    def api_health_typed(body: HealthTypedPayload) -> dict[str, Any]:
        """Save the numbers the owner typed for one day."""
        _no_my_data_in_sandbox()
        now = _now()
        vault = _typed_vault()
        try:
            health_typed.save_day(vault, body.day, body.values, now=now, replace=body.replace,
                                  today=now.astimezone(settings.tz).date())
        except health_typed.TypedHealthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            vault.close()
        return {"ok": True, "message": f"Saved for {health_typed.day_label(body.day)}."}

    @app.post("/api/health/typed/delete", dependencies=[Depends(guard_mutation)])
    def api_health_typed_delete(body: HealthTypedDeletePayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first.")
        vault = _typed_vault()
        try:
            health_typed.remove_day(vault, body.day, now=_now())
        finally:
            vault.close()
        return {"ok": True, "message": f"Removed what you typed for {health_typed.day_label(body.day)}."}

    @app.post("/api/health/lighter-day/accept", dependencies=[Depends(guard_action)])
    def api_health_lighter_day_accept() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            return health_pipe.accept_lighter_day(conn, settings, now=_now())
        finally:
            conn.close()

    @app.post("/api/health/lighter-day/dismiss", dependencies=[Depends(guard_action)])
    def api_health_lighter_day_dismiss() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            return health_pipe.dismiss_lighter_day(conn, settings, now=_now())
        finally:
            conn.close()

    @app.post("/api/health/settings", dependencies=[Depends(guard_mutation)])
    def api_health_settings(body: HealthSettingsPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            if body.lighter_day is not None:
                repo.set_setting(conn, settings_edit.OVERRIDE_PREFIX + "health_lighter_day", json.dumps(bool(body.lighter_day)))
            if body.drop_dir is not None:
                raw = body.drop_dir.strip()
                if not raw:
                    repo.set_setting(conn, settings_edit.OVERRIDE_PREFIX + "health_drop_dir", json.dumps("off"))
                else:
                    p = Path(raw).expanduser()
                    if not p.is_absolute() or not p.is_dir():
                        raise HTTPException(status_code=400, detail="Give the full path of an existing folder on this PC.")
                    repo.set_setting(conn, settings_edit.OVERRIDE_PREFIX + "health_drop_dir", json.dumps(str(p)))
            settings_edit.refresh_live(conn)
            settings_edit.apply_overrides(settings, conn)
        finally:
            conn.close()
        drop = getattr(settings, "health_drop_dir", None)
        return {
            "ok": True,
            "lighter_day_enabled": bool(getattr(settings, "health_lighter_day", False)),
            "drop_dir": str(drop) if drop is not None else "",
            "drop_dir_configured": drop is not None,
        }
