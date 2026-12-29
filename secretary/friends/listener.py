"""A2A listener serving ONLY friend A2A routes on 127.0.0.1.

Dashboard routes (`/`, `/api/home`, `/api/ag-ui`) are absent here (404).
Every request needs a valid per-friend bearer key (`hmac.compare_digest`); otherwise 401 with no detail.
Enforces 32 KB max request size, 4,000 char max message, and 30 req/min per friend.
Never calls the model inside the request handler.
"""
from __future__ import annotations

import hmac
import json
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from typing import Any

from a2a.helpers.proto_helpers import get_data_parts, get_text_parts, new_data_message
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes.agent_card_routes import create_agent_card_routes
from a2a.server.routes.jsonrpc_routes import create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from secretary.friends import invite as finvite
from secretary.friends import store as fstore
from secretary.friends.models import CONFIRMED_TASK, MAX_MESSAGE_CHARS, MAX_REQ_PER_MIN, MAX_REQUEST_BYTES, WireDataPart
from secretary.safety.untrusted import detect_injection
from secretary.store.db import connect


class _RateTracker:
    def __init__(self, limit: int = MAX_REQ_PER_MIN, window_s: float = 60.0) -> None:
        self.limit = limit
        self.window_s = window_s
        self._hits: dict[int, deque[float]] = {}

    def allow(self, friend_id: int) -> bool:
        now = time.monotonic()
        dq = self._hits.setdefault(int(friend_id), deque())
        while dq and now - dq[0] > self.window_s:
            dq.popleft()
        if len(dq) >= self.limit:
            return False
        dq.append(now)
        return True


class FriendExecutor(AgentExecutor):
    def __init__(
        self,
        *,
        db_path: str,
        now_fn: Callable[[], datetime],
        on_message: Callable[[int, str], None] | None = None,
        on_group_message: Callable[[int, str], None] | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self.now_fn = now_fn
        self.on_message = on_message
        self.on_group_message = on_group_message
        self.current_friend_id: int | None = None

    async def execute(self, ctx: Any, queue: Any) -> None:
        fid = self.current_friend_id
        data_parts = get_data_parts(ctx.message.parts)
        text_parts = get_text_parts(ctx.message.parts)
        if not data_parts or not text_parts or fid is None:
            await queue.enqueue_event(new_data_message({"error": "invalid"}, context_id=ctx.context_id))
            return
        meta = WireDataPart.model_validate(data_parts[0])
        text = str(text_parts[0])
        if len(text) > MAX_MESSAGE_CHARS:
            await queue.enqueue_event(new_data_message({"error": "too_long"}, context_id=ctx.context_id))
            return

        now = self.now_fn()
        conn = connect(self.db_path)
        group_db_id: int | None = None
        try:
            # Only a friend who has confirmed sends anything with this key, so it is also their yes.
            fstore.confirm_friend(conn, fid, side="peer", now=now)
            if meta.kind == "status" and meta.task == CONFIRMED_TASK:
                await queue.enqueue_event(new_data_message({"received": meta.id}, context_id=ctx.context_id))
                return
            if meta.group_id:
                if fstore.group_message_exists(conn, meta.id):
                    await queue.enqueue_event(
                        new_data_message({"received": meta.id, "duplicate": True}, context_id=ctx.context_id)
                    )
                    return
                grp = fstore.get_group_by_key(conn, meta.group_id)
                if grp is None:
                    grp = fstore.create_group(
                        conn,
                        name=(meta.group_name or "Group").strip()[:120] or "Group",
                        member_friend_ids=[fid],
                        now=now,
                        group_key=meta.group_id,
                    )
                elif str(grp.get("kind") or "friends") != "friends":
                    await queue.enqueue_event(
                        new_data_message({"error": "not_a_friend_group"}, context_id=ctx.context_id)
                    )
                    return
                else:
                    fstore.add_group_member(conn, int(grp["id"]), fid, now=now)
                group_db_id = int(grp["id"])
                inj = detect_injection(text)
                fstore.insert_group_message(
                    conn,
                    msg_id=meta.id,
                    group_id=group_db_id,
                    sender_friend_id=fid,
                    direction="in",
                    author=meta.author,
                    text=text,
                    kind=meta.kind,
                    task=meta.task,
                    facts=meta.facts,
                    flagged=inj,
                    flag_reason="prompt_injection" if inj else None,
                    status="received",
                    now=now,
                )
                if inj:
                    fstore.update_group_status(
                        conn, group_db_id, status="paused", paused_reason="Possible prompt injection detected.", now=now
                    )
                    fstore.update_friend_status(
                        conn, fid, status="paused", paused_reason="Possible prompt injection detected.", now=now
                    )
            else:
                if fstore.message_exists(conn, meta.id):
                    await queue.enqueue_event(
                        new_data_message({"received": meta.id, "duplicate": True}, context_id=ctx.context_id)
                    )
                    return
                inj = detect_injection(text)
                fstore.insert_message(
                    conn,
                    msg_id=meta.id,
                    friend_id=fid,
                    direction="in",
                    author=meta.author,
                    text=text,
                    kind=meta.kind,
                    task=meta.task,
                    facts=meta.facts,
                    flagged=inj,
                    flag_reason="prompt_injection" if inj else None,
                    status="received",
                    now=now,
                )
                if inj:
                    fstore.update_friend_status(
                        conn, fid, status="paused", paused_reason="Possible prompt injection detected.", now=now
                    )
        finally:
            conn.close()

        if not inj:
            if group_db_id is not None and self.on_group_message is not None:
                self.on_group_message(group_db_id, meta.id)
            elif group_db_id is None and self.on_message is not None:
                self.on_message(fid, meta.id)
        await queue.enqueue_event(new_data_message({"received": meta.id}, context_id=ctx.context_id))

    async def cancel(self, ctx: Any, queue: Any) -> None:
        pass


def build_listener_app(
    *,
    name: str,
    port: int,
    db_path: str,
    now_fn: Callable[[], datetime],
    on_message: Callable[[int, str], None] | None = None,
    on_group_message: Callable[[int, str], None] | None = None,
) -> Any:
    """Create the Starlette ASGI app exposing only A2A routes with strict auth & size guards."""
    executor = FriendExecutor(
        db_path=db_path, now_fn=now_fn, on_message=on_message, on_group_message=on_group_message
    )
    card = AgentCard(
        name=f"{name}'s AI",
        description="Campus Secretary",
        version="1",
        supported_interfaces=[
            AgentInterface(url=f"http://127.0.0.1:{port}/a2a", protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        capabilities=AgentCapabilities(streaming=False),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[AgentSkill(id="coordinate", name="Coordinate", description="Find a time, pass on a message", tags=["plans"])],
    )
    handler = DefaultRequestHandler(agent_executor=executor, task_store=InMemoryTaskStore(), agent_card=card)
    db_key = str(db_path)

    async def invite_accept(request: Request) -> JSONResponse:
        raw = await request.body()
        if len(raw) > MAX_REQUEST_BYTES:
            return JSONResponse({"error": "too large"}, 413)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return JSONResponse({}, 401)
        secret = str(data.get("secret") or "").strip()
        peer_addr = str(data.get("address") or "").strip().rstrip("/")
        peer_name = " ".join(str(data.get("name") or "").split())[:80]
        if not secret or not finvite.is_valid_friend_address(peer_addr):
            return JSONResponse({}, 401)
        now = now_fn()
        conn = connect(db_path)
        try:
            row = finvite.verify_and_use_invite(conn, secret=secret, now=now)
            if row is None:
                return JSONResponse({}, 401)
            fid = int(row["id"])
            # pasting the invite was the friend's own yes; the owner still confirms on this side
            fstore.confirm_friend(conn, fid, side="peer", now=now)
            own_name = str(row["name"])  # the name the owner typed stays; the friend's app only fills an empty one
            accepts_key = finvite.generate_key()
            sends_key = finvite.generate_key()
            conn.execute(
                "UPDATE friend SET address = ?, name = ?, updated_at = ? WHERE id = ?",
                (peer_addr, own_name if own_name not in ("", "Friend") else peer_name or "Friend", now.isoformat(), fid),
            )
            conn.commit()
            finvite.store_keys(db_key, fid, accepts_key=accepts_key, sends_key=sends_key, now=now)
        finally:
            conn.close()
        return JSONResponse(
            {
                "friend_id": fid,
                "accepts_key": sends_key,
                "sends_key": accepts_key,
                "status": "waiting",
                "name": "" if name == "Me" else name,
            },
            200,
        )

    inner = Starlette(
        routes=create_agent_card_routes(card)
        + create_jsonrpc_routes(handler, rpc_url="/a2a")
        + [Route("/invite/accept", invite_accept, methods=["POST"])]
    )
    rates = _RateTracker()

    async def gate(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = {k.lower(): v for k, v in scope.get("headers", [])}
            cl = headers.get(b"content-length")
            if cl and cl.isdigit() and int(cl) > MAX_REQUEST_BYTES:
                return await JSONResponse({"error": "too large"}, 413)(scope, receive, send)
            path = str(scope.get("path") or "")
            if path == "/invite/accept" and scope.get("method") == "POST":
                return await inner(scope, receive, send)
            auth = headers.get(b"authorization", b"").decode("utf-8", errors="ignore")
            if not auth.startswith("Bearer "):
                return await JSONResponse({}, 401)(scope, receive, send)
            token = auth[7:].strip()
            fid = finvite.find_friend_by_accepts_key(db_key, token)
            if fid is None:
                return await JSONResponse({}, 401)(scope, receive, send)
            if not rates.allow(fid):
                return await JSONResponse({"error": "rate limit"}, 429)(scope, receive, send)
            executor.current_friend_id = fid
        await inner(scope, receive, send)

    return gate


def start_listener_thread(
    *,
    name: str,
    port: int,
    db_path: str,
    now_fn: Callable[[], datetime],
    on_message: Callable[[int, str], None] | None = None,
    on_group_message: Callable[[int, str], None] | None = None,
) -> tuple[Any, threading.Thread]:
    """Start the friend A2A listener bound strictly to 127.0.0.1 in a daemon thread."""
    import uvicorn

    app = build_listener_app(
        name=name, port=port, db_path=db_path, now_fn=now_fn,
        on_message=on_message, on_group_message=on_group_message,
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=int(port), log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True, name="friends-a2a-listener")
    thread.start()
    return server, thread
