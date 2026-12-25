"""Owner-approved skills (SKILL.md) API routes for the local dashboard.

All mutations require `guard_mutation` (Origin + X-Secretary-Request: 1 + JSON).
Creating or editing a skill returns a signed T2 `save_skill` proposal — nothing is saved
until the owner approves it through `/api/approvals/confirm`.
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from secretary.dashboard.parts import DashboardParts
from secretary.safety import outbound_preview
from secretary.skills import store as skill_store
from secretary.skills.format import SkillFormatError, parse_skill_md
from secretary.store.db import connect


def register(app: FastAPI, parts: DashboardParts) -> None:
    db_path = parts.db_path
    guard_mutation = parts.guard_mutation
    approval_broker = parts.approval_broker
    settings = parts.settings
    _now = parts._now
    sandbox_public = parts.sandbox_public

    def _no_sandbox() -> None:
        if sandbox_public:
            raise HTTPException(status_code=403, detail="Skills are off in the public sandbox.")

    @app.get("/api/skills")
    def api_skills_list() -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            return {"skills": skill_store.list_skills(conn)}
        finally:
            conn.close()

    @app.get("/api/skills/{skill_id}/download")
    def api_skills_download(skill_id: int) -> PlainTextResponse:
        _no_sandbox()
        conn = connect(db_path)
        try:
            sk = skill_store.get_skill(conn, skill_id)
        finally:
            conn.close()
        if sk is None:
            raise HTTPException(status_code=404, detail="Skill not found.")
        fname = f"{sk['name']}-SKILL.md"
        return PlainTextResponse(
            content=sk["full_text"],
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.post("/api/skills/{skill_id}/toggle", dependencies=[Depends(guard_mutation)])
    async def api_skills_toggle(skill_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail="Send valid JSON.") from None
        enabled = bool(data.get("enabled"))
        conn = connect(db_path)
        try:
            ok = skill_store.set_enabled(conn, skill_id, enabled, now=_now())
        finally:
            conn.close()
        if not ok:
            raise HTTPException(status_code=404, detail="Skill not found.")
        return {"ok": True, "id": skill_id, "enabled": enabled}

    @app.post("/api/skills/{skill_id}/remove", dependencies=[Depends(guard_mutation)])
    async def api_skills_remove(skill_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            ok = skill_store.remove_skill(conn, skill_id, now=_now())
        finally:
            conn.close()
        if not ok:
            raise HTTPException(status_code=404, detail="Skill not found.")
        return {"ok": True, "id": skill_id}

    @app.post("/api/skills/{skill_id}/propose-edit", dependencies=[Depends(guard_mutation)])
    async def api_skills_propose_edit(skill_id: int, request: Request) -> dict[str, Any]:
        """Validate edited SKILL.md and return a signed T2 `save_skill` card proposal."""
        _no_sandbox()
        raw = await request.body()
        if len(raw) > 20_000:
            raise HTTPException(status_code=413, detail="SKILL.md is too large.")
        try:
            data = json.loads(raw.decode("utf-8"))
            skill_text = str(data.get("skill_text") or "")
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail="Send {\"skill_text\": \"...\"}.") from None
        try:
            parsed = parse_skill_md(skill_text)
        except SkillFormatError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn = connect(db_path)
        try:
            existing = skill_store.get_skill(conn, skill_id) if skill_id > 0 else None
        finally:
            conn.close()
        if skill_id > 0 and existing is None:
            raise HTTPException(status_code=404, detail="Skill not found.")
        args = {"name": parsed.name, "skill_text": parsed.full_text, "sha256": parsed.sha256}
        diff = f"{parsed.description} (Stays on this PC. A skill is advice only.)"
        proposal = approval_broker.propose(
            action_type="save_skill",
            target=str(skill_id),
            arguments=args,
            diff_summary=diff,
        )
        pv = outbound_preview.preview("save_skill", args, settings)
        return {
            "tier": "T2",
            "preview": pv,
            "token_id": proposal.token_id,
            "signature": proposal.signature,
            "action_type": proposal.action_type,
            "target": proposal.target,
            "arguments": proposal.arguments,
            "diff_summary": proposal.diff_summary,
            "expires_at": proposal.expires_at,
            "require_diff_ack": proposal.require_diff_ack,
            "title": f"Save skill '{parsed.name}'?",
            "approve_label": "Save skill",
            "cancel_label": "Cancel",
        }
