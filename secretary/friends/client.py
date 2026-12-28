"""HTTP client for friends: one A2A message to a connected friend, and the answer to an invite.

Uses the exact a2a-sdk 1.4.1 API. Never follows redirects, calls `egress.expect_host`
for the stored host just before sending, and uses the stored RPC address (never an
address from the fetched agent card).
"""
from __future__ import annotations

from typing import Any

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.helpers.proto_helpers import get_data_parts, new_data_part, new_message, new_text_part
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    Role,
    SendMessageRequest,
)

from secretary.friends.invite import host_of, is_valid_friend_address
from secretary.friends.models import WireDataPart
from secretary.safety import egress


def post_invite_answer(address: str, body: dict[str, str], *, post: Any | None = None) -> httpx.Response | None:
    """Hand the one-time secret of an invite back to the friend's app. None when that app does not answer."""
    if not is_valid_friend_address(address):
        raise ValueError("Invite address is not allowed.")
    egress.expect_host(host_of(address), minutes=2, category=egress.FRIEND)
    try:
        return (post or httpx.post)(f"{address}/invite/accept", json=body, timeout=10.0, follow_redirects=False)
    except httpx.HTTPError:
        return None


async def send_a2a_message(
    *,
    stored_address: str,
    bearer_key: str,
    text: str,
    meta: WireDataPart,
    timeout_s: float = 10.0,
) -> dict:
    addr = (stored_address or "").strip().rstrip("/")
    if not is_valid_friend_address(addr):
        raise ValueError("Refusing to send to an invalid friend address.")
    host = host_of(addr)
    egress.expect_host(host, minutes=2, category=egress.FRIEND)

    # Always use the stored RPC URL, never a fetched agent card URL.
    rpc_url = f"{addr}/a2a"
    card = AgentCard(
        name="Friend",
        description="Campus Secretary Friend",
        version="1",
        supported_interfaces=[
            AgentInterface(url=rpc_url, protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        capabilities=AgentCapabilities(streaming=False),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[AgentSkill(id="coordinate", name="Coordinate", description="Friend chat", tags=["plans"])],
    )
    headers = {"Authorization": f"Bearer {bearer_key}"}
    async with httpx.AsyncClient(headers=headers, follow_redirects=False, timeout=timeout_s) as client:
        c = ClientFactory(ClientConfig(httpx_client=client, streaming=False)).create(card)
        msg = new_message(
            [new_text_part(text), new_data_part(meta.model_dump())],
            role=Role.ROLE_USER,
        )
        async for r in c.send_message(SendMessageRequest(message=msg)):
            parts = get_data_parts(r.message.parts)
            return parts[0] if parts else {"received": meta.id}
    return {"received": meta.id}
