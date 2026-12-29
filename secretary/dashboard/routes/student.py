"""Home, items, study plan, timetable and form fill."""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request

from secretary import explain, requestlog, undo
from secretary.bot import commands
from secretary.bot.messages import reason_text
from secretary.compliance import build_compliance_report
from secretary.dashboard.parts import DashboardParts
from secretary.dashboard import source_link
from secretary.dashboard.payloads import (
    ConfirmPayload, EffortPayload, ResolveConflictPayload, SnoozePayload, StudyPrefsPayload,
)
from secretary.dashboard.setup_status import setup_status
from secretary.pipeline import deadlines, form_fill, model_input, open_opportunities, study_flow, uncertainty
from secretary.prefs import describe_study_prefs, update_study_prefs
from secretary.store import repo
from secretary.store.db import connect


def register(app: FastAPI, parts: DashboardParts) -> None:
    _no_my_data_in_sandbox = parts._no_my_data_in_sandbox
    _now = parts._now
    approval_broker = parts.approval_broker
    chat_service = parts.chat_service
    db_path = parts.db_path
    guard_action = parts.guard_action
    guard_file = parts.guard_file
    guard_mutation = parts.guard_mutation
    sandbox_public = parts.sandbox_public
    settings = parts.settings

    @app.get("/api/setup-status")
    def api_setup_status() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            return setup_status(settings, conn, sandbox_public=sandbox_public)
        finally:
            conn.close()

    @app.get("/api/skipped")
    def api_skipped() -> dict[str, Any]:
        """Skipped mail for the 'why was this skipped?' review (short previews, local only)."""
        conn = connect(db_path)
        try:
            items = repo.skipped_for_review(conn, limit=50)
            for it in items:
                it["reason_text"] = reason_text(it["filtered_reason"])
            return {"items": items, "counts": repo.triage_label_counts(conn)}
        finally:
            conn.close()

    @app.post("/api/skipped/{raw_item_id}/{verdict}", dependencies=[Depends(guard_action)])
    def api_skipped_label(raw_item_id: int, verdict: str) -> dict[str, Any]:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Labels are off in the public sandbox.")
        if verdict not in ("correct", "wrong"):
            raise HTTPException(status_code=400, detail="verdict must be correct or wrong")
        conn = connect(db_path)
        try:
            try:
                repo.label_skip(conn, raw_item_id, f"{verdict}_skip", now=_now())
            except ValueError as exc:
                missing = conn.execute("SELECT 1 FROM raw_item WHERE id = ?", (raw_item_id,)).fetchone() is None
                raise HTTPException(status_code=404 if missing else 409, detail=str(exc)) from exc
            return {"ok": True, "counts": repo.triage_label_counts(conn),
                    "message": ("Marked as a good skip." if verdict == "correct"
                                else "Marked as wrongly skipped; it will be read on the next collect.")}
        finally:
            conn.close()

    @app.get("/api/opportunities")
    def api_opportunities() -> dict[str, Any]:
        """Open opportunity cards, read-only (same fields as the chat's opportunities card)."""
        conn = connect(db_path)
        try:
            shown = open_opportunities.open_list(conn, now=_now().astimezone(settings.tz))[:30]
            links = {s.opp.id: source_link.opportunity_url(conn, s.opp) for s in shown}
            return {"opportunities": [
                {"id": o.id, "item_id": o.item_id, "time_known": o.deadline_time_known,
                 "link_host": links[o.id][1] if links[o.id] else None, "name": o.name, "organiser": o.organiser,
                 "deadline": o.deadline.isoformat() if o.deadline else None,
                 "fit_score": o.fit_score, "status": o.status, "official_url": o.official_url,
                 "is_new": s.is_new, "also_in": s.also_in}
                for s in shown for o in [s.opp]
            ]}
        finally:
            conn.close()

    @app.post("/api/opportunities/{opp_id}/skip", dependencies=[Depends(guard_mutation)])
    def api_skip_opportunity(opp_id: int, body: ConfirmPayload) -> dict[str, Any]:
        """Not for me: it and its copies leave every list, with undo."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "item_skip", now=_now())
            undo_id = open_opportunities.skip(conn, opp_id, now=_now(), tz=settings.tz)
        finally:
            conn.close()
        if undo_id is None:
            raise HTTPException(status_code=404, detail="That is not on your list any more.")
        return {"ok": True, "undo_id": undo_id, "message": "Hidden. If the same one comes again, it stays hidden."}

    @app.post("/api/opportunities/{opp_id}/open", dependencies=[Depends(guard_mutation)])
    def api_open_opportunity(opp_id: int) -> dict[str, Any]:
        """Open the opportunity's website in the owner's own browser. The page sends only the number, never an address."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            opp = repo.get_opportunity(conn, opp_id)
            link = source_link.opportunity_url(conn, opp) if opp else None
        finally:
            conn.close()
        if link is None:
            raise HTTPException(status_code=404, detail="There is no website to open for this one.")
        ok = source_link.open_in_browser(link[0])
        return {"ok": ok, "message": "Opened in your browser." if ok else "Your browser did not open."}

    @app.get("/api/prepare")
    def api_prepare(item_id: int | None = None, opp_id: int | None = None) -> dict[str, Any]:
        """'Prepare this': every next step for one deadline or opportunity, ready to approve
        (docs/LOYAL_UPGRADES_SPEC.md B3). Read-only: each step's approval goes through its own card."""
        from secretary.pipeline import prepare

        if (item_id is None) == (opp_id is None):
            raise HTTPException(status_code=400, detail="Give item_id or opp_id.")
        conn = connect(db_path)
        try:
            bundle = prepare.prepare(conn, settings, now=_now(), item_id=item_id, opp_id=opp_id)
        finally:
            conn.close()
        if bundle is None:
            raise HTTPException(status_code=404, detail="Not found.")
        return bundle

    # ---------------- student workspace & compliance ----------------
    @app.get("/api/compliance")
    def api_compliance() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            return build_compliance_report(conn, settings)
        finally:
            conn.close()

    @app.post("/api/student/items/{item_id}/done", dependencies=[Depends(guard_action)])
    def api_item_done(item_id: int) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "done", now=_now())
            msg = commands.cmd_done(conn, item_id, now=datetime.now(settings.tz))
            return {"ok": msg.startswith("Marked"), "message": msg}
        finally:
            conn.close()

    @app.get("/api/items/{item_id}/provenance")
    def api_item_provenance(item_id: int) -> dict[str, Any]:
        """Where this item's date came from, and any other source that disagrees (SQLite only, no model).
        Quotes, subjects and sender names are untrusted: the page shows them with textContent."""
        conn = connect(db_path)
        try:
            prov = repo.item_provenance(conn, item_id)
            if prov is None:
                raise HTTPException(status_code=404, detail=f"No item #{item_id}.")
            conflicts = [c.as_dict() for c in deadlines.find_conflicts(conn, item_id, tz=settings.tz)]
            return {"provenance": prov, "conflicts": conflicts,
                    "uncertainty": uncertainty.assess(conn, item_id, tz=settings.tz).as_dict()}
        finally:
            conn.close()

    @app.get("/api/items/{item_id}/source")
    def api_item_source(item_id: int) -> dict[str, Any]:
        """The message or page an item came from, as stored on this PC. All of it is untrusted: the page shows it
        with textContent. `open_label` is set when there is a page or mailbox to open."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            prov, stored = repo.item_provenance(conn, item_id), repo.item_source_text(conn, item_id)
            if prov is None or stored is None:
                raise HTTPException(status_code=404, detail=f"No item #{item_id}.")
            target = source_link.target(conn, settings, prov, stored["external_id"])
            return {"title": prov["title"], "subject": prov["subject"], "source_label": prov["source_label"],
                    "received_at": prov["received_at"], "suspicious": prov["suspicious"],
                    "evidence_quote": prov["evidence_quote"], "text": stored["text"][:source_link.MAX_TEXT],
                    "conflict_count": len(deadlines.find_conflicts(conn, item_id, tz=settings.tz)),
                    "open_label": target.label if target else None}
        finally:
            conn.close()

    @app.post("/api/items/{item_id}/open-source", dependencies=[Depends(guard_mutation)])
    def api_item_open_source(item_id: int) -> dict[str, Any]:
        """Open that page or mailbox in the owner's own browser. The address is worked out here, never sent by the page."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            prov, stored = repo.item_provenance(conn, item_id), repo.item_source_text(conn, item_id)
            target = source_link.target(conn, settings, prov, stored["external_id"]) if prov and stored else None
        finally:
            conn.close()
        if target is None:
            raise HTTPException(status_code=404, detail="There is no page to open for this one.")
        ok = source_link.open_in_browser(target.url)
        return {"ok": ok, "message": "Opened in your browser." if ok else "Your browser did not open."}

    @app.get("/api/explain")
    def api_explain(item_id: int | None = Query(None, ge=1), raw_item_id: int | None = Query(None, ge=1),
                    aspect: str | None = Query(None, max_length=20),
                    lang: str = Query("en", pattern="^(en|zh-HK)$")) -> dict[str, Any]:
        """Why the agent decided what it did about one item or one skipped mail: fixed sentences from stored facts
        (no model, nothing written). Read-only, so no guard_mutation. Titles and quotes in the answer are
        untrusted: the page shows them with textContent."""
        if (item_id is None) == (raw_item_id is None):
            raise HTTPException(status_code=400, detail="Give item_id or raw_item_id.")
        if aspect is not None and aspect not in explain.ASPECTS:
            raise HTTPException(status_code=400, detail="Unknown aspect.")
        conn = connect(db_path)
        try:
            if raw_item_id is not None:
                e = explain.explain_skipped(conn, raw_item_id)
            else:
                e = explain.explain_item(conn, int(item_id or 0), now=_now(), tz=settings.tz, aspect=aspect)
            if e.target_kind == "not_found":
                raise HTTPException(status_code=404, detail=explain.not_found_text(lang))
            return e.as_dict(lang)
        finally:
            conn.close()

    @app.get("/api/items/{item_id}/model-input")
    def api_item_model_input(item_id: int) -> dict[str, Any]:
        """What the local model was sent for this item's message, rebuilt with the agent's own prompt code
        (docs/PRIVACY_PROOF_SPEC.md B4). The text is the owner's own mail: the page shows it with textContent."""
        _no_my_data_in_sandbox()
        conn = connect(db_path)
        try:
            try:
                return model_input.build(conn, settings, item_id, now=_now())
            except model_input.NotAvailable:
                raise HTTPException(status_code=404, detail=f"No item #{item_id}.") from None
        finally:
            conn.close()

    @app.post("/api/student/items/{item_id}/resolve-conflict", dependencies=[Depends(guard_mutation)])
    def api_item_resolve_conflict(item_id: int, body: ResolveConflictPayload) -> dict[str, Any]:
        """Owner picks one of the disagreeing dates (T1). The other item becomes done, never deleted."""
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "resolve_conflict", now=_now())
            msg = commands.cmd_resolve_conflict(conn, item_id, body.keep_item_id,
                                                now=datetime.now(settings.tz), tz=settings.tz)
            return {"ok": msg.startswith("Kept"), "message": msg}
        finally:
            conn.close()

    @app.post("/api/student/items/{item_id}/snooze", dependencies=[Depends(guard_mutation)])
    def api_item_snooze(item_id: int, body: SnoozePayload) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "snooze", now=_now())
            msg = commands.cmd_snooze(conn, item_id, now=datetime.now(settings.tz), tz=settings.tz, hours=body.hours)
            return {"ok": not msg.startswith("No "), "message": msg}
        finally:
            conn.close()

    # ---------------- study plan (docs/STUDY_PLAN_SPEC.md) ----------------
    @app.get("/api/study-plan")
    def api_study_plan() -> dict[str, Any]:
        conn = connect(db_path)
        try:
            return study_flow.dashboard_state(conn, settings, now=_now())
        finally:
            conn.close()

    @app.get("/api/study-plan/{plan_id}")
    def api_study_plan_view(plan_id: int) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            return study_flow.plan_view(conn, settings, plan_id)
        except study_flow.StudyPlanError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/study-plan/blocks/{block_id}/{status}", dependencies=[Depends(guard_action)])
    def api_study_block(block_id: int, status: str) -> dict[str, Any]:
        if status not in ("done", "skipped"):
            raise HTTPException(status_code=400, detail="status must be done or skipped")
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "study_block", now=_now())
            tr = undo.begin(conn, "study_block_status", {"block_id": block_id})
            ok = repo.set_study_block_status(conn, block_id, status, now=_now())
            if ok:
                undo.finish(tr, conn, now=_now())
            return {"ok": ok, "message": (f"Block #{block_id} {status}." if ok
                                          else f"Block #{block_id} is not open.")}
        finally:
            conn.close()

    @app.post("/api/student/items/{item_id}/effort", dependencies=[Depends(guard_mutation)])
    def api_item_effort(item_id: int, body: EffortPayload) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "effort", now=_now())
            tr = undo.begin(conn, "effort", {"item_id": item_id})
            ok = repo.set_item_effort(conn, item_id, body.hours)
            if ok:
                repo.audit(conn, "owner", "effort", {"item_id": item_id}, now=_now())
                undo.finish(tr, conn, now=_now())
                repo.mark_study_plan_stale(conn, now=_now(), item_id=item_id)
            return {"ok": ok, "message": "Saved." if ok else f"No active item #{item_id}."}
        finally:
            conn.close()

    @app.post("/api/study-prefs", dependencies=[Depends(guard_mutation)])
    def api_study_prefs(body: StudyPrefsPayload) -> dict[str, Any]:
        conn = connect(db_path)
        try:
            try:
                prefs = update_study_prefs(conn, **body.model_dump())
            except ValueError as exc:
                return {"ok": False, "message": f"Not changed: {exc}."}
            repo.mark_study_plan_stale(conn, now=_now())
            return {"ok": True, "message": describe_study_prefs(prefs)}
        finally:
            conn.close()

    @app.post("/api/timetable", dependencies=[Depends(guard_file)])
    async def api_timetable(request: Request) -> dict[str, Any]:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Uploads are off in the public sandbox.")
        data = await request.body()
        if len(data) > repo.TIMETABLE_MAX_BYTES:
            raise HTTPException(status_code=413, detail="The file is larger than 512 KB.")
        conn = connect(db_path)
        try:
            try:
                msg = study_flow.save_timetable_upload(conn, settings, data, now=_now())
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Not saved: {exc}.") from exc
            return {"ok": True, "message": msg}
        finally:
            conn.close()

    # ---------------- fill a PDF form (docs/FORM_FILL_SPEC.md) ----------------
    @app.post("/api/forms", dependencies=[Depends(guard_file)])
    async def api_forms(request: Request) -> dict[str, Any]:
        """A blank PDF form (raw application/pdf body, name in X-Filename). Returns a T2 approval card
        in the same shape as the chat's cards, or an explanation when nothing can be filled.
        The card holds labels and masked values only."""
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Forms are off in the public sandbox.")
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > form_fill.MAX_PDF_BYTES:
            raise HTTPException(status_code=413, detail="That PDF is larger than 10 MB.")
        data = await request.body()
        if len(data) > form_fill.MAX_PDF_BYTES:
            raise HTTPException(status_code=413, detail="That PDF is larger than 10 MB.")
        filename = form_fill.decode_header_name(request.headers.get("x-filename", ""))
        try:
            return await asyncio.to_thread(chat_service.stage_form_upload, data, filename, approval_broker)
        except ValueError as exc:  # a fixed, owner-facing reason
            raise HTTPException(status_code=400, detail=str(exc)) from exc
