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
                "sharing_note": frules.get_sharing_note(conn, friend_id),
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

    @app.post("/api/friends/{friend_id}/sharing-note", dependencies=[Depends(guard_mutation)])
    async def api_friend_sharing_note(friend_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail="Send valid JSON.") from None
        conn = connect(db_path)
        try:
            if fstore.get_friend(conn, friend_id) is None:
                raise HTTPException(status_code=404, detail="Friend not found.")
            ok, msg = frules.set_sharing_note(conn, friend_id, str(data.get("note") or ""), now=_now())
            return {"ok": ok, "message": msg, "sharing_note": frules.get_sharing_note(conn, friend_id)}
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
        vault = parts.chat_service.open_vault()
        try:
            ok, mid, status = fsend.send_message(
                conn, db_key=str(db_path), friend_id=friend_id, author="human", text=text,
                now=_now(), vault=vault,
            )
            return {"ok": ok, "id": mid, "status": status}
        finally:
            conn.close()
            if vault is not None:
                vault.close()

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

    # ------------------------------------------------------------ Friend Groups

    @app.get("/api/friend-groups")
    async def api_friend_groups_list() -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            groups = fstore.list_groups(conn)
            enriched = []
            for g in groups:
                gid = int(g["id"])
                members = fstore.list_group_members(conn, gid)
                mids = [int(m["id"]) for m in members]
                enriched.append({
                    **g,
                    "members": members,
                    "rules": frules.intersect_group_rules(conn, mids),
                })
            return {"groups": enriched, "enabled": bool(getattr(settings, "friends_enabled", False))}
        finally:
            conn.close()

    @app.post("/api/friend-groups", dependencies=[Depends(guard_mutation)])
    async def api_friend_groups_create(request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        name = str(data.get("name") or "").strip()[:120]
        raw_ids = data.get("member_ids") or data.get("member_friend_ids") or []
        if not name:
            raise HTTPException(status_code=400, detail="Group name is required.")
        if not isinstance(raw_ids, list):
            raise HTTPException(status_code=400, detail="member_ids must be a list.")
        member_ids = [int(x) for x in raw_ids if str(x).isdigit()]
        conn = connect(db_path)
        try:
            valid_ids = [fid for fid in member_ids if fstore.get_friend(conn, fid) is not None]
            if not valid_ids:
                raise HTTPException(status_code=400, detail="Select at least one connected friend.")
            grp = fstore.create_group(conn, name=name, member_friend_ids=valid_ids, now=_now())
            gid = int(grp["id"])
            members = fstore.list_group_members(conn, gid)
            rules = frules.intersect_group_rules(conn, [int(m["id"]) for m in members])
            return {"ok": True, "group": grp, "members": members, "rules": rules}
        finally:
            conn.close()

    @app.get("/api/friend-groups/{group_id}")
    async def api_friend_group_detail(group_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            grp = fstore.get_group(conn, group_id)
            if grp is None:
                raise HTTPException(status_code=404, detail="Group not found.")
            members = fstore.list_group_members(conn, group_id)
            mids = [int(m["id"]) for m in members]
            return {
                "group": grp,
                "members": members,
                "rules": frules.intersect_group_rules(conn, mids),
                "messages": fstore.list_group_messages(conn, group_id),
                "held": fstore.group_held_drafts(conn, group_id),
                "plans": fstore.list_group_plans(conn, group_id),
            }
        finally:
            conn.close()

    @app.post("/api/friend-groups/{group_id}/members", dependencies=[Depends(guard_mutation)])
    async def api_friend_group_add_member(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        fid = int(data.get("friend_id") or 0)
        conn = connect(db_path)
        try:
            ok = fstore.add_group_member(conn, group_id, fid, now=_now())
            if not ok:
                raise HTTPException(status_code=404, detail="Group or friend not found.")
            members = fstore.list_group_members(conn, group_id)
            return {
                "ok": True,
                "members": members,
                "rules": frules.intersect_group_rules(conn, [int(m["id"]) for m in members]),
            }
        finally:
            conn.close()

    @app.post("/api/friend-groups/{group_id}/members/{friend_id}/remove", dependencies=[Depends(guard_mutation)])
    async def api_friend_group_remove_member(group_id: int, friend_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            ok = fstore.remove_group_member(conn, group_id, friend_id, now=_now())
            members = fstore.list_group_members(conn, group_id)
            return {
                "ok": ok,
                "members": members,
                "rules": frules.intersect_group_rules(conn, [int(m["id"]) for m in members]),
            }
        finally:
            conn.close()

    @app.post("/api/friend-groups/{group_id}/pause", dependencies=[Depends(guard_mutation)])
    async def api_friend_group_pause(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            data = {}
        pause = bool(data.get("paused", True))
        conn = connect(db_path)
        try:
            if fstore.get_group(conn, group_id) is None:
                raise HTTPException(status_code=404, detail="Group not found.")
            fstore.update_group_status(
                conn, group_id, status="paused" if pause else "active",
                paused_reason="Paused by owner." if pause else None, now=_now(),
            )
            return {"ok": True, "status": "paused" if pause else "active"}
        finally:
            conn.close()

    @app.post("/api/friend-groups/{group_id}/send", dependencies=[Depends(guard_mutation)])
    async def api_friend_group_send(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        text = str(data.get("text") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="Message text is required.")
        conn = connect(db_path)
        vault = parts.chat_service.open_vault()
        try:
            ok, mid, st = fsend.send_group_message(
                conn, db_key=str(db_path), group_id=group_id, author="human", text=text,
                now=_now(), vault=vault,
            )
            return {"ok": ok, "message_id": mid, "status": st}
        finally:
            conn.close()
            if vault is not None:
                vault.close()

    @app.post("/api/friend-groups/{group_id}/propose-meeting", dependencies=[Depends(guard_mutation)])
    async def api_friend_group_propose_meeting(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            data = {}
        from secretary.friends import service as fservice

        conn = connect(db_path)
        vault = parts.chat_service.open_vault()
        try:
            ok, mid, st = fservice.propose_group_meeting(
                conn,
                db_key=str(db_path),
                group_id=group_id,
                start_date=data.get("start_date"),
                end_date=data.get("end_date"),
                question=str(data.get("question") or "When can everyone meet next week?"),
                now=_now(),
                tz=settings.tz,
                vault=vault,
            )
            return {"ok": ok, "message_id": mid, "status": st}
        finally:
            conn.close()
            if vault is not None:
                vault.close()

    @app.post("/api/friend-groups/{group_id}/held/{held_id}/propose", dependencies=[Depends(guard_mutation)])
    async def api_friend_group_held_propose(group_id: int, held_id: str, request: Request) -> dict[str, Any]:
        _no_sandbox()
        if approval_broker is None:
            raise HTTPException(status_code=503, detail="Approval broker unavailable.")
        try:
            data = await request.json()
        except ValueError:
            data = {}
        conn = connect(db_path)
        try:
            grp = fstore.get_group(conn, group_id)
            row = conn.execute(
                "SELECT * FROM friend_group_message WHERE id = ? AND group_id = ? "
                "AND direction = 'held' AND status = 'held'",
                (held_id, int(group_id)),
            ).fetchone()
            if grp is None or row is None:
                raise HTTPException(status_code=404, detail="Held group draft not found.")
            members = [str(m["name"]) for m in fstore.list_group_members(conn, group_id) if m["status"] == "active"]
            text = str(data.get("text") if data.get("text") is not None else row["text"]).strip()
            proposal = approval_broker.propose(
                action_type="friend_group_send_draft",
                target=f"{group_id}:{held_id}",
                arguments={
                    "group_id": int(group_id),
                    "group_name": str(grp["name"]),
                    "members": members,
                    "reply_to": str(row["reply_to"] or ""),
                    "text": text,
                },
                diff_summary=f"Send reply to group {grp['name']}: {text[:120]}",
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

    @app.post("/api/friend-groups/{group_id}/held/{held_id}/drop", dependencies=[Depends(guard_mutation)])
    async def api_friend_group_held_drop(group_id: int, held_id: str) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            fstore.update_group_message_status(conn, held_id, status="dropped")
            return {"ok": True}
        finally:
            conn.close()

    @app.post("/api/friend-groups/{group_id}/plans/{plan_id}/confirm", dependencies=[Depends(guard_mutation)])
    async def api_friend_group_plan_confirm(group_id: int, plan_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            row = fstore.confirm_group_plan(conn, plan_id, side="local", now=_now())
            if row is None or int(row["group_id"]) != int(group_id):
                raise HTTPException(status_code=404, detail="Group plan not found.")
            return {"ok": True, "plan": row}
        finally:
            conn.close()
