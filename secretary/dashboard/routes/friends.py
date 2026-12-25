"""Dashboard API routes for Friends (friend-to-friend AI chat).

Off in the public sandbox. Every mutation uses `guard_mutation`.
Held drafts are signed T2 cards via `ApprovalBroker`.
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request

from secretary.dashboard.parts import DashboardParts
from secretary.friends import invite as finvite
from secretary.friends import rules as frules
from secretary.friends import send as fsend
from secretary.friends import store as fstore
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
            raise HTTPException(status_code=403, detail="Friends is off in the public sandbox.")

    @app.get("/api/friends")
    def api_friends_list() -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            friends = fstore.list_friends(conn)
            for f in friends:
                f["rules"] = frules.get_rules(conn, int(f["id"]))
                f["held_count"] = len(fstore.held_drafts(conn, int(f["id"])))
            return {"enabled": bool(settings.friends_enabled), "friends": friends}
        finally:
            conn.close()

    @app.get("/api/friends/{friend_id}")
    def api_friend_detail(friend_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            f = fstore.get_friend(conn, friend_id)
            if f is None:
                raise HTTPException(status_code=404, detail="Friend not found.")
            return {
                "friend": f,
                "rules": frules.get_rules(conn, friend_id),
                "messages": fstore.list_messages(conn, friend_id),
                "held": fstore.held_drafts(conn, friend_id),
                "plans": fstore.list_plans(conn, friend_id),
            }
        finally:
            conn.close()

    @app.post("/api/friends/invite", dependencies=[Depends(guard_mutation)])
    async def api_friend_invite(request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail="Send valid JSON.") from None
        addr = (settings.friends_address or f"http://127.0.0.1:{settings.friends_port}").strip()
        peer_name = str(data.get("name") or "Friend").strip()[:80]
        conn = connect(db_path)
        try:
            fid, line = finvite.make_invite(conn, address=addr, peer_name=peer_name, now=_now())
            return {"ok": True, "friend_id": fid, "invite": line}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/friends/{friend_id}/confirm", dependencies=[Depends(guard_mutation)])
    async def api_friend_confirm(friend_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            row = fstore.confirm_friend(conn, friend_id, side="local", now=_now())
            if row is None:
                raise HTTPException(status_code=404, detail="Friend not found.")
            return {"ok": True, "friend": row}
        finally:
            conn.close()

    @app.post("/api/friends/{friend_id}/pause", dependencies=[Depends(guard_mutation)])
    async def api_friend_pause(friend_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, AttributeError):
            data = {}
        paused = bool(data.get("paused", True))
        conn = connect(db_path)
        try:
            f = fstore.get_friend(conn, friend_id)
            if f is None:
                raise HTTPException(status_code=404, detail="Friend not found.")
            fstore.update_friend_status(
                conn, friend_id, status="paused" if paused else "active",
                paused_reason="Paused by owner." if paused else None, now=_now(),
            )
            return {"ok": True, "status": "paused" if paused else "active"}
        finally:
            conn.close()

    @app.post("/api/friends/{friend_id}/disconnect", dependencies=[Depends(guard_mutation)])
    async def api_friend_disconnect(friend_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            f = fstore.get_friend(conn, friend_id)
            if f is None:
                raise HTTPException(status_code=404, detail="Friend not found.")
            finvite.delete_keys(str(db_path), friend_id)
            fstore.update_friend_status(conn, friend_id, status="disconnected", paused_reason="Disconnected by owner.", now=_now())
            return {"ok": True, "status": "disconnected"}
        finally:
            conn.close()

    @app.post("/api/friends/{friend_id}/rule", dependencies=[Depends(guard_mutation)])
    async def api_friend_rule(friend_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail="Send valid JSON.") from None
        conn = connect(db_path)
        try:
            ok, msg = frules.set_rule(
                conn, friend_id, str(data.get("topic") or ""), str(data.get("decision") or ""), now=_now()
            )
            if not ok:
                raise HTTPException(status_code=400, detail=msg)
            return {"ok": True, "message": msg}
        finally:
            conn.close()

    @app.post("/api/friends/{friend_id}/send", dependencies=[Depends(guard_mutation)])
    async def api_friend_send(friend_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail="Send valid JSON.") from None
        text = str(data.get("text") or "").strip()
        conn = connect(db_path)
        try:
            ok, mid, status = fsend.send_message(
                conn, db_key=str(db_path), friend_id=friend_id, author="human", text=text, now=_now()
            )
            return {"ok": ok, "id": mid, "status": status}
        finally:
            conn.close()

    @app.post("/api/friends/{friend_id}/held/{held_id}/propose", dependencies=[Depends(guard_mutation)])
    async def api_friend_held_propose(friend_id: int, held_id: str, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, AttributeError):
            data = {}
        conn = connect(db_path)
        try:
            row = conn.execute(
                "SELECT * FROM friend_message WHERE id = ? AND friend_id = ? AND direction = 'held' AND status = 'held'",
                (held_id, int(friend_id)),
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Held draft not found.")
            text = str(data.get("text") if data.get("text") is not None else row["text"]).strip()
            proposal = approval_broker.propose(
                action_type="friend_send_draft",
                target=f"{friend_id}:{held_id}",
                arguments={"friend_id": int(friend_id), "reply_to": str(row["reply_to"] or ""), "text": text},
                diff_summary=f"Send reply to friend #{friend_id}: {text[:120]}",
            )
            return {
                "token_id": proposal.token_id,
                "signature": proposal.signature,
                "action_type": proposal.action_type,
                "target": proposal.target,
                "arguments": proposal.arguments,
                "expires_at": proposal.expires_at,
            }
        finally:
            conn.close()

    @app.post("/api/friends/{friend_id}/held/{held_id}/drop", dependencies=[Depends(guard_mutation)])
    async def api_friend_held_drop(friend_id: int, held_id: str) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            fstore.update_message_status(conn, held_id, status="dropped")
            return {"ok": True}
        finally:
            conn.close()

    @app.post("/api/friends/{friend_id}/plans/{plan_id}/confirm", dependencies=[Depends(guard_mutation)])
    async def api_friend_plan_confirm(friend_id: int, plan_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            row = fstore.confirm_plan(conn, plan_id, side="local", now=_now())
            if row is None or int(row["friend_id"]) != int(friend_id):
                raise HTTPException(status_code=404, detail="Plan not found.")
            return {"ok": True, "plan": row}
        finally:
            conn.close()
