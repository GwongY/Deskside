"""Single outgoing gate for friend-to-friend AI chat.

Every outgoing message goes through `send_message(...)`. Checks in order:
1. Friend is `active` and not paused.
2. For AI text: no date (YYYY-MM-DD), clock time (HH:MM), or course code absent from
   the facts used and the shared chat.
3. `check_outbound(..., channel="friend")` — blocks on ANY hit.
4. Blocked messages are audited without their text.
"""
from __future__ import annotations

import asyncio
import re
import sqlite3
import uuid
from datetime import datetime
from typing import Any, Awaitable, Callable

from secretary.friends import invite as finvite
from secretary.friends import store as fstore
from secretary.friends.client import send_a2a_message
from secretary.friends.models import MAX_MESSAGE_CHARS, WireDataPart
from secretary.safety import outbound
from secretary.store import repo

_DATE_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
_TIME_RE = re.compile(r"\b(?:[01]\d|2[0-3]):[0-5]\d\b")
_COURSE_RE = re.compile(r"\b[A-Z]{2,5}\d{3,4}[A-Z]?\b")

TransportFn = Callable[..., Awaitable[dict]]


def check_ai_grounding(text: str, *, facts: list[str], shared_chat_texts: list[str]) -> list[str]:
    """Return any dates, clock times, or course codes in `text` not present in facts or shared chat."""
    corpus = "\n".join([*facts, *shared_chat_texts])
    missing: list[str] = []
    for pat in (_DATE_RE, _TIME_RE, _COURSE_RE):
        for tok in pat.findall(text or ""):
            if tok not in corpus and tok not in missing:
                missing.append(tok)
    return missing


def send_message(
    conn: sqlite3.Connection,
    *,
    db_key: str,
    friend_id: int,
    author: str,
    text: str,
    now: datetime,
    kind: str = "chat",
    task: str = "",
    facts: list[str] | None = None,
    shared_chat_texts: list[str] | None = None,
    vault: Any | None = None,
    msg_id: str | None = None,
    transport: TransportFn | None = None,
) -> tuple[bool, str, str]:
    """Validate, store, and send one friend message. Returns `(ok, msg_id, status_or_reason)`."""
    friend = fstore.get_friend(conn, friend_id)
    if friend is None or friend["status"] != "active":
        return False, "", "Friend is not active or is paused."

    body = (text or "").strip()
    if not body or len(body) > MAX_MESSAGE_CHARS:
        return False, "", f"Message must be between 1 and {MAX_MESSAGE_CHARS} characters."

    mid = msg_id or str(uuid.uuid4())
    used_facts = list(facts or [])
    used_chat = list(shared_chat_texts or [])

    # 2. Grounding check for AI text
    if author == "ai":
        ungrounded = check_ai_grounding(body, facts=used_facts, shared_chat_texts=used_chat)
        if ungrounded:
            repo.audit(
                conn, "agent", "friend_message_blocked",
                {"friend_id": int(friend_id), "msg_id": mid, "reason": "ungrounded", "tokens": ungrounded[:5]},
                now=now,
            )
            fstore.insert_message(
                conn, msg_id=mid, friend_id=friend_id, direction="out", author=author,
                text="(blocked: ungrounded detail)", kind=kind, task=task, facts=used_facts,
                flagged=True, flag_reason=f"ungrounded: {', '.join(ungrounded[:5])}", status="blocked", now=now,
            )
            return False, mid, f"Blocked ungrounded tokens: {', '.join(ungrounded[:5])}"

    # 3. Outbound guard (blocks on ANY hit for channel='friend')
    verdict = outbound.check_outbound(conn, vault, body, channel="friend")
    if not verdict.ok or verdict.hits:
        repo.audit(
            conn, "agent", "friend_message_blocked",
            {"friend_id": int(friend_id), "msg_id": mid, "reason": "outbound_guard", "kinds": verdict.kinds},
            now=now,
        )
        fstore.insert_message(
            conn, msg_id=mid, friend_id=friend_id, direction="out", author=author,
            text="(blocked by privacy guard)", kind=kind, task=task, facts=used_facts,
            flagged=True, flag_reason="outbound_guard", status="blocked", now=now,
        )
        return False, mid, "Blocked by outbound privacy guard."

    # Store queued, then attempt send
    fstore.insert_message(
        conn, msg_id=mid, friend_id=friend_id, direction="out", author=author,
        text=body, kind=kind, task=task, facts=used_facts, status="queued", now=now,
    )
    key = finvite.get_key(db_key, friend_id, "sends")
    if not key:
        fstore.update_message_status(conn, mid, status="queued", next_try_at=fstore.next_retry_time(0, now=now), inc_attempt=True)
        return False, mid, "queued"

    meta = WireDataPart(id=mid, author=author, kind=kind, task=task, facts=used_facts)  # type: ignore[arg-type]
    fn = transport or send_a2a_message
    try:
        coro = fn(stored_address=friend["address"], bearer_key=key, text=body, meta=meta)
        try:
            loop = asyncio.get_running_loop()
            if loop.is_running():
                fstore.update_message_status(conn, mid, status="queued", next_try_at=fstore.next_retry_time(0, now=now))
                return True, mid, "queued"
        except RuntimeError:
            pass
        asyncio.run(coro)
        fstore.update_message_status(conn, mid, status="sent", sent_at=repo.utc_iso(now), inc_attempt=True)
        return True, mid, "sent"
    except Exception:  # noqa: BLE001 - offline friend stays in outbox for retry
        fstore.update_message_status(conn, mid, status="queued", next_try_at=fstore.next_retry_time(0, now=now), inc_attempt=True)
        return False, mid, "queued"


def send_group_message(
    conn: sqlite3.Connection,
    *,
    db_key: str,
    group_id: int,
    author: str,
    text: str,
    now: datetime,
    kind: str = "chat",
    task: str = "",
    facts: list[str] | None = None,
    shared_chat_texts: list[str] | None = None,
    reply_to: str | None = None,
    vault: Any | None = None,
    msg_id: str | None = None,
    transport: TransportFn | None = None,
) -> tuple[bool, str, str]:
    """Validate, store in friend_group_message, and fan out to all active group members."""
    group = fstore.get_group(conn, group_id)
    if group is None or group["status"] != "active":
        return False, "", "Group is not active or is paused."
    if str(group.get("kind") or "friends") != "friends":
        return False, "", "Friend group sending is not allowed for an AI group."

    members = [m for m in fstore.list_group_members(conn, group_id) if m["status"] == "active"]
    if not members:
        return False, "", "Group has no active connected members."

    body = (text or "").strip()
    if not body or len(body) > MAX_MESSAGE_CHARS:
        return False, "", f"Message must be between 1 and {MAX_MESSAGE_CHARS} characters."

    mid = msg_id or str(uuid.uuid4())
    used_facts = list(facts or [])
    used_chat = list(shared_chat_texts or [])

    # 1. Grounding check for AI text
    if author == "ai":
        ungrounded = check_ai_grounding(body, facts=used_facts, shared_chat_texts=used_chat)
        if ungrounded:
            repo.audit(
                conn, "agent", "friend_group_message_blocked",
                {"group_id": int(group_id), "msg_id": mid, "reason": "ungrounded", "tokens": ungrounded[:5]},
                now=now,
            )
            fstore.insert_group_message(
                conn, msg_id=mid, group_id=group_id, direction="out", author=author,
                text="(blocked: ungrounded detail)", kind=kind, task=task, facts=used_facts,
                flagged=True, flag_reason=f"ungrounded: {', '.join(ungrounded[:5])}",
                reply_to=reply_to, status="blocked", now=now,
            )
            return False, mid, f"Blocked ungrounded tokens: {', '.join(ungrounded[:5])}"

    # 2. Outbound privacy guard (blocks on ANY hit for channel='friend')
    verdict = outbound.check_outbound(conn, vault, body, channel="friend")
    if not verdict.ok or verdict.hits:
        repo.audit(
            conn, "agent", "friend_group_message_blocked",
            {"group_id": int(group_id), "msg_id": mid, "reason": "outbound_guard", "kinds": verdict.kinds},
            now=now,
        )
        fstore.insert_group_message(
            conn, msg_id=mid, group_id=group_id, direction="out", author=author,
            text="(blocked by privacy guard)", kind=kind, task=task, facts=used_facts,
            flagged=True, flag_reason="outbound_guard", reply_to=reply_to, status="blocked", now=now,
        )
        return False, mid, "Blocked by outbound privacy guard."

    # 3. Store canonical group message as queued, then fan out using each member's existing A2A key & address
    fstore.insert_group_message(
        conn, msg_id=mid, group_id=group_id, direction="out", author=author,
        text=body, kind=kind, task=task, facts=used_facts, reply_to=reply_to, status="queued", now=now,
    )

    fn = transport or send_a2a_message
    try:
        loop = asyncio.get_running_loop()
        if loop.is_running():
            return True, mid, "queued"
    except RuntimeError:
        pass

    sent_all = True
    any_sent = False
    for m in members:
        fid = int(m["id"])
        key = finvite.get_key(db_key, fid, "sends")
        if not key:
            sent_all = False
            continue
        meta = WireDataPart(
            id=f"{mid}:m{fid}",
            author=author,  # type: ignore[arg-type]
            kind=kind,  # type: ignore[arg-type]
            task=task,
            facts=used_facts,
            group_id=str(group["group_key"]),
            group_name=str(group["name"]),
        )
        try:
            asyncio.run(fn(stored_address=str(m["address"]), bearer_key=key, text=body, meta=meta))
            any_sent = True
        except Exception:  # noqa: BLE001 - offline member stays queued for retry
            sent_all = False

    if sent_all and any_sent:
        fstore.update_group_message_status(conn, mid, status="sent", sent_at=repo.utc_iso(now))
        return True, mid, "sent"
    return any_sent, mid, "queued"
