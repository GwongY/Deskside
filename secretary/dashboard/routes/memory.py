"""Personal details, privacy report, promo senders, what is remembered, account vaults."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request

from secretary import mydata, privacy_report
from secretary.bot import commands
from secretary.dashboard.parts import DashboardParts
from secretary.dashboard.payloads import ConfirmPayload
from secretary.safety import egress, personal_detail
from secretary.store.db import connect


def register(app: FastAPI, parts: DashboardParts) -> None:
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    _no_privacy_in_sandbox = parts._no_privacy_in_sandbox
    _now = parts._now
    chat_service = parts.chat_service
    db_path = parts.db_path
    guard_action = parts.guard_action
    guard_mutation = parts.guard_mutation
    sandbox_public = parts.sandbox_public
    settings = parts.settings

    # ---------------- sensitive personal details (docs/FORM_FILL_SPEC.md section 3) ----------------
    def _no_details_in_sandbox() -> None:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Personal details are off in the public sandbox.")

    def _detail_key(key: str) -> str:
        if key not in personal_detail.KEYS:
            raise HTTPException(status_code=404, detail="Unknown detail.")
        return key

    @app.get("/api/personal-details")
    def api_personal_details() -> dict[str, Any]:
        _no_details_in_sandbox()
        return {"details": chat_service.personal_details_view()}  # masked values only

    @app.put("/api/personal-details/{key}", dependencies=[Depends(guard_mutation)])
    async def api_personal_detail_put(key: str, request: Request) -> dict[str, Any]:
        _no_details_in_sandbox()
        _detail_key(key)
        raw = await request.body()
        if len(raw) > 2000:
            raise HTTPException(status_code=413, detail="That value is too long.")
        try:  # parsed by hand: a framework validation error would echo the value back
            value = json.loads(raw.decode("utf-8")).get("value")
        except (ValueError, AttributeError):
            value = None
        if not isinstance(value, str):
            raise HTTPException(status_code=400, detail="Send {\"value\": \"...\"}.")
        try:
            masked = await asyncio.to_thread(chat_service.set_personal_detail_value, key, value)
        except personal_detail.PersonalDetailError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "key": key, "masked": masked}

    @app.delete("/api/personal-details/{key}", dependencies=[Depends(guard_action)])
    async def api_personal_detail_delete(key: str) -> dict[str, Any]:
        _no_details_in_sandbox()
        _detail_key(key)
        gone = await asyncio.to_thread(chat_service.delete_personal_detail_value, key)
        return {"ok": True, "key": key, "deleted": gone}

    @app.get("/api/my-data")
    def api_my_data() -> dict[str, Any]:
        """What is stored about you: counts per source, lists you can correct. Names only, no paths,
        personal details masked."""
        _no_my_data_in_sandbox()
        vault = chat_service.open_vault()
        conn = connect(db_path)
        try:
            return mydata.inventory(conn, settings, vault)
        finally:
            conn.close()
            if vault is not None:
                vault.close()

    @app.get("/api/privacy-report")
    def api_privacy_report(days: int = Query(7, ge=1, le=90)) -> dict[str, Any]:
        """The privacy report without the self-test (that is a POST: it takes a while and runs code)."""
        _no_privacy_in_sandbox()
        conn = connect(db_path)
        try:
            egress.flush(conn, _now())  # this process's own counts first
            return privacy_report.build_privacy_report(conn, settings, now=_now(), run_selftest=False, days=days)
        finally:
            conn.close()

    @app.get("/api/promo-senders")
    def api_promo_senders() -> dict[str, Any]:
        """Promo and newsletter senders of the last 30 days, for the cleanup card (docs/LOYAL_UPGRADES_SPEC.md B1)."""
        from secretary import promo_cleanup

        conn = connect(db_path)
        try:
            return {"senders": [p.as_dict() for p in promo_cleanup.list_promo_senders(conn, now=_now())]}
        finally:
            conn.close()

    @app.post("/api/promo-senders", dependencies=[Depends(guard_mutation)])
    def api_promo_sender_action(body: dict[str, Any]) -> dict[str, Any]:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Changes are off in the public sandbox.")
        from secretary import promo_cleanup, unsubscribe

        sender, action = str(body.get("sender") or ""), str(body.get("action") or "")
        if action not in ("keep", "unsubscribe", "clear") or not sender:
            raise HTTPException(status_code=400, detail="sender and action (keep, unsubscribe or clear) are needed")
        conn = connect(db_path)
        try:
            if action == "unsubscribe":
                res = promo_cleanup.unsubscribe_sender(
                    conn, sender, settings=settings, now=_now(),
                    allow_network=not sandbox_public,
                    browser_runner=getattr(chat_service, "_unsubscribe_runner", None),
                    resolver=getattr(chat_service, "_unsubscribe_resolver", None),
                )
                return {
                    "ok": res.skip_saved,
                    "status": res.status,
                    "host": res.host,
                    "reason": res.reason,
                    "message": unsubscribe.format_reply(res),
                    "unsubscribe_url": res.unsubscribe_url if (res.status == unsubscribe.STATUS_NEEDS_YOU and not res.link_warning) else None,
                    "unsubscribe_mailto": res.unsubscribe_mailto,
                    "link_warning": res.link_warning,
                }
            return promo_cleanup.apply(conn, sender, action, now=_now())
        finally:
            conn.close()

    @app.get("/api/remembered")
    def api_remembered() -> dict[str, Any]:
        """What I remember about you, and what the model is told about you (docs/LOYAL_UPGRADES_SPEC.md B2)."""
        _no_my_data_in_sandbox()
        from secretary import memory_view

        vault = chat_service.open_vault()
        conn = connect(db_path)
        try:
            return memory_view.sections(conn, settings, vault)
        finally:
            conn.close()
            if vault is not None:
                vault.close()

    @app.post("/api/remembered/forget", dependencies=[Depends(guard_mutation)])
    def api_memory_forget(body: dict[str, Any]) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        from secretary import memory_view
        from secretary.pipeline.collect import requeue_after_prefs_change

        kind, key = str(body.get("kind") or ""), str(body.get("key") or "")
        if kind not in memory_view.FORGET_KINDS or not key:
            raise HTTPException(status_code=400, detail="kind and key are needed")
        conn = connect(db_path)
        try:
            result = memory_view.forget(conn, kind, key, now=_now())
            if result["ok"] and kind != "profile":
                requeue_after_prefs_change(conn, now=_now(), use_model=settings.llm_triage)
            return result
        finally:
            conn.close()

    @app.post("/api/remembered/interest", dependencies=[Depends(guard_mutation)])
    def api_memory_interest(body: dict[str, Any]) -> dict[str, Any]:
        """Keep or skip mail about a topic: the same change (audit, undo, re-check) as chat and /interests."""
        _no_my_data_in_sandbox()
        from secretary import prefs

        choice, terms = body.get("choice"), prefs._clean_terms(str(body.get("term") or ""))
        if choice not in ("keep", "skip") or not terms:
            raise HTTPException(status_code=400,
                                detail=f"Type a topic of up to {prefs.MAX_TERM_LEN} letters, then choose Keep or Skip.")
        conn = connect(db_path)
        try:
            commands.cmd_interests(conn, now=_now(), use_model=settings.llm_triage, **{choice: ", ".join(terms)})
            cur = prefs.load_interests(conn)
        finally:
            conn.close()
        if not set(terms) <= set(cur.keep if choice == "keep" else cur.skip):
            return {"ok": False, "message": f"That list is full ({prefs.MAX_TERMS} topics). Forget one first."}
        verb = "keep" if choice == "keep" else "skip"
        return {"ok": True, "message": f"Saved: I will {verb} mail about {', '.join(terms)}. "
                                       "You can undo this from the timeline."}

    @app.get("/api/accounts")
    def api_accounts() -> dict[str, Any]:
        """Account vaults (docs/LOYAL_UPGRADES_SPEC.md B4): label, size, encryption, key and last move. No path."""
        _no_my_data_in_sandbox()
        from secretary.store import account_vault

        conn = connect(db_path)
        try:
            return {"enabled": bool(settings.account_vaults), "encryption": account_vault.encrypted(),
                    "accounts": account_vault.list_accounts(conn, mail_address=settings.gmail_address)}
        finally:
            conn.close()

    @app.post("/api/accounts/forget", dependencies=[Depends(guard_mutation)])
    def api_accounts_forget(body: dict[str, Any]) -> dict[str, Any]:
        """Forget one account: without confirm it only counts; with confirm it deletes its rows, vault and key."""
        _no_my_data_in_sandbox()
        from secretary.store import account_vault

        account = str(body.get("account") or "")
        conn = connect(db_path)
        try:
            r = account_vault.forget_account(conn, account, now=_now(), mail_address=settings.gmail_address,
                                             confirm=body.get("confirm") is True)
        finally:
            conn.close()
        if not r["ok"]:
            raise HTTPException(status_code=404, detail=r["message"])
        return r

    # ---------------- buttons for steps that were command-only (test plan, PR #16) ----------------
    def _without_bot(fn):  # noqa: ANN001
        """Run a whole-database change only while the Discord bot (which runs collect) is closed: holding its
        lock proves it is not writing now. The dashboard itself is this process."""
        from secretary.store.instance_lock import DatabaseInUse, acquire_db_lock

        try:
            lock = acquire_db_lock(db_path, role="bot")
        except DatabaseInUse:
            raise HTTPException(status_code=409, detail="Close the Discord bot first: it may be collecting mail "
                                                        "right now. Then press the button again.") from None
        try:
            return fn()
        finally:
            lock.release()

    @app.get("/api/accounts/move-preview")
    def api_accounts_move_preview() -> dict[str, Any]:
        """Dry run of moving stored message text into the account vaults: counts only, nothing changes."""
        _no_my_data_in_sandbox()
        from secretary.store import account_vault

        conn = connect(db_path)
        try:
            res = account_vault.move_processed(conn, now=_now(), mail_address=settings.gmail_address, dry_run=True)
        finally:
            conn.close()
        return {"total": res.total, "per_account": res.per_account, "enabled": bool(settings.account_vaults),
                "encryption": account_vault.encrypted()}

    @app.post("/api/accounts/move", dependencies=[Depends(guard_mutation)])
    def api_accounts_move(body: ConfirmPayload) -> dict[str, Any]:
        """Move stored message text into the account vaults, after a backup of the main database."""
        _no_my_data_in_sandbox()
        if body.confirm is not True:
            raise HTTPException(status_code=400, detail="Confirm the move first.")
        from secretary.store import account_vault

        if not account_vault.encrypted():
            raise HTTPException(status_code=409, detail="Encryption is not installed on this PC, so nothing was "
                                                        "moved. Install the vault extra first.")

        def go() -> dict[str, Any]:
            conn = connect(db_path)
            try:
                res = account_vault.move_processed(conn, now=_now(), mail_address=settings.gmail_address,
                                                   backup=True)
            finally:
                conn.close()
            msg = f"Moved {res.total} message{'s' if res.total != 1 else ''} into account vaults."
            if res.backup:
                msg += f" A backup of the main database was saved first (data/backup/{res.backup})."
            if not settings.account_vaults:
                msg += " Turn account vaults on so new mail moves after each collect."
            return {"ok": True, "total": res.total, "per_account": res.per_account, "backup": res.backup,
                    "message": msg}

        return _without_bot(go)

    @app.post("/api/accounts/rollback", dependencies=[Depends(guard_mutation)])
    def api_accounts_rollback(body: ConfirmPayload) -> dict[str, Any]:
        """Put every message text back into the main database. Vault files are deleted only if all came back."""
        _no_my_data_in_sandbox()
        if body.confirm is not True:
            raise HTTPException(status_code=400, detail="Confirm first.")
        from secretary.store import account_vault

        def go() -> dict[str, Any]:
            conn = connect(db_path)
            try:
                r = account_vault.rollback(conn, now=_now())
            finally:
                conn.close()
            msg = (f"Put back {r['restored']} message{'s' if r['restored'] != 1 else ''}; "
                   f"deleted {r['deleted_vaults']} vault file{'s' if r['deleted_vaults'] != 1 else ''}.")
            if r["missing"]:
                msg += f" {r['missing']} could not be found, so the vault files were kept."
            elif settings.account_vaults:
                msg += " Turn account vaults off, or new mail moves again after the next collect."
            return {"ok": not r["missing"], **r, "message": msg}

        return _without_bot(go)
