"""The vault PIN: status, set, unlock, lock, change, turn off."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException

from secretary.dashboard.home import build_home
from secretary.dashboard.parts import DashboardParts
from secretary.dashboard.payloads import (
    PassphraseChangePayload, PassphraseSetupPayload, PassphraseUnlockPayload, RestageEmailPayload,
)
from secretary.dashboard.test_attack import quarantine_count
from secretary.store import vault_lock
from secretary.store.db import connect


def register(app: FastAPI, parts: DashboardParts) -> None:
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    _now = parts._now
    _on_unlocked = parts._on_unlocked
    approval_broker = parts.approval_broker
    chat_service = parts.chat_service
    data_dir = parts.data_dir
    db_path = parts.db_path
    guard_action = parts.guard_action
    guard_mutation = parts.guard_mutation
    sandbox_public = parts.sandbox_public
    settings = parts.settings

    # ---------------- passphrase vault lock (RAM-only key) ----------------
    @app.get("/api/vault/lock")
    def api_vault_lock_status() -> dict[str, Any]:
        st = vault_lock.status(data_dir, db_path=Path(db_path), finance_db_path=Path(settings.finance_db_path))
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return st

    @app.post("/api/vault/lock/setup", dependencies=[Depends(guard_mutation)])
    async def api_vault_lock_setup(body: PassphraseSetupPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            st = await asyncio.to_thread(
                vault_lock.enable_passphrase,
                data_dir,
                body.passphrase,
                db_path=Path(db_path),
                finance_db_path=Path(settings.finance_db_path),
                auto_lock_minutes=body.auto_lock_minutes,
                scope=body.scope,
            )
        except vault_lock.VaultLockError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return {"ok": True, **st}

    @app.post("/api/vault/unlock", dependencies=[Depends(guard_mutation)])
    async def api_vault_unlock(body: PassphraseUnlockPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            st = await asyncio.to_thread(
                vault_lock.unlock,
                data_dir,
                body.passphrase,
                db_path=Path(db_path),
                finance_db_path=Path(settings.finance_db_path),
            )
        except vault_lock.VaultLockError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from None
        await asyncio.to_thread(_on_unlocked)
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return {"ok": True, **st}

    @app.post("/api/vault/lock", dependencies=[Depends(guard_action)])
    def api_vault_lock_now() -> dict[str, Any]:
        _no_my_data_in_sandbox()
        if not vault_lock.is_passphrase_mode(data_dir):
            raise HTTPException(status_code=400, detail="Passphrase lock is not enabled.")
        vault_lock.lock(data_dir)
        if parts.codes_watcher is not None:
            parts.codes_watcher.on_lock()
        if parts.codes_clipboard is not None:
            parts.codes_clipboard.clear_now_if_matching()
        hm = getattr(app.state, "health_import_manager", None)
        if hm is not None:
            hm.cancel()
        stop_fl = getattr(app.state, "stop_friends_listener", None)
        if callable(stop_fl):
            stop_fl()
        stop_air = getattr(app.state, "stop_ai_room", None)
        if callable(stop_air):
            stop_air()
        if parts.codes_notifier is not None:
            parts.codes_notifier.clear_all()
        st = vault_lock.status(data_dir, db_path=Path(db_path), finance_db_path=Path(settings.finance_db_path))
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return {"ok": True, **st}

    @app.post("/api/vault/lock/change", dependencies=[Depends(guard_mutation)])
    async def api_vault_lock_change(body: PassphraseChangePayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            st = await asyncio.to_thread(
                vault_lock.change_passphrase,
                data_dir,
                body.old_passphrase,
                body.new_passphrase,
                db_path=Path(db_path),
                finance_db_path=Path(settings.finance_db_path),
                auto_lock_minutes=body.auto_lock_minutes,
                scope=body.scope,
            )
        except vault_lock.VaultLockError as exc:
            raise HTTPException(status_code=403 if "Incorrect" in str(exc) else 400, detail=str(exc)) from None
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return {"ok": True, **st}

    @app.post("/api/vault/lock/disable", dependencies=[Depends(guard_mutation)])
    async def api_vault_lock_disable(body: PassphraseUnlockPayload) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        try:
            st = await asyncio.to_thread(
                vault_lock.disable_passphrase,
                data_dir,
                body.passphrase,
                db_path=Path(db_path),
                finance_db_path=Path(settings.finance_db_path),
            )
        except vault_lock.VaultLockError as exc:
            raise HTTPException(status_code=403 if "Incorrect" in str(exc) else 400, detail=str(exc)) from None
        st["shred_drop"] = bool(getattr(settings, "vault_shred_drop", True))
        return {"ok": True, **st}

    # ---------------- editable email approval card restaging ----------------
    @app.post("/api/approvals/restage-email", dependencies=[Depends(guard_mutation)])
    async def api_approvals_restage_email(body: RestageEmailPayload) -> dict[str, Any]:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Email sending is off in the public sandbox.")

        def _split_addrs(val: list[str] | str) -> list[str]:
            if isinstance(val, list):
                return [s.strip() for s in val if s and s.strip()]
            return [s.strip() for s in re.split(r"[,;\s]+", val or "") if s.strip()]

        try:
            card = await asyncio.to_thread(
                chat_service.restage_email_approval,
                approval_broker,
                token_id=body.token_id,
                to=_split_addrs(body.to),
                cc=_split_addrs(body.cc),
                subject=body.subject,
                body=body.body,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, "card": card}

    # ---------------- home screen ----------------
    @app.get("/api/home")
    def api_home() -> dict[str, Any]:
        conn = connect(db_path)
        vault = None
        try:
            health_suggestion = None
            if (
                not parts.sandbox_public
                and bool(getattr(settings, "health_lighter_day", False))
                and settings.finance_db_path.exists()
            ):
                from secretary.pipeline import health as health_pipe
                from secretary.store import finance_db

                enc_ok, _ = finance_db.health_encryption_ok(settings.finance_db_path)
                if enc_ok:
                    vault = chat_service.open_vault()
                    health_suggestion = health_pipe.lighter_day_suggestion(
                        conn, vault, settings, now=_now(),
                    )
            return build_home(
                conn, settings, now=_now(), quarantine_count=quarantine_count(conn),
                health_suggestion=health_suggestion,
            )
        finally:
            conn.close()
            if vault is not None:
                vault.close()
