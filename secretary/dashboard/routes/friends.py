"""Dashboard API routes for Friends (friend-to-friend AI chat).

Off in the public sandbox. Every mutation uses `guard_mutation`.
Held drafts are signed T2 cards via `ApprovalBroker`.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from fastapi import Body, Depends, FastAPI, HTTPException, Request

from secretary.dashboard.parts import DashboardParts
from secretary.friends import invite as finvite
from secretary.friends import rules as frules
from secretary.friends import send as fsend
from secretary.friends import store as fstore
from secretary.friends.models import CONFIRMED_TASK
from secretary.store import repo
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
            # an invite that was removed before anybody connected leaves nothing to show
            friends = [f for f in fstore.list_friends(conn)
                       if f["status"] != "disconnected" or fstore.resumed_status(f) == "active"]
            for f in friends:
                f["rules"] = frules.shown(conn, frules.get_rules(conn, int(f["id"])))
                f["held_count"] = len(fstore.held_drafts(conn, int(f["id"])))
            return {"enabled": bool(settings.friends_enabled), "friends": friends}
        finally:
            conn.close()

    @app.post("/api/friends/toggle", dependencies=[Depends(guard_mutation)])
    async def api_friends_toggle(request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        enabled = bool(data.get("enabled", False))
        conn = connect(db_path)
        try:
            conn.execute(
                "INSERT INTO setting(key, value) VALUES ('override.friends_enabled', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                ("true" if enabled else "false",),
            )
            conn.commit()
            repo.audit(
                conn,
                "owner",
                "friends_toggled",
                {"enabled": enabled},
                now=_now(),
            )
        finally:
            conn.close()
        object.__setattr__(settings, "friends_enabled", enabled)
        if enabled:
            starter = getattr(app.state, "start_friends_listener", None)
            if callable(starter):
                starter()
        else:
            stopper = getattr(app.state, "stop_friends_listener", None)
            if callable(stopper):
                stopper()
        return {"ok": True, "enabled": enabled}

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
                "rules": frules.shown(conn, frules.get_rules(conn, friend_id)),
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
            return {"ok": True, "friend_id": fid, "invite": line, "only_this_pc": finvite.works_only_here(addr)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/friends/accept", dependencies=[Depends(guard_mutation)])
    def api_friend_accept(data: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """The other half of an invite: paste the friend's line here."""
        _no_sandbox()
        if not settings.friends_enabled:
            raise HTTPException(status_code=400, detail="Turn Friends on first.")
        addr = (settings.friends_address or f"http://127.0.0.1:{settings.friends_port}").strip()
        conn = connect(db_path)
        try:
            fid = finvite.accept_invite(conn, db_key=str(db_path), line=str(data.get("invite") or ""), my_address=addr,
                                        my_name=str(repo.get_profile(conn).get("name") or ""),
                                        name=str(data.get("name") or ""), now=_now())
            return {"ok": True, "friend_id": fid}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/friends/{friend_id}/confirm", dependencies=[Depends(guard_mutation)])
    async def api_friend_confirm(friend_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            row = fstore.get_friend(conn, friend_id)
            if row is None:
                raise HTTPException(status_code=404, detail="Friend not found.")
            if row["invite_hash"] and not row["invite_used_at"]:
                raise HTTPException(status_code=400, detail="Your friend has not added the invite yet.")
            was = row["status"]
            row = fstore.confirm_friend(conn, friend_id, side="local", now=_now())
            if row and was == "waiting" and row["status"] == "active":
                # tells the friend's app; the outbox tries again while that app is closed
                fstore.insert_message(conn, msg_id=str(uuid.uuid4()), friend_id=friend_id, direction="out", author="human",
                                      text="Connected.", kind="status", task=CONFIRMED_TASK, status="queued", now=_now())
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
            if f["status"] == "disconnected":
                raise HTTPException(status_code=400, detail="This friend is disconnected. Send a new invite to connect again.")
            # resuming never skips the two confirmations
            status = "paused" if paused else fstore.resumed_status(f)
            fstore.update_friend_status(
                conn, friend_id, status=status,
                paused_reason="Paused by owner." if paused else None, now=_now(),
            )
            return {"ok": True, "status": status}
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

    def _must_be_connected(friend: dict[str, Any]) -> None:
        if friend["status"] == "disconnected" or (
                friend["status"] != "active" and fstore.resumed_status(friend) == "waiting"):
            raise HTTPException(status_code=400, detail=f"{friend['name']} is not connected yet. "
                                "Both of you need to confirm the connection before a group.")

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
                    "held_count": len(fstore.group_held_drafts(conn, gid)),
                    "rules": frules.shown(conn, frules.intersect_group_rules(conn, mids)),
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
            chosen = [f for f in (fstore.get_friend(conn, fid) for fid in member_ids) if f is not None]
            for f in chosen:
                _must_be_connected(f)
            valid_ids = [int(f["id"]) for f in chosen]
            if not valid_ids:
                raise HTTPException(status_code=400, detail="Select at least one connected friend.")
            grp = fstore.create_group(conn, name=name, member_friend_ids=valid_ids, now=_now())
            gid = int(grp["id"])
            members = fstore.list_group_members(conn, gid)
            rules = frules.shown(conn, frules.intersect_group_rules(conn, [int(m["id"]) for m in members]))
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
                "rules": frules.shown(conn, frules.intersect_group_rules(conn, mids)),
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
            friend = fstore.get_friend(conn, fid)
            if friend is not None:
                _must_be_connected(friend)
            ok = fstore.add_group_member(conn, group_id, fid, now=_now())
            if not ok:
                raise HTTPException(status_code=404, detail="Group or friend not found.")
            members = fstore.list_group_members(conn, group_id)
            return {
                "ok": True,
                "members": members,
                "rules": frules.shown(conn, frules.intersect_group_rules(conn, [int(m["id"]) for m in members])),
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
                "rules": frules.shown(conn, frules.intersect_group_rules(conn, [int(m["id"]) for m in members])),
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

    # ------------------------------------------------------------ AI Groups (kind='ai')

    def _ai_room_host(conn: Any) -> str:
        r = conn.execute("SELECT value FROM setting WHERE key = 'ai_room_host'").fetchone()
        if r and str(r["value"] or "").strip():
            return str(r["value"]).strip()
        return str(getattr(settings, "ai_room_host", "") or "").strip()

    def _ai_readers_label(ais: list[dict[str, Any]]) -> str:
        parts_list: list[str] = []
        for a in ais:
            name = str(a.get("name") or "AI")
            prov = str(a.get("provider") or "").strip()
            parts_list.append(f"{name}, by {prov}." if prov else f"{name}.")
        return " ".join(parts_list) if parts_list else "Outside AIs in this group."

    def _get_ai_group_or_404(conn: Any, group_id: int) -> dict[str, Any]:
        grp = fstore.get_group(conn, group_id)
        if grp is None or str(grp.get("kind") or "friends") != "ai":
            raise HTTPException(status_code=404, detail="AI group not found.")
        return grp

    @app.get("/api/ai-groups")
    async def api_ai_groups_list() -> dict[str, Any]:
        _no_sandbox()
        from secretary.friends.ai_room import START_PROMPT_TEXT

        mgr = parts.ai_room_manager
        port = int(getattr(settings, "ai_room_port", 8771))
        conn = connect(db_path)
        try:
            host = _ai_room_host(conn)
            groups = fstore.list_groups(conn, kind="ai")
            enriched = []
            for g in groups:
                gid = int(g["id"])
                ais = fstore.list_group_ais(conn, gid, include_removed=False)
                enriched.append({
                    **g,
                    "ais": ais,
                    "has_simulated": any(int(a.get("is_simulated") or 0) for a in ais),
                    "held_count": len(fstore.group_held_drafts(conn, gid)),
                })
            return {
                "enabled": bool(getattr(settings, "ai_room_enabled", False)),
                "offline_mode": bool(getattr(settings, "offline_mode", False)),
                "port_open": bool(mgr is not None and mgr.is_running),
                "port": port,
                "host": host,
                "mcp_url": f"https://{host}/mcp" if host else f"https://<pc>.<tailnet>.ts.net/mcp",
                "funnel_open_cmd": f"tailscale funnel --bg {port}",
                "funnel_close_cmd": "tailscale funnel --https=443 off",
                "friend_serve_note": "Tailscale cannot use port 443 for both Funnel and Serve, so friend chat over tailscale serve must use --https=8443.",
                "exposure_note": "While Funnel is open, anyone on the internet can reach this one port and gets 401 without a key. It works only while this PC, the app, and Funnel are on.",
                "start_prompt": START_PROMPT_TEXT,
                "groups": enriched,
            }
        finally:
            conn.close()

    @app.post("/api/ai-groups/toggle", dependencies=[Depends(guard_mutation)])
    async def api_ai_groups_toggle(request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        enabled = bool(data.get("enabled", False))
        conn = connect(db_path)
        try:
            conn.execute(
                "INSERT INTO setting(key, value) VALUES ('override.ai_room_enabled', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                ("true" if enabled else "false",),
            )
            conn.commit()
            repo.audit(
                conn,
                "owner",
                "ai_room_toggled",
                {"enabled": enabled},
                now=_now(),
            )
        finally:
            conn.close()
        object.__setattr__(settings, "ai_room_enabled", enabled)
        if enabled:
            starter = getattr(app.state, "start_ai_room", None)
            if callable(starter):
                starter()
        else:
            stopper = getattr(app.state, "stop_ai_room", None)
            if callable(stopper):
                stopper()
        mgr = parts.ai_room_manager
        return {
            "ok": True,
            "enabled": enabled,
            "port_open": bool(mgr is not None and mgr.is_running),
        }

    @app.get("/api/ai-groups/tailscale-status")
    async def api_ai_groups_tailscale_status() -> dict[str, Any]:
        _no_sandbox()
        from secretary.friends.tailscale_check import check_tailscale

        port = int(getattr(settings, "ai_room_port", 8771))
        return check_tailscale(port=port)

    @app.post("/api/ai-groups/host", dependencies=[Depends(guard_mutation)])
    async def api_ai_groups_set_host(request: Request) -> dict[str, Any]:
        _no_sandbox()
        from secretary.friends.ai_room import is_valid_ts_host

        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        host = str(data.get("host") or "").strip().lower()
        if host and not is_valid_ts_host(host):
            raise HTTPException(status_code=400, detail="That address does not look right. It should end in .ts.net.")
        conn = connect(db_path)
        try:
            conn.execute(
                "INSERT INTO setting(key, value) VALUES ('ai_room_host', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (host,),
            )
            conn.commit()
            return {"ok": True, "host": host, "mcp_url": f"https://{host}/mcp" if host else ""}
        finally:
            conn.close()

    @app.post("/api/ai-groups", dependencies=[Depends(guard_mutation)])
    async def api_ai_groups_create(request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        name = str(data.get("name") or "").strip()[:120]
        if not name:
            raise HTTPException(status_code=400, detail="Group name is required.")
        conn = connect(db_path)
        try:
            grp = fstore.create_ai_group(conn, name=name, now=_now())
            return {"ok": True, "group": grp, "ais": []}
        finally:
            conn.close()

    @app.get("/api/ai-groups/{group_id}")
    async def api_ai_group_detail(group_id: int) -> dict[str, Any]:
        _no_sandbox()
        from secretary.friends import ai_room_converse as air_converse
        from secretary.friends import ai_room_muse_wake as muse_wake

        mgr = parts.ai_room_manager
        port = int(getattr(settings, "ai_room_port", 8771))
        conn = connect(db_path)
        try:
            grp = _get_ai_group_or_404(conn, group_id)
            ais = fstore.list_group_ais(conn, group_id, include_removed=False)
            for a in ais:
                a["listening"] = bool(mgr is not None and mgr.is_ai_listening(group_id, int(a["id"])))
            host = _ai_room_host(conn)
            readers_label = _ai_readers_label(ais)
            held_rows = fstore.group_held_drafts(conn, group_id)
            for h in held_rows:
                h["readers"] = readers_label
                h["what_stays"] = air_converse.WHAT_STAYS_TEXT
            from secretary.friends.ai_room import START_PROMPT_TEXT, build_left_pc_panel

            left_pc = build_left_pc_panel(
                conn,
                group_id,
                port_open=bool(mgr is not None and mgr.is_running),
                port=port,
            )
            return {
                "group": grp,
                "ais": ais,
                "has_simulated": any(int(a.get("is_simulated") or 0) for a in ais),
                "messages": fstore.list_group_messages(conn, group_id),
                "rules": frules.shown(conn, fstore.get_ai_group_rules(conn, group_id)),
                "held": held_rows,
                "left_pc": left_pc,
                "shareable_items": air_converse.list_shareable_items(conn),
                "claude_usage": mgr.claude_usage_info(conn, group_id) if mgr is not None else {"used": 0, "limit": int(getattr(settings, "claude_calls_per_day", 10)), "pending_override": False, "busy": False, "queued": 0},
                "summary": fstore.get_group_summary(conn, group_id),
                "debate": mgr.debate_info(group_id) if mgr is not None else {"active": False, "round": 0, "question": "", "show_judge_button": False},
                "muse_wake": {**muse_wake.saved(conn), "gmail_ready": bool(settings.gmail_configured)},
                "start_prompt": START_PROMPT_TEXT,
                "banner": "Every AI in this group sends what it reads to the company that runs it.",
                "setup": {
                    "host": host,
                    "mcp_url": f"https://{host}/mcp" if host else "https://<pc>.<tailnet>.ts.net/mcp",
                    "port": port,
                    "port_open": bool(mgr is not None and mgr.is_running),
                    "funnel_open_cmd": f"tailscale funnel --bg {port}",
                    "funnel_close_cmd": "tailscale funnel --https=443 off",
                    "claude": "Settings -> Connectors -> add a custom connector with the address above -> choose API key, sent as Authorization: Bearer.",
                    "muse": "Ask Meta Muse in chat to build a custom connector to the address above, and give the key only in its secure credentials prompt.",
                    "friend_serve_note": "Tailscale cannot use port 443 for both Funnel and Serve, so friend chat over tailscale serve must move to --https=8443.",
                    "exposure_note": "Anyone on the internet can reach this one port and gets 401 without a key. It works only while this PC, the app, and Funnel are on.",
                },
            }
        finally:
            conn.close()

    @app.post("/api/ai-groups/{group_id}/ais", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_add_ai(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        name = str(data.get("name") or "").strip()[:80]
        provider = str(data.get("provider") or "").strip()[:60]
        if not name:
            raise HTTPException(status_code=400, detail="AI name is required.")
        conn = connect(db_path)
        try:
            _get_ai_group_or_404(conn, group_id)
            row, raw_key = fstore.add_group_ai(
                conn, group_id, name=name, provider=provider, is_simulated=False, now=_now()
            )
            return {"ok": True, "ai": row, "key": raw_key}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/ai-groups/{group_id}/ais/{ai_id}/rotate-key", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_rotate_key(group_id: int, ai_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            _get_ai_group_or_404(conn, group_id)
            row, raw_key = fstore.rotate_group_ai_key(conn, group_id, ai_id, now=_now())
            if row is None:
                raise HTTPException(status_code=404, detail="AI member not found.")
        finally:
            conn.close()
        if parts.ai_room_manager is not None:
            parts.ai_room_manager.notify_key_change(group_id, ai_id, removed=False)
        return {"ok": True, "ai": row, "key": raw_key}

    @app.post("/api/ai-groups/{group_id}/ais/{ai_id}/remove", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_remove_ai(group_id: int, ai_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            _get_ai_group_or_404(conn, group_id)
            ok = fstore.remove_group_ai(conn, group_id, ai_id, now=_now())
            if not ok:
                raise HTTPException(status_code=404, detail="AI member not found.")
        finally:
            conn.close()
        if parts.ai_room_manager is not None:
            parts.ai_room_manager.notify_key_change(group_id, ai_id, removed=True)
        return {"ok": True}

    @app.post("/api/ai-groups/{group_id}/pause", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_pause(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            data = {}
        pause = bool(data.get("paused", True))
        conn = connect(db_path)
        try:
            _get_ai_group_or_404(conn, group_id)
            fstore.update_group_status(
                conn,
                group_id,
                status="paused" if pause else "active",
                paused_reason="Paused by owner." if pause else None,
                now=_now(),
            )
        finally:
            conn.close()
        if parts.ai_room_manager is not None:
            parts.ai_room_manager.notify_group(group_id)
        return {"ok": True, "status": "paused" if pause else "active"}

    @app.post("/api/ai-groups/{group_id}/local-ai", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_local_ai(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        enabled = bool(data.get("enabled", False))
        conn = connect(db_path)
        try:
            _get_ai_group_or_404(conn, group_id)
            grp = fstore.set_group_local_ai_enabled(conn, group_id, enabled, now=_now())
        finally:
            conn.close()
        if parts.ai_room_manager is not None:
            parts.ai_room_manager.notify_local_ai_toggle(group_id, enabled)
        return {"ok": True, "local_ai_enabled": bool(grp and int(grp.get("local_ai_enabled") or 0))}

    @app.post("/api/ai-groups/{group_id}/send", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_send(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        text = str(data.get("text") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="Message text is required.")
        mgr = parts.ai_room_manager
        if mgr is None:
            raise HTTPException(status_code=503, detail="AI room manager unavailable.")

        def _send() -> dict[str, Any]:  # may write a summary or an email first, so never on the page's own thread
            vault = parts.chat_service.open_vault()
            try:
                return mgr.owner_send(group_id, text, vault=vault)
            finally:
                if vault is not None:
                    vault.close()

        res = await asyncio.to_thread(_send)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=str(res.get("error") or "Could not send message."))
        return res

    @app.post("/api/ai-groups/{group_id}/claude/call-anyway", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_claude_call_anyway(group_id: int) -> dict[str, Any]:
        _no_sandbox()
        mgr = parts.ai_room_manager
        if mgr is None:
            raise HTTPException(status_code=503, detail="AI room manager unavailable.")
        conn = connect(db_path)
        try:
            _get_ai_group_or_404(conn, group_id)
        finally:
            conn.close()
        res = mgr.call_claude_anyway(group_id)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=str(res.get("error") or "Could not override Claude limit."))
        return res

    @app.post("/api/ai-groups/{group_id}/summary", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_save_summary(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        text = str(data.get("text") or "").strip()
        mgr = parts.ai_room_manager
        if mgr is None:
            raise HTTPException(status_code=503, detail="AI room manager unavailable.")
        conn = connect(db_path)
        try:
            _get_ai_group_or_404(conn, group_id)
        finally:
            conn.close()
        saved = mgr.save_owner_summary(group_id, text)
        return {"ok": True, "summary": saved}

    @app.post("/api/ai-groups/{group_id}/share-item/propose", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_share_item_propose(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        from secretary.friends import ai_room_converse as air_converse

        if approval_broker is None:
            raise HTTPException(status_code=503, detail="Approval broker unavailable.")
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        item_id = int(data.get("item_id") or 0)
        conn = connect(db_path)
        try:
            grp = _get_ai_group_or_404(conn, group_id)
            item = air_converse.get_shareable_item(conn, item_id)
            if item is None:
                raise HTTPException(status_code=404, detail="Shareable item not found.")
            exact_text = air_converse.format_shared_item(item)
            ais = fstore.list_group_ais(conn, group_id, include_removed=False)
            readers = _ai_readers_label(ais)
            proposal = approval_broker.propose(
                action_type="ai_room_share_item",
                target=f"{group_id}:item:{item_id}",
                arguments={
                    "group_id": int(group_id),
                    "group_name": str(grp["name"]),
                    "readers": readers,
                    "text": exact_text,
                },
                diff_summary=f"Share to AI group {grp['name']}: {exact_text[:120]}",
            )
            return {
                "token_id": proposal.token_id,
                "signature": proposal.signature,
                "action_type": proposal.action_type,
                "target": proposal.target,
                "arguments": proposal.arguments,
                "expires_at": proposal.expires_at,
                "readers": readers,
                "exact_text": exact_text,
            }
        finally:
            conn.close()

    @app.post("/api/ai-groups/{group_id}/held/{held_id}/propose", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_held_propose(group_id: int, held_id: str, request: Request) -> dict[str, Any]:
        _no_sandbox()
        from secretary.friends import ai_room_converse as air_converse
        from secretary.friends.ai_room import _format_blocked_reason
        from secretary.safety import outbound

        if approval_broker is None:
            raise HTTPException(status_code=503, detail="Approval broker unavailable.")
        try:
            data = await request.json()
        except ValueError:
            data = {}
        edited_text = str(data.get("text") or "").strip()
        conn = connect(db_path)
        vault = parts.chat_service.open_vault()
        try:
            grp = _get_ai_group_or_404(conn, group_id)
            held = conn.execute(
                "SELECT id, text, task, reply_to, status FROM friend_group_message "
                "WHERE id = ? AND group_id = ? AND direction = 'held' AND status = 'held'",
                (str(held_id), int(group_id)),
            ).fetchone()
            if held is None:
                raise HTTPException(status_code=404, detail="Held draft not found.")
            exact_text = edited_text or str(held["text"] or "").strip()
            if not exact_text or len(exact_text) > 4000:
                raise HTTPException(status_code=400, detail="Draft text must be 1 to 4000 characters.")
            verdict = outbound.check_outbound(conn, vault, exact_text, channel="ai_room")
            if not verdict.ok or verdict.hits:
                repo.audit(
                    conn,
                    "owner",
                    "ai_room_message_blocked",
                    {"group_id": int(group_id), "author": "ai", "reason": "held_draft_propose_blocked", "kinds": verdict.kinds},
                    now=_now(),
                )
                raise HTTPException(status_code=400, detail=_format_blocked_reason(verdict.kinds))
            ais = fstore.list_group_ais(conn, group_id, include_removed=False)
            readers = _ai_readers_label(ais)
            reply_to = str(held["reply_to"] or "")
            proposal = approval_broker.propose(
                action_type="ai_room_send_draft",
                target=f"{group_id}:{held_id}",
                arguments={
                    "group_id": int(group_id),
                    "group_name": str(grp["name"]),
                    "reply_to": reply_to,
                    "readers": readers,
                    "what_stays": air_converse.WHAT_STAYS_TEXT,
                    "text": exact_text,
                },
                diff_summary=f"Share private fact to AI group {grp['name']}: {exact_text[:120]}",
            )
            return {
                "token_id": proposal.token_id,
                "signature": proposal.signature,
                "action_type": proposal.action_type,
                "target": proposal.target,
                "arguments": proposal.arguments,
                "expires_at": proposal.expires_at,
                "readers": readers,
                "what_stays": air_converse.WHAT_STAYS_TEXT,
                "exact_text": exact_text,
            }
        finally:
            conn.close()
            if vault is not None:
                vault.close()

    @app.post("/api/ai-groups/{group_id}/held/{held_id}/drop", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_held_drop(group_id: int, held_id: str) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            _get_ai_group_or_404(conn, group_id)
            held = conn.execute(
                "SELECT id FROM friend_group_message WHERE id = ? AND group_id = ? AND direction = 'held' AND status = 'held'",
                (str(held_id), int(group_id)),
            ).fetchone()
            if held is None:
                raise HTTPException(status_code=404, detail="Held draft not found.")
            fstore.update_group_message_status(conn, str(held_id), status="dropped")
            repo.audit(
                conn,
                "owner",
                "ai_room_held_draft_dropped",
                {"group_id": int(group_id), "held_id": str(held_id)},
                now=_now(),
            )
            return {"ok": True}
        finally:
            conn.close()

    @app.post("/api/ai-groups/{group_id}/rules", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_set_rule(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        topic = str(data.get("topic") or "").strip()
        mode = str(data.get("mode") or "").strip().lower()
        if mode == "share":
            raise HTTPException(
                status_code=400,
                detail="Enabling Share requires a signed T2 approval card (/rules/propose-share).",
            )
        conn = connect(db_path)
        try:
            _get_ai_group_or_404(conn, group_id)
            rules = fstore.set_ai_group_rule(conn, group_id, topic, mode, now=_now())
            repo.audit(
                conn,
                "owner",
                "ai_room_rule_changed",
                {"group_id": int(group_id), "topic": topic, "mode": mode, "via": "ui_toggle"},
                now=_now(),
            )
            return {"ok": True, "rules": rules}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/ai-groups/muse-wake", dependencies=[Depends(guard_mutation)])
    async def api_muse_wake(request: Request) -> dict[str, Any]:
        """{"email"} gives a signed card with the exact fixed email; {"off": true} switches it off at once."""
        _no_sandbox()
        from secretary.friends import ai_room_muse_wake as muse_wake

        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        if data.get("off"):
            conn = connect(db_path)
            try:
                muse_wake.save(conn, email=muse_wake.saved(conn)["email"], on=False)
            finally:
                conn.close()
            return {"ok": True, "on": False}
        email = str(data.get("email") or "").strip()
        if not muse_wake.valid_address(email):
            raise HTTPException(status_code=400, detail="Please type Muse's full email address.")
        if not settings.gmail_configured:
            raise HTTPException(status_code=409, detail="Connect your Gmail first, in Settings, Mail account.")
        if approval_broker is None:
            raise HTTPException(status_code=503, detail="Approval broker unavailable.")
        proposal = approval_broker.propose(
            action_type="muse_wake_allow",
            target=email,
            arguments={"email": email, "from_address": settings.gmail_address.strip(),
                       "subject": muse_wake.MUSE_WAKE_SUBJECT, "body": muse_wake.MUSE_WAKE_BODY},
            diff_summary="Let the app wake Muse by email",
        )
        return {"token_id": proposal.token_id, "signature": proposal.signature, "action_type": proposal.action_type,
                "target": proposal.target, "arguments": proposal.arguments, "expires_at": proposal.expires_at}

    @app.post("/api/ai-groups/{group_id}/rules/propose-share", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_propose_share_rule(group_id: int, request: Request) -> dict[str, Any]:
        _no_sandbox()
        if approval_broker is None:
            raise HTTPException(status_code=503, detail="Approval broker unavailable.")
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        topic = str(data.get("topic") or "").strip()
        if topic not in fstore.DEFAULT_AI_GROUP_RULES:
            raise HTTPException(status_code=400, detail=f"Unsupported AI group topic: {topic}")
        conn = connect(db_path)
        try:
            grp = _get_ai_group_or_404(conn, group_id)
            ais = fstore.list_group_ais(conn, group_id, include_removed=False)
            readers = _ai_readers_label(ais)
            warning = (
                f"Standing approval: Local AI will automatically share `{topic}` facts in "
                f"{grp['name']} without asking first. Outbound guard, grounding, and What left this PC logging stay on."
            )
            proposal = approval_broker.propose(
                action_type="ai_room_allow_topic_share",
                target=f"{group_id}:{topic}",
                arguments={
                    "group_id": int(group_id),
                    "group_name": str(grp["name"]),
                    "topic": topic,
                    "readers": readers,
                    "warning": warning,
                },
                diff_summary=f"Allow auto-share for '{topic}' in AI group {grp['name']}",
            )
            return {
                "token_id": proposal.token_id,
                "signature": proposal.signature,
                "action_type": proposal.action_type,
                "target": proposal.target,
                "arguments": proposal.arguments,
                "expires_at": proposal.expires_at,
                "readers": readers,
                "warning": warning,
            }
        finally:
            conn.close()

    @app.post("/api/ai-groups/{group_id}/delete", dependencies=[Depends(guard_mutation)])
    async def api_ai_group_delete(group_id: int) -> dict[str, Any]:
        _no_sandbox()
        conn = connect(db_path)
        try:
            _get_ai_group_or_404(conn, group_id)
            fstore.delete_group(conn, group_id)
        finally:
            conn.close()
        if parts.ai_room_manager is not None:
            parts.ai_room_manager.notify_group(group_id)
        return {"ok": True}
