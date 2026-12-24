"""Export preview, pairing, school sites, taught recipes and grades."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException

from secretary import recipe_admin, requestlog, site_admin, undo
from secretary.collectors import sites as site_profiles
from secretary.collectors.portal import teach as recipe_teach
from secretary.collectors.portal.links import danger_words_from
from secretary.dashboard.parts import DashboardParts
from secretary.dashboard.payloads import (
    PairingApprovePayload, PairingRevokePayload, RepairPayload, SiteAddPayload, SiteEditPayload,
    SiteEnabledPayload, TeachPayload,
)
from secretary.store import repo
from secretary.store.db import connect


def register(app: FastAPI, parts: DashboardParts) -> None:
    _now = parts._now
    approval_broker = parts.approval_broker
    chat_service = parts.chat_service
    db_path = parts.db_path
    guard_mutation = parts.guard_mutation
    sandbox_public = parts.sandbox_public
    settings = parts.settings

    # ---------------- Discord pairing (secretary/bot/pairing.py) ----------------
    def _pairing_store():
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Pairing is off in the public sandbox.")
        from secretary.bot.pairing import PairingStore
        return PairingStore(Path(db_path).parent)

    @app.get("/api/pairing")
    def api_pairing() -> dict[str, Any]:
        """Who can talk to the bot: the .env owner, approved accounts and codes waiting (never the codes)."""
        store = _pairing_store()
        locked = store.locked_until()
        return {"env_owner": bool(settings.discord_owner_id),
                "approved": [{"user_id": str(a.user_id), "name": a.name, "approved_at": a.approved_at,
                              "last_seen": a.last_seen} for a in store.list_approved()],
                "pending": [{"user_id": str(x.user_id), "name": x.name, "created_at": x.created_at,
                             "expires_at": x.expires_at} for x in store.list_pending()],
                "locked_until": locked.isoformat(timespec="minutes") if locked else None}

    @app.post("/api/pairing/approve", dependencies=[Depends(guard_mutation)])
    def api_pairing_approve(body: PairingApprovePayload) -> dict[str, Any]:
        """Approve a Discord account by the code the bot sent it. Only this PC can approve."""
        store = _pairing_store()
        got = store.approve(body.code)
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "pairing_approve", now=_now())
            repo.audit(conn, "owner", "pairing_approve" if got else "pairing_approve_failed",
                       {"user_id": str(got.user_id)} if got else {}, now=_now())
        finally:
            conn.close()
        if got is None:
            return {"ok": False, "message": "That code is wrong, expired, or approval is locked for a while after "
                                            "too many wrong codes. Nothing changed."}
        return {"ok": True, "message": f"Approved {got.name or 'that account'}. It can now use the bot."}

    @app.post("/api/pairing/revoke", dependencies=[Depends(guard_mutation)])
    def api_pairing_revoke(body: PairingRevokePayload) -> dict[str, Any]:
        store = _pairing_store()
        removed = store.revoke(body.user_id)
        conn = connect(db_path)
        try:
            requestlog.log(conn, "dashboard", "", "pairing_revoke", now=_now())
            repo.audit(conn, "owner", "pairing_revoke", {"user_id": str(body.user_id)}, now=_now())
        finally:
            conn.close()
        return {"ok": True, "removed": removed,
                "message": "Removed. That account can no longer use the bot." if removed else "That account was not approved."}

    # ---------------- Sites (docs/PORTAL_READER_SPEC.md section 3) ----------------
    def _no_sites_in_sandbox() -> None:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Sites are off in the public sandbox.")

    @app.get("/api/sites")
    def api_sites() -> dict[str, Any]:
        """The sites the reader opens, with last run and status, plus presets (suggestions only)."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            repo.ensure_default_sites(conn, now=_now())
            return {"sites": [s.as_dict() for s in repo.list_sites(conn)], "presets": site_profiles.presets(),
                    "kinds": list(site_profiles.KINDS)}
        finally:
            conn.close()

    @app.post("/api/sites", dependencies=[Depends(guard_mutation)])
    def api_site_add(body: SiteAddPayload) -> dict[str, Any]:
        """Add a site. Local config (T1): no approval card. Nothing is opened until the next collect, and
        the reader only ever reads (no sign-in, no typing, no submitting)."""
        _no_sites_in_sandbox()
        name, url, kind = body.name, body.start_url, body.kind or None
        hosts, signin = list(body.allowed_hosts or []), []
        if body.preset:
            p = site_profiles.preset(body.preset)
            if p is None:
                raise HTTPException(status_code=400, detail="Unknown preset.")
            url, kind, name = url or p["start_url"], kind or p["kind"], name or p["label"]
            hosts += list(p.get("allowed_hosts") or ())
            signin = list(p.get("signin_hosts") or ())
        conn = connect(db_path)
        try:
            repo.ensure_default_sites(conn, now=_now())
            try:
                site = site_profiles.new_site(name=name, start_url=url, kind=kind, allowed_hosts=hosts,
                                              signin_hosts=signin)
                site_id = repo.add_site(conn, site, now=_now())
            except site_profiles.SiteError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            requestlog.log(conn, "dashboard", "", "site_add", now=_now())
            repo.audit(conn, "owner", "site_add", {"site_id": site_id, "kind": site.kind, "host": site.host}, now=_now())
            undo_id = undo.record_site_add(conn, site_id, now=_now())
            return {"ok": True, "site": repo.get_site(conn, site_id).as_dict(), "undo_id": undo_id,
                    "message": f"Added. {site.name} is read on the next collect. You can undo this in What I did."}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}/enabled", dependencies=[Depends(guard_mutation)])
    def api_site_enabled(site_id: int, body: SiteEnabledPayload) -> dict[str, Any]:
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            site = repo.get_site(conn, site_id)
            if site is None:
                raise HTTPException(status_code=404, detail=f"No site #{site_id}.")
            changed = repo.set_site_enabled(conn, site_id, body.enabled)
            if changed:
                requestlog.log(conn, "dashboard", "", "site_enabled", now=_now())
                repo.audit(conn, "owner", "site_enabled", {"site_id": site_id, "enabled": body.enabled}, now=_now())
            word = "on" if body.enabled else "off"
            return {"ok": True, "changed": changed, "site": repo.get_site(conn, site_id).as_dict(),
                    "message": f"{site.name} is {word}." if changed else f"{site.name} was already {word}."}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}", dependencies=[Depends(guard_mutation)])
    async def api_site_edit(site_id: int, body: SiteEditPayload) -> dict[str, Any]:
        """Edit form for one site. No new host: applied now (undoable). A new host (allowed or sign-in): the
        same signed T2 card as chat, confirmed through /api/approvals/confirm; nothing changes before that."""
        _no_sites_in_sandbox()
        changes = body.model_dump(exclude_none=True)
        conn = connect(db_path)
        try:
            site = repo.get_site(conn, site_id)
            if site is None:
                raise HTTPException(status_code=404, detail=f"No site #{site_id}.")
            try:
                plan = site_admin.plan_edit(conn, site, changes)
            except site_profiles.SiteError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if not plan.changed:
                return {"ok": True, "changed": False, "site": site.as_dict(), "message": "Nothing to change."}
            if not plan.new_hosts:
                requestlog.log(conn, "dashboard", "", "site_edit", now=_now())
                out = site_admin.apply_edit(conn, plan.arguments(), now=_now(), via="dashboard")
                return {**out, "changed": out.get("ok", False), "site": repo.get_site(conn, site_id).as_dict()}
            diff = site_admin.describe_edit(plan)
        finally:
            conn.close()
        proposal = approval_broker.propose(action_type="edit_site", target=f"site:{site_id}",
                                           arguments=plan.arguments(), diff_summary=diff)
        preview = await chat_service.preview_t2(proposal.action_type, proposal.target, proposal.arguments)
        return {"ok": True, "changed": False, "message": "New hosts need your approval.",
                "approval": {"tier": "T2", "preview": preview, "token_id": proposal.token_id,
                             "signature": proposal.signature, "action_type": proposal.action_type,
                             "target": proposal.target, "arguments": proposal.arguments,
                             "diff_summary": proposal.diff_summary, "expires_at": proposal.expires_at,
                             "require_diff_ack": proposal.require_diff_ack}}

    # ---------------- Teach mode: recipes (docs/PORTAL_READER_SPEC.md section 6) ----------------
    def _site_or_404(conn: Any, site_id: int) -> Any:
        site = repo.get_site(conn, site_id)
        if site is None:
            raise HTTPException(status_code=404, detail=f"No site #{site_id}.")
        return site

    def _teach_key() -> str:
        return str(chat_service.db_path)  # the same key chat uses, so either can finish a recording

    @app.get("/api/sites/{site_id}/recipe")
    def api_site_recipe(site_id: int) -> dict[str, Any]:
        """The taught steps, as stored and checked (read only). Never anything typed: recipes hold none."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            site = _site_or_404(conn, site_id)
            steps: list[dict[str, Any]] = []
            valid = True
            if site.recipe:
                try:
                    parsed = recipe_teach.parse_recipe(site.recipe, allowed_hosts=site.allowed_hosts)
                    steps = list(parsed["steps"]) if parsed else []
                except recipe_teach.RecipeError:
                    valid = False
            staged = recipe_admin.pending_repair(conn, site)
            repair = None
            if staged is not None:
                repair = {"lines": recipe_admin.describe_repair(site, staged), "created_at": staged.get("created_at"),
                          "steps": recipe_admin.step_lines(staged["recipe"].get("steps") or [])}
            versions = [{"saved_at": h.get("saved_at"), "reason": h.get("reason"),
                         "steps": len((h.get("recipe") or {}).get("steps") or [])}
                        for h in recipe_admin.history(conn, site_id)]
            return {"site_id": site_id, "has_recipe": bool(site.recipe), "valid": valid, "steps": steps,
                    "lines": recipe_admin.step_lines(steps), "message": recipe_admin.describe_recipe(site),
                    "teaching": recipe_teach.teaching(_teach_key(), site_id) is not None,
                    "repair": repair, "history": versions}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}/teach", dependencies=[Depends(guard_mutation)])
    async def api_site_teach(site_id: int, body: TeachPayload) -> dict[str, Any]:
        """Start or cancel recording the owner's own clicks, or finish and save them. Saving with no new host is
        applied now (T1, local config); a step that adds a host gets the same signed T2 card as adding hosts to
        a site, and nothing is stored before it is confirmed."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            site = _site_or_404(conn, site_id)
            if body.action == "start":
                try:
                    text = recipe_admin.teach_start(conn, site, db_key=_teach_key(), cdp_url=settings.chrome_cdp_url,
                                                    now=_now())
                except site_profiles.SiteError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                requestlog.log(conn, "dashboard", "", "teach_start", now=_now())
                started = recipe_teach.teaching(_teach_key(), site_id) is not None
                return {"ok": started, "teaching": started, "message": text}
            if body.action == "cancel":
                text = recipe_admin.teach_cancel(conn, site, db_key=_teach_key(), now=_now())
                return {"ok": True, "teaching": False, "message": text}
            try:
                plan = recipe_admin.plan_save(conn, site, db_key=_teach_key(), keep=body.keep, now=_now(),
                                              extra_danger=danger_words_from(settings.portal_danger_words))
            except site_profiles.SiteError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            diff = recipe_admin.describe_save(site, plan)
            if not plan.new_hosts:
                requestlog.log(conn, "dashboard", "", "recipe_save", now=_now())
                out = recipe_admin.apply_save(conn, plan.arguments(), now=_now(), via="dashboard")
                if out.get("ok"):
                    recipe_teach.drop_finished(_teach_key(), site_id)
                return {**out, "saved": out.get("ok", False), "summary": diff, "refused": plan.refused,
                        "site": repo.get_site(conn, site_id).as_dict()}
        finally:
            conn.close()
        proposal = approval_broker.propose(action_type="save_recipe", target=plan.target,
                                           arguments=plan.arguments(), diff_summary=diff)
        preview = await chat_service.preview_t2(proposal.action_type, proposal.target, proposal.arguments)
        return {"ok": True, "saved": False, "summary": diff, "refused": plan.refused,
                "message": "These steps open new hosts: they need your approval.",
                "approval": {"tier": "T2", "preview": preview, "token_id": proposal.token_id,
                             "signature": proposal.signature, "action_type": proposal.action_type,
                             "target": proposal.target, "arguments": proposal.arguments,
                             "diff_summary": proposal.diff_summary, "expires_at": proposal.expires_at,
                             "require_diff_ack": proposal.require_diff_ack}}

    @app.post("/api/sites/{site_id}/recipe/repair", dependencies=[Depends(guard_mutation)])
    def api_site_recipe_repair(site_id: int, body: RepairPayload) -> dict[str, Any]:
        """Approve or reject a staged repair of the taught steps (found by code after the site moved a link).
        It never adds a host; until the owner approves, the old steps stay stored."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            _site_or_404(conn, site_id)
            requestlog.log(conn, "dashboard", "", f"recipe_repair_{body.action}", now=_now())
            fn = recipe_admin.apply_repair if body.action == "approve" else recipe_admin.reject_repair
            out = fn(conn, site_id, now=_now(), via="dashboard")
            return {**out, "site": repo.get_site(conn, site_id).as_dict()}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}/recipe/rollback", dependencies=[Depends(guard_mutation)])
    def api_site_recipe_rollback(site_id: int) -> dict[str, Any]:
        """Put back the version of the taught steps saved before the last change."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            _site_or_404(conn, site_id)
            requestlog.log(conn, "dashboard", "", "recipe_rollback", now=_now())
            out = recipe_admin.rollback(conn, site_id, now=_now(), via="dashboard")
            return {**out, "site": repo.get_site(conn, site_id).as_dict()}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}/recipe/delete", dependencies=[Depends(guard_mutation)])
    def api_site_recipe_delete(site_id: int) -> dict[str, Any]:
        """Delete the taught steps (the dashboard asks the owner to confirm first). The site and its hosts stay."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            site = _site_or_404(conn, site_id)
            requestlog.log(conn, "dashboard", "", "recipe_delete", now=_now())
            out = recipe_admin.apply_delete(conn, recipe_admin.delete_arguments(site), now=_now(), via="dashboard")
            return {**out, "site": repo.get_site(conn, site_id).as_dict()}
        finally:
            conn.close()

    @app.post("/api/sites/{site_id}/recipe/replay", dependencies=[Depends(guard_mutation)])
    def api_site_recipe_replay(site_id: int) -> dict[str, Any]:
        """Replay the taught steps now in the agent Chrome, read only, within the site's budget. Stores nothing."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            site = _site_or_404(conn, site_id)
            requestlog.log(conn, "dashboard", "", "recipe_replay", now=_now())
            return recipe_admin.replay(conn, site, cdp_url=settings.chrome_cdp_url, now=_now(),
                                       extra_danger=danger_words_from(settings.portal_danger_words))
        finally:
            conn.close()

    @app.get("/api/grades")
    def api_grades() -> dict[str, Any]:
        """Grades the Canvas reader stored (read-only). Text from the site: the UI shows it as text only."""
        _no_sites_in_sandbox()
        conn = connect(db_path)
        try:
            names = {s.id: s.name for s in repo.list_sites(conn)}
            rows = [{"site": names.get(r["site_id"], f"site #{r['site_id']}"), "course": r["course_name"],
                     "title": r["title"], "score": r["score"], "points_possible": r["points_possible"],
                     "grade": r["grade"], "graded_at": r["graded_at"], "is_total": not r["assignment_id"],
                     "fetched_at": r["fetched_at"]} for r in repo.list_grades(conn)]
            return {"grades": rows}
        finally:
            conn.close()
