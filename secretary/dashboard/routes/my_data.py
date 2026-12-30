"""Export, restore, delete, wipe, corrections, lessons and the timeline."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import uuid
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import Response

from secretary import lessons, mydata, requestlog, timeline, undo
from secretary.bot import commands
from secretary.dashboard.parts import DashboardParts
from secretary.dashboard.payloads import (
    ConfirmPayload, ExportPayload, FixDatePayload, ItemTextPayload, MyDataDeletePayload,
    ScamCheckImagePayload, ScamCheckPayload, WipePayload, _one_line,
)
from secretary.pipeline import mail_warn, scam_check
from secretary.pipeline.collect import MUTE_AFTER
from secretary.safety import outbound_preview
from secretary.safety.approval_token import ApprovalError, AutomationBiasGuardError
from secretary.store import repo
from secretary.store.db import connect


def register(app: FastAPI, parts: DashboardParts) -> None:
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    _now = parts._now
    approval_broker = parts.approval_broker
    chat_service = parts.chat_service
    db_path = parts.db_path
    guard_mutation = parts.guard_mutation
    guard_upload = parts.guard_upload
    settings = parts.settings

    def _export_inputs(body: "ExportPayload") -> tuple[list[str], str | None]:
        try:
            chosen = mydata.resolve_categories(body.categories)
            return chosen, (mydata.check_password(body.password) if body.encrypt else None)
        except mydata.ExportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/my-data/export/preview", dependencies=[Depends(guard_mutation)])
    def api_my_data_export_preview(body: ExportPayload) -> dict[str, Any]:
        """What the file would hold (counts per table, whether personal details are in it) before it is made.
        Makes no file; the password is not needed here."""
        _no_my_data_in_sandbox()
        try:
            chosen = mydata.resolve_categories(body.categories)
        except mydata.ExportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        vault = chat_service.open_vault()
        conn = connect(db_path)
        try:
            data = mydata.build_export(conn, settings, vault, now=_now(), categories=chosen)
            manifest = mydata.export_manifest(data)
            manifest["vault_closed"] = "finance_vault" in chosen and vault is None
            return manifest
        finally:
            conn.close()
            if vault is not None:
                vault.close()

    @app.post("/api/my-data/export", dependencies=[Depends(guard_mutation)])
    def api_my_data_export(body: ExportPayload) -> Response:
        """One file with what you chose from both databases. The file holds your personal details in the clear
        unless you lock it with a password (the default in the page), so it needs an explicit confirm; the
        action row keeps counts only."""
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first: the file holds your personal details.")
        chosen, password = _export_inputs(body)
        now = _now()
        vault = chat_service.open_vault()
        conn = connect(db_path)
        try:
            data = mydata.build_export(conn, settings, vault, now=now, categories=chosen)
            payload, filename, media = mydata.make_export_file(data, now=now, password=password)
            mydata.record_export(conn, size=len(payload), zipped=filename.endswith(".zip"),
                                 counts=mydata.export_row_counts(data), now=now,
                                 encrypted=password is not None, categories=chosen)
        finally:
            conn.close()
            if vault is not None:
                vault.close()
        return Response(content=payload, media_type=media, headers={
            "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})

    # ---- restore from an export file (docs/PRIVACY_PROOF_SPEC.md C2). The file is the raw request body
    # (application/octet-stream; no multipart parser is needed). Two steps: preview signs the file's sha256 into
    # a single-use token, restore needs that token and the same bytes again.
    def _restore_password(request: Request) -> str | None:
        """The password for a protected file, as base64 of its UTF-8 text in a header (a header holds only latin-1,
        and it stays out of every URL and JSON body). Used for this request only."""
        raw = request.headers.get("x-export-password-b64")
        if not raw:
            return None
        try:
            return base64.b64decode(raw, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise HTTPException(status_code=400, detail="The password could not be read.") from exc

    async def _restore_body(request: Request) -> bytes:
        _no_my_data_in_sandbox()
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > mydata.RESTORE_MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail="That file is larger than 200 MB.")
        data = await request.body()
        if len(data) > mydata.RESTORE_MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail="That file is larger than 200 MB.")
        if not data:
            raise HTTPException(status_code=400, detail="The file is empty.")
        return data

    @app.post("/api/my-data/restore/preview", dependencies=[Depends(guard_upload)])
    async def api_my_data_restore_preview(request: Request) -> dict[str, Any]:
        data = await _restore_body(request)
        password = _restore_password(request)

        def work() -> dict[str, Any]:
            vault = chat_service.open_vault()
            conn = connect(db_path)
            try:
                try:
                    plan = mydata.plan_restore(conn, data, vault=vault, password=password)
                except mydata.RestoreError as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                proposal = approval_broker.propose(
                    action_type="restore_my_data", target=plan.sha256, arguments={"sha256": plan.sha256},
                    diff_summary=f"Restore from a file: {plan.counts_line()}")
                return {"ok": True, "plan": plan.as_dict(), "token_id": proposal.token_id,
                        "signature": proposal.signature, "expires_at": proposal.expires_at,
                        "preview": outbound_preview.preview("restore_my_data", proposal.arguments, settings)}
            finally:
                conn.close()
                if vault is not None:
                    vault.close()
        return await asyncio.to_thread(work)

    @app.post("/api/my-data/restore", dependencies=[Depends(guard_upload)])
    async def api_my_data_restore(request: Request) -> dict[str, Any]:
        data = await _restore_body(request)
        password = _restore_password(request)
        sha = hashlib.sha256(data).hexdigest()
        try:
            approval_broker.verify_and_consume(
                token_id=request.headers.get("x-restore-token-id", ""),
                signature=request.headers.get("x-restore-signature", ""),
                action_type="restore_my_data", target=sha, arguments={"sha256": sha},
                diff_acknowledged=request.headers.get("x-diff-acknowledged") == "1")
        except AutomationBiasGuardError as exc:
            raise HTTPException(status_code=428, detail=str(exc)) from exc
        except ApprovalError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        def work() -> dict[str, Any]:
            vault = chat_service.open_vault()
            conn = connect(db_path)
            try:
                try:
                    return mydata.execute_restore(conn, vault, data, expected_sha256=sha, now=_now(),
                                                  password=password)
                except mydata.RestoreError as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
            finally:
                conn.close()
                if vault is not None:
                    vault.close()
        result = await asyncio.to_thread(work)
        return {"ok": True, **result}

    def _my_data_delete(scope: str, key: str, confirm: bool) -> dict[str, Any]:
        _no_my_data_in_sandbox()
        vault = chat_service.open_vault() if scope in ("personal_detail", "health") else None
        conn = connect(db_path)
        try:
            plan = mydata.plan_delete(conn, scope, key, vault=vault)
            if plan is None:
                raise HTTPException(status_code=404, detail="There is nothing like that to delete.")
            if not confirm:  # the confirm dialog lists these counts
                return {"ok": True, "confirmed": False, "scope": scope, "key": plan.key, "label": plan.label,
                        "counts": plan.counts, "counts_line": plan.counts_line(), "mutes_sender": plan.mute is not None}
            try:
                done = mydata.execute_delete(conn, vault, plan.arguments(), now=_now(), tier="T1",
                                             mute_threshold=MUTE_AFTER, run_ref=f"my-data-{uuid.uuid4().hex[:12]}")
            except mydata.DeleteError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return {"ok": True, "confirmed": True, "scope": scope, "counts": done["counts"],
                    "message": mydata.result_text(scope, done["counts"])}
        finally:
            conn.close()
            if vault is not None:
                vault.close()

    @app.post("/api/my-data/delete", dependencies=[Depends(guard_mutation)])
    def api_my_data_delete(body: MyDataDeletePayload) -> dict[str, Any]:
        """Delete one item, everything from one sender or source (and mute it), one contact, one personal
        detail or the notes index. With confirm false it only returns the counts for the dialog."""
        return _my_data_delete(body.scope, body.key, body.confirm)

    @app.delete("/api/contacts/{address}", dependencies=[Depends(guard_mutation)])
    def api_contact_delete(address: str, body: ConfirmPayload) -> dict[str, Any]:
        return _my_data_delete("contact", address, body.confirm)

    @app.post("/api/my-data/wipe", dependencies=[Depends(guard_mutation)])
    def api_my_data_wipe(body: WipePayload) -> dict[str, Any]:
        """Delete everything (`decommission_wipe`). Needs the typed word DELETE; nothing is touched without it."""
        _no_my_data_in_sandbox()
        if body.confirm_text != mydata.WIPE_WORD:
            raise HTTPException(status_code=400, detail=f"Type {mydata.WIPE_WORD} (capital letters) to delete everything.")
        receipt = mydata.wipe_everything(settings, now=_now())
        return {"ok": True, "message": "Everything stored on this PC was deleted.", **receipt}

    @app.patch("/api/items/{item_id}", dependencies=[Depends(guard_mutation)])
    def api_item_patch(item_id: int, body: ItemTextPayload) -> dict[str, Any]:
        """Correct an item's title and/or course (typed by you, one line, at most 120 characters)."""
        _no_my_data_in_sandbox()
        try:
            title, course = _one_line(body.title), _one_line(body.course)
        except ValueError:
            raise HTTPException(status_code=400, detail="Use plain text on one line.") from None
        if title is None and course is None:
            raise HTTPException(status_code=400, detail="Give a title or a course.")
        if title is not None and not title:
            raise HTTPException(status_code=400, detail="The title cannot be empty.")
        conn = connect(db_path)
        try:
            if conn.execute("SELECT 1 FROM item WHERE id = ?", (item_id,)).fetchone() is None:
                raise HTTPException(status_code=404, detail=f"No item #{item_id}.")
            requestlog.log(conn, "dashboard", "", "item_text", now=_now())
            changed = repo.update_item_text(conn, item_id, title=title, course=course, now=_now())
            return {"ok": True, "changed": changed, "message": ("Saved." if changed else "Nothing changed.")}
        finally:
            conn.close()

    # ---------------- Message warnings (docs/TRUST_UPGRADES_SPEC.md U3) ----------------
    @app.get("/api/mail-warnings")
    def api_mail_warnings() -> dict[str, Any]:
        """Messages with an open warning, worst first. Sender, subject and evidence lines are untrusted text:
        the page shows them with textContent only, and no link in them is ever opened."""
        conn = connect(db_path)
        try:
            return {"mails": mail_warn.warned_mails(conn)}
        finally:
            conn.close()

    @app.post("/api/mail-warnings/{raw_item_id}/dismiss", dependencies=[Depends(guard_mutation)])
    def api_mail_warning_dismiss(raw_item_id: int, body: ConfirmPayload) -> dict[str, Any]:
        """'This is fine': owner override for ONE message. Clears its warnings and releases only the items made
        from it; audited with ids and codes. Nothing else is touched."""
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first.")
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "mail_warning_dismiss", now=_now())
            done = mail_warn.dismiss(conn, raw_item_id, now=_now())
            if done is None:
                raise HTTPException(status_code=404, detail="No open warning for that message.")
            return {"ok": True, "message": "Marked as fine. Its items are no longer held back.", **done}
        finally:
            conn.close()

    @app.post("/api/mail-warnings/{raw_item_id}/keep", dependencies=[Depends(guard_mutation)])
    def api_mail_warning_keep(raw_item_id: int, body: ConfirmPayload) -> dict[str, Any]:
        """'Keep it hidden': the owner's no to a held message that asks to send an email. Its items stay held."""
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first.")
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "mail_warning_keep", now=_now())
            if not mail_warn.keep_hidden(conn, raw_item_id, now=_now()):
                raise HTTPException(status_code=404, detail="No open question for that message.")
            return {"ok": True, "message": "It stays hidden."}
        finally:
            conn.close()

    @app.post("/api/scam-check", dependencies=[Depends(guard_mutation)])
    async def api_scam_check(body: ScamCheckPayload) -> dict[str, Any]:
        """Check pasted SMS, WhatsApp, or email text using the local AI. Never stored anywhere."""
        llm = parts.llm
        if llm is not None and callable(getattr(llm, "offline", None)) and llm.offline():
            llm = None
        result = await asyncio.to_thread(scam_check.check_pasted_text, llm, body.text)
        return {"ok": True, **scam_check.format_result(result, lang=body.lang)}

    @app.post("/api/scam-check-image", dependencies=[Depends(guard_mutation)])
    async def api_scam_check_image(body: ScamCheckImagePayload) -> dict[str, Any]:
        """Check an uploaded or pasted screenshot using local OCR + scam check. Never stored anywhere."""
        from secretary.pipeline import scam_image  # noqa: PLC0415

        llm = parts.llm
        if llm is not None and callable(getattr(llm, "offline", None)) and llm.offline():
            llm = None
        try:
            raw = scam_image.decode_base64_image(body.image_b64, body.mime)
            result, extracted = await asyncio.to_thread(
                scam_image.check_screenshot,
                llm,
                raw,
                mime=body.mime,
                ocr_base_url=getattr(settings, "ocr_base_url", "") or "",
            )
        except scam_image.ScreenshotError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        lang = "zh-HK" if any("\u4e00" <= ch <= "\u9fff" for ch in extracted) else body.lang
        return {
            "ok": True,
            "extracted_text": extracted[:600],
            "lang": lang,
            **scam_check.format_result(result, lang=lang),
        }

    @app.get("/api/lessons")
    def api_lessons() -> dict[str, Any]:
        """What the agent learned from your corrections (docs/EXPLAIN_CORRECT_SPEC.md B3), one plain line each.
        The sender and subject came from mail: the page shows them with textContent only."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            return {"lessons": [{"id": r["id"], "kind": r["kind"], "created_at": r["created_at"],
                                 "text": lessons.describe(r)} for r in lessons.list_lessons(conn)]}
        finally:
            conn.close()

    @app.post("/api/lessons/{lesson_id}/remove", dependencies=[Depends(guard_mutation)])
    def api_lesson_remove(lesson_id: int, body: ConfirmPayload) -> dict[str, Any]:
        """Switch one lesson off. Undoable from the timeline; a sender lesson also leaves the keep or skip list."""
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first.")
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "forget_lesson", now=_now())
            if not lessons.remove(conn, lesson_id, now=_now()):
                raise HTTPException(status_code=404, detail="That lesson is not active.")
            from secretary.pipeline.collect import requeue_after_prefs_change

            requeue_after_prefs_change(conn, now=_now(), use_model=settings.llm_triage)
            return {"ok": True, "message": f"Forgot lesson #{lesson_id}."}
        finally:
            conn.close()

    @app.get("/api/timeline")
    def api_timeline(days: int = Query(7, ge=1, le=90)) -> dict[str, Any]:
        """One plain line per thing the agent or you did, newest first, grouped by day (no prompts, no paths)."""
        conn = connect(db_path)
        try:
            return timeline.build_timeline(conn, settings, now=_now(), days=days)
        finally:
            conn.close()


    @app.post("/api/timeline/undo/{undo_id}", dependencies=[Depends(guard_mutation)])
    def api_timeline_undo(undo_id: int, body: ConfirmPayload) -> dict[str, Any]:
        """Put one of your own changes back (docs/PRIVACY_PROOF_SPEC.md B2). Refused if the data changed again
        since, if it was already undone, or after 7 days."""
        _no_my_data_in_sandbox()
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirm first.")
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "undo", now=_now())
            result = undo.undo(conn, undo_id, now=_now())
            return {"ok": result.ok, "message": result.message, "kind": result.kind}
        finally:
            conn.close()

    @app.post("/api/student/items/{item_id}/fix-date", dependencies=[Depends(guard_mutation)])
    def api_item_fix_date(item_id: int, body: FixDatePayload) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "fix_date", now=_now())
            msg = commands.cmd_fix_date(conn, item_id, date_str=body.date_str, time_str=body.time_str,
                                        now=datetime.now(settings.tz), tz=settings.tz)
            return {"ok": msg.startswith("✏️"), "message": msg}
        finally:
            conn.close()
