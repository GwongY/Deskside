"""Worker/orchestrator for handling incoming friend messages and held drafts."""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime
from typing import Any

from secretary.friends import converse, facts as ffacts, rules as frules, send as fsend, store as fstore
from secretary.friends.models import MAX_AI_PER_DAY, MAX_AI_STREAK
from secretary.safety.untrusted import detect_injection
from secretary.store import repo


def process_incoming_message(
    conn: sqlite3.Connection,
    *,
    db_key: str,
    friend_id: int,
    msg_id: str,
    owner_name: str,
    llm: Any | None,
    now: datetime,
    tz: Any,
    vault: Any | None = None,
    transport: Any | None = None,
) -> dict[str, Any]:
    """Process one stored incoming friend message under all rules and limits."""
    friend = fstore.get_friend(conn, friend_id)
    if friend is None or friend["status"] != "active":
        return {"status": "ignored", "reason": "friend_not_active"}

    row = conn.execute("SELECT * FROM friend_message WHERE id = ? AND friend_id = ?", (msg_id, int(friend_id))).fetchone()
    if row is None:
        return {"status": "ignored", "reason": "not_found"}
    text = str(row["text"])

    # Rule 8: injection check
    if row["flagged"] or detect_injection(text):
        fstore.update_friend_status(conn, friend_id, status="paused", paused_reason="Possible prompt injection detected.", now=now)
        return {"status": "paused", "reason": "injection"}

    # Rule 11: AI streak & daily caps
    day_start = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    if fstore.ai_streak_count(conn, friend_id) >= MAX_AI_STREAK:
        return {"status": "stopped_limit", "reason": "ai_streak_limit"}
    if fstore.ai_sent_today(conn, friend_id, day_start=day_start) >= MAX_AI_PER_DAY:
        return {"status": "stopped_limit", "reason": "ai_daily_limit"}

    shared = fstore.recent_shared_messages(conn, friend_id)
    shared_texts = [str(m.get("text") or "") for m in shared]
    ask = converse.classify_message(llm, shared_messages=shared, incoming_text=text, friend_name=str(friend["name"]))

    # Rule 2: code reads rules BEFORE any fact is fetched
    rules = frules.get_rules(conn, friend_id)
    sharing_note = frules.get_sharing_note(conn, friend_id)
    share_topics, ask_topics, never_topics = frules.partition_topics(rules, list(ask.topics))

    if never_topics and not share_topics and not ask_topics:
        refusal = "I cannot share details on that topic."
        ok, out_id, st = fsend.send_message(
            conn, db_key=db_key, friend_id=friend_id, author="ai", text=refusal,
            facts=[], shared_chat_texts=shared_texts, now=now, vault=vault, transport=transport,
        )
        _save_owner_summary(conn, friend_id=friend_id, friend_name=str(friend["name"]),
                            incoming_text=text, outcome="Refused (topic rule is set to never).", now=now, reply_to=msg_id)
        return {"status": "refused", "sent_id": out_id, "send_status": st, "ok": ok}

    # Fetch facts ONLY for `share` topics
    share_facts: list[str] = []
    for t in share_topics:
        share_facts.extend(
            ffacts.fetch_topic_facts(
                conn, friend_id, t, now=now, tz=tz,
                start_date=ask.start_date, end_date=ask.end_date, course=ask.course,
            )
        )

    # If any topic is `ask`, create a held draft from asked topics and send fixed line
    if ask_topics:
        ask_facts: list[str] = []
        for t in ask_topics:
            if t != "other":
                ask_facts.extend(
                    ffacts.fetch_topic_facts(
                        conn, friend_id, t, now=now, tz=tz,
                        start_date=ask.start_date, end_date=ask.end_date, course=ask.course,
                    )
                )
        draft_text = "" if ask_topics == ["other"] else converse.draft_reply(
            llm, shared_messages=shared, facts=ask_facts, friend_name=str(friend["name"]),
            sharing_note=sharing_note,
        )
        held_id = str(uuid.uuid4())
        fstore.insert_message(
            conn, msg_id=held_id, friend_id=friend_id, direction="held", author="ai",
            text=draft_text, facts=ask_facts, reply_to=msg_id, status="held", now=now,
        )
        hold_line = f"I'll check with {owner_name}."
        fsend.send_message(
            conn, db_key=db_key, friend_id=friend_id, author="ai", text=hold_line,
            facts=[], shared_chat_texts=shared_texts, now=now, vault=vault, transport=transport,
        )
        _save_owner_summary(conn, friend_id=friend_id, friend_name=str(friend["name"]),
                            incoming_text=text, outcome=f"Created a held draft for {', '.join(ask_topics)}.", now=now, reply_to=msg_id)
        return {"status": "held", "held_id": held_id, "ask_topics": ask_topics}

    # Overlap computation for meeting times (code only)
    in_facts = []
    try:
        import json
        in_facts = json.loads(row["facts_json"] or "[]")
    except ValueError:
        in_facts = []
    if "free_times" in share_topics and in_facts:
        theirs = ffacts.parse_free_slots_from_facts(in_facts)
        mine = ffacts.parse_free_slots_from_facts(share_facts)
        if theirs and mine:
            overlap = ffacts.compute_overlap(mine, theirs, limit=3)
            if overlap:
                share_facts = [f"Overlap {s.day} {s.start}-{s.end}" for s in overlap]
            else:
                share_facts = ["No overlapping free slots found."]

    reply_text = converse.draft_reply(
        llm, shared_messages=shared, facts=share_facts, friend_name=str(friend["name"]),
        sharing_note=sharing_note,
    )
    ok, out_id, st = fsend.send_message(
        conn, db_key=db_key, friend_id=friend_id, author="ai", text=reply_text,
        facts=share_facts, shared_chat_texts=shared_texts, now=now, vault=vault, transport=transport,
    )
    if not ok and st.startswith("Blocked ungrounded"):
        # Rule 5: if grounding check fails, fall back to a fixed template filled by code
        safe_text = "; ".join(share_facts) if share_facts else "I have no details to share on that right now."
        ok, out_id, st = fsend.send_message(
            conn, db_key=db_key, friend_id=friend_id, author="ai", text=safe_text,
            facts=share_facts, shared_chat_texts=shared_texts, now=now, vault=vault, transport=transport,
        )
    repo.audit(conn, "agent", "friend_reply", {"friend_id": int(friend_id), "reply_to": msg_id, "ok": ok}, now=now)
    _save_owner_summary(conn, friend_id=friend_id, friend_name=str(friend["name"]),
                        incoming_text=text, outcome=f"Replied automatically ({', '.join(share_topics) or 'smalltalk'}).", now=now, reply_to=msg_id)
    return {"status": "replied" if ok else "blocked", "sent_id": out_id, "send_status": st}


def _save_owner_summary(
    conn: sqlite3.Connection,
    *,
    friend_id: int,
    friend_name: str,
    incoming_text: str,
    outcome: str,
    now: datetime,
    reply_to: str | None = None,
) -> None:
    snippet = " ".join((incoming_text or "").split())[:140]
    summary = f"{friend_name}'s AI says: \"{snippet}\". {outcome}"
    fstore.insert_message(
        conn, msg_id=str(uuid.uuid4()), friend_id=friend_id, direction="summary",
        author="system", text=summary, kind="status", reply_to=reply_to, status="received", now=now,
    )


def propose_meeting(
    conn: sqlite3.Connection,
    *,
    db_key: str,
    friend_id: int,
    start_date: str | None = None,
    end_date: str | None = None,
    question: str = "When can we meet next week?",
    now: datetime,
    tz: Any,
    vault: Any | None = None,
    transport: Any | None = None,
) -> tuple[bool, str, str]:
    """Fetch owner's own free_times ranges (no labels) and send a meeting-time request."""
    my_facts = ffacts.fetch_topic_facts(
        conn, friend_id, "free_times", now=now, tz=tz,
        start_date=start_date, end_date=end_date,
    )
    return fsend.send_message(
        conn, db_key=db_key, friend_id=friend_id, author="ai",
        text=(question or "When can we meet next week?").strip(),
        kind="chat", task="meet", facts=my_facts, now=now, vault=vault, transport=transport,
    )


def process_incoming_group_message(
    conn: sqlite3.Connection,
    *,
    db_key: str,
    group_id: int,
    msg_id: str,
    owner_name: str,
    llm: Any | None,
    now: datetime,
    tz: Any,
    vault: Any | None = None,
    transport: Any | None = None,
) -> dict[str, Any]:
    """Process one stored incoming group message under strictest-rule intersection and all safety limits."""
    import json

    group = fstore.get_group(conn, group_id)
    if group is None or group["status"] != "active":
        return {"status": "ignored", "reason": "group_not_active"}
    if str(group.get("kind") or "friends") != "friends":
        return {"status": "ignored", "reason": "not_friend_group"}

    row = conn.execute(
        "SELECT * FROM friend_group_message WHERE id = ? AND group_id = ?",
        (msg_id, int(group_id)),
    ).fetchone()
    if row is None:
        return {"status": "ignored", "reason": "not_found"}
    text = str(row["text"])
    sender_fid = int(row["sender_friend_id"]) if row["sender_friend_id"] is not None else None

    # Injection check: pause both group and sender friend
    if row["flagged"] or detect_injection(text):
        fstore.update_group_status(
            conn, group_id, status="paused", paused_reason="Possible prompt injection detected.", now=now
        )
        if sender_fid is not None:
            fstore.update_friend_status(
                conn, sender_fid, status="paused", paused_reason="Possible prompt injection detected.", now=now
            )
        return {"status": "paused", "reason": "injection"}

    # AI streak & daily caps for the group
    if fstore.group_ai_streak_count(conn, group_id) >= MAX_AI_STREAK:
        return {"status": "stopped_limit", "reason": "ai_streak_limit"}
    if fstore.group_ai_sent_today(conn, group_id, now=now) >= MAX_AI_PER_DAY:
        return {"status": "stopped_limit", "reason": "ai_daily_limit"}

    members = fstore.list_group_members(conn, group_id)
    member_ids = [int(m["id"]) for m in members]
    group_label = str(group["name"])

    shared = fstore.recent_group_shared_messages(conn, group_id)
    shared_texts = [str(m.get("text") or "") for m in shared]
    ask = converse.classify_message(llm, shared_messages=shared, incoming_text=text, friend_name=group_label)

    # Strictest-rule intersection across ALL members: never > ask > share
    rules = frules.intersect_group_rules(conn, member_ids)
    group_notes = [frules.get_sharing_note(conn, mid) for mid in member_ids]
    group_sharing_note = " | ".join(n for n in group_notes if n)[:400]
    share_topics, ask_topics, never_topics = frules.partition_topics(rules, list(ask.topics))

    if never_topics and not share_topics and not ask_topics:
        refusal = "I cannot share details on that topic in this group."
        ok, out_id, st = fsend.send_group_message(
            conn, db_key=db_key, group_id=group_id, author="ai", text=refusal,
            facts=[], shared_chat_texts=shared_texts, now=now, vault=vault, transport=transport,
        )
        _save_group_owner_summary(
            conn, group_id=group_id, group_name=group_label, incoming_text=text,
            outcome="Refused (strictest member rule is set to never).", now=now, reply_to=msg_id,
        )
        return {"status": "refused", "sent_id": out_id, "send_status": st, "ok": ok}

    # Fetch facts ONLY for `share` topics (plans uses group plans, others use code fetchers)
    def _fetch_group_topic(topic: str) -> list[str]:
        if topic == "plans":
            plans = fstore.list_group_plans(conn, group_id)
            return [
                f"Group Plan #{p['id']}: {p['title']} ({p['when_at'] or 'no time'}, {p['status']})"
                for p in plans[:10]
            ]
        ref_fid = sender_fid or (member_ids[0] if member_ids else 0)
        return ffacts.fetch_topic_facts(
            conn, ref_fid, topic, now=now, tz=tz,
            start_date=ask.start_date, end_date=ask.end_date, course=ask.course,
        )

    share_facts: list[str] = []
    for t in share_topics:
        share_facts.extend(_fetch_group_topic(t))

    # Any `ask` topic produces a held T2 draft for the group
    if ask_topics:
        ask_facts: list[str] = []
        for t in ask_topics:
            if t != "other":
                ask_facts.extend(_fetch_group_topic(t))
        draft_text = "" if ask_topics == ["other"] else converse.draft_reply(
            llm, shared_messages=shared, facts=ask_facts, friend_name=group_label,
            sharing_note=group_sharing_note,
        )
        held_id = str(uuid.uuid4())
        fstore.insert_group_message(
            conn, msg_id=held_id, group_id=group_id, direction="held", author="ai",
            text=draft_text, facts=ask_facts, reply_to=msg_id, status="held", now=now,
        )
        hold_line = f"I'll check with {owner_name}."
        fsend.send_group_message(
            conn, db_key=db_key, group_id=group_id, author="ai", text=hold_line,
            facts=[], shared_chat_texts=shared_texts, now=now, vault=vault, transport=transport,
        )
        _save_group_owner_summary(
            conn, group_id=group_id, group_name=group_label, incoming_text=text,
            outcome=f"Created a held group draft for {', '.join(ask_topics)}.", now=now, reply_to=msg_id,
        )
        return {"status": "held", "held_id": held_id, "ask_topics": ask_topics}

    # Multi-member meeting overlap computation in code
    if "free_times" in share_topics:
        mine = ffacts.parse_free_slots_from_facts(share_facts)
        member_slot_lists: list[list[Any]] = []
        # Gather latest free slots shared by each distinct member in this group (plus current message)
        seen_by_member: dict[int, list[Any]] = {}
        try:
            in_facts = json.loads(row["facts_json"] or "[]")
        except ValueError:
            in_facts = []
        if sender_fid is not None and in_facts:
            cur_slots = ffacts.parse_free_slots_from_facts(in_facts)
            if cur_slots:
                seen_by_member[sender_fid] = cur_slots
        hist_rows = conn.execute(
            "SELECT sender_friend_id, facts_json FROM friend_group_message "
            "WHERE group_id = ? AND direction = 'in' AND sender_friend_id IS NOT NULL "
            "ORDER BY created_at DESC, rowid DESC LIMIT 30",
            (int(group_id),),
        ).fetchall()
        for hr in hist_rows:
            sfid = int(hr["sender_friend_id"])
            if sfid in seen_by_member:
                continue
            try:
                hf = json.loads(hr["facts_json"] or "[]")
            except ValueError:
                hf = []
            slots = ffacts.parse_free_slots_from_facts(hf)
            if slots:
                seen_by_member[sfid] = slots
        if mine and seen_by_member:
            member_slot_lists = [mine, *seen_by_member.values()]
            overlap = ffacts.compute_group_overlap(member_slot_lists, limit=3)
            if overlap:
                share_facts = [f"Overlap {s.day} {s.start}-{s.end}" for s in overlap]
            else:
                share_facts = ["No overlapping free slots found across the group."]

    reply_text = converse.draft_reply(
        llm, shared_messages=shared, facts=share_facts, friend_name=group_label,
        sharing_note=group_sharing_note,
    )
    ok, out_id, st = fsend.send_group_message(
        conn, db_key=db_key, group_id=group_id, author="ai", text=reply_text,
        facts=share_facts, shared_chat_texts=shared_texts, now=now, vault=vault, transport=transport,
    )
    if not ok and st.startswith("Blocked ungrounded"):
        safe_text = "; ".join(share_facts) if share_facts else "I have no details to share on that right now."
        ok, out_id, st = fsend.send_group_message(
            conn, db_key=db_key, group_id=group_id, author="ai", text=safe_text,
            facts=share_facts, shared_chat_texts=shared_texts, now=now, vault=vault, transport=transport,
        )
    repo.audit(conn, "agent", "friend_group_reply", {"group_id": int(group_id), "reply_to": msg_id, "ok": ok}, now=now)
    _save_group_owner_summary(
        conn, group_id=group_id, group_name=group_label, incoming_text=text,
        outcome=f"Replied automatically to group ({', '.join(share_topics) or 'smalltalk'}).", now=now, reply_to=msg_id,
    )
    return {"status": "replied" if ok else "blocked", "sent_id": out_id, "send_status": st}


def _save_group_owner_summary(
    conn: sqlite3.Connection,
    *,
    group_id: int,
    group_name: str,
    incoming_text: str,
    outcome: str,
    now: datetime,
    reply_to: str | None = None,
) -> None:
    snippet = " ".join((incoming_text or "").split())[:140]
    summary = f"[{group_name}] \"{snippet}\". {outcome}"
    fstore.insert_group_message(
        conn, msg_id=str(uuid.uuid4()), group_id=group_id, direction="summary",
        author="system", text=summary, kind="status", reply_to=reply_to, status="received", now=now,
    )


def propose_group_meeting(
    conn: sqlite3.Connection,
    *,
    db_key: str,
    group_id: int,
    start_date: str | None = None,
    end_date: str | None = None,
    question: str = "When can everyone meet next week?",
    now: datetime,
    tz: Any,
    vault: Any | None = None,
    transport: Any | None = None,
) -> tuple[bool, str, str]:
    """Fetch owner's own free_times ranges (no labels) and fan out a group meeting-time request."""
    group = fstore.get_group(conn, group_id)
    if group is None or str(group.get("kind") or "friends") != "friends":
        return False, "", "Not a friend group."
    members = fstore.list_group_members(conn, group_id)
    member_ids = [int(m["id"]) for m in members]
    rules = frules.intersect_group_rules(conn, member_ids)
    if rules.get("free_times") == "never":
        return False, "", "Group rule for free_times is set to never."
    if rules.get("free_times") != "share":
        return False, "", "Group rule for free_times requires approval (ask) before sharing free times."
    ref_fid = member_ids[0] if member_ids else 0
    my_facts = ffacts.fetch_topic_facts(
        conn, ref_fid, "free_times", now=now, tz=tz,
        start_date=start_date, end_date=end_date,
    )
    return fsend.send_group_message(
        conn, db_key=db_key, group_id=group_id, author="ai",
        text=(question or "When can everyone meet next week?").strip(),
        kind="chat", task="meet", facts=my_facts, now=now, vault=vault, transport=transport,
    )


async def flush_and_process_tick(
    db_path: str,
    *,
    now: datetime,
    tz: Any,
    llm: Any | None = None,
    last_daily: dict[int, str] | None = None,
    transport: Any | None = None,
    vault_fn: Any | None = None,
) -> dict[str, int]:
    """Flush due outbox messages, process pending incoming friend & group messages, and run daily checks."""
    import asyncio as _asyncio
    import json
    from pathlib import Path

    from secretary.friends import client as fclient, daily as fdaily, invite as finvite
    from secretary.friends.models import WireDataPart
    from secretary.store import vault_lock
    from secretary.store.db import connect

    data_dir = Path(db_path).parent

    def _is_locked() -> bool:
        return vault_lock.is_locked(data_dir) or vault_lock.is_campus_locked(data_dir)

    if _is_locked():
        return {"sent": 0, "processed": 0}

    send_fn = transport or fclient.send_a2a_message
    sent_count = 0
    processed_count = 0

    conn = connect(db_path)
    try:
        if repo.is_paused(conn):
            return {"sent": 0, "processed": 0}
        owner_name = str(repo.get_profile(conn).get("name") or "Me")

        for msg in fstore.due_outbox(conn, now=now):
            if _is_locked():
                return {"sent": sent_count, "processed": processed_count}
            fid = int(msg["friend_id"])
            fr = fstore.get_friend(conn, fid)
            key = finvite.get_key(str(db_path), fid, "sends")
            if not fr or fr["status"] != "active" or not key:
                continue
            try:
                meta = WireDataPart(
                    id=str(msg["id"]),
                    author=str(msg["author"]),  # type: ignore[arg-type]
                    kind=str(msg["kind"]),  # type: ignore[arg-type]
                    task=str(msg["task"] or ""),
                    facts=json.loads(msg.get("facts_json") or "[]"),
                )
                await send_fn(
                    stored_address=str(fr["address"]),
                    bearer_key=key,
                    text=str(msg["text"]),
                    meta=meta,
                )
                fstore.update_message_status(
                    conn, str(msg["id"]), status="sent", sent_at=repo.utc_iso(now), inc_attempt=True,
                )
                sent_count += 1
            except Exception:  # noqa: BLE001 - retry later with backoff
                fstore.update_message_status(
                    conn, str(msg["id"]), status="queued",
                    next_try_at=fstore.next_retry_time(int(msg.get("attempts", 0)) + 1, now=now),
                    inc_attempt=True,
                )

        for gmsg in fstore.due_group_outbox(conn, now=now):
            if _is_locked():
                return {"sent": sent_count, "processed": processed_count}
            gid = int(gmsg["group_id"])
            grp = fstore.get_group(conn, gid)
            if not grp or grp["status"] != "active" or str(grp.get("kind") or "friends") != "friends":
                continue
            active_members = [m for m in fstore.list_group_members(conn, gid) if m["status"] == "active"]
            if not active_members:
                continue
            all_ok = True
            any_ok = False
            for m in active_members:
                if _is_locked():
                    return {"sent": sent_count, "processed": processed_count}
                fid = int(m["id"])
                key = finvite.get_key(str(db_path), fid, "sends")
                if not key:
                    all_ok = False
                    continue
                try:
                    meta = WireDataPart(
                        id=f"{gmsg['id']}:m{fid}",
                        author=str(gmsg["author"]),  # type: ignore[arg-type]
                        kind=str(gmsg["kind"]),  # type: ignore[arg-type]
                        task=str(gmsg["task"] or ""),
                        facts=json.loads(gmsg.get("facts_json") or "[]"),
                        group_id=str(grp["group_key"]),
                        group_name=str(grp["name"]),
                    )
                    await send_fn(
                        stored_address=str(m["address"]),
                        bearer_key=key,
                        text=str(gmsg["text"]),
                        meta=meta,
                    )
                    any_ok = True
                except Exception:  # noqa: BLE001
                    all_ok = False
            if all_ok and any_ok:
                fstore.update_group_message_status(conn, str(gmsg["id"]), status="sent", sent_at=repo.utc_iso(now))
                sent_count += 1

        pending_in = fstore.pending_incoming(conn)
        for inc in pending_in:
            if _is_locked():
                return {"sent": sent_count, "processed": processed_count}

            def _run_one(fid: int = int(inc["friend_id"]), mid: str = str(inc["id"])) -> dict[str, Any]:
                c2 = connect(db_path)
                v2 = vault_fn() if callable(vault_fn) else None
                try:
                    return process_incoming_message(
                        c2, db_key=str(db_path), friend_id=fid, msg_id=mid,
                        owner_name=owner_name, llm=llm, now=now, tz=tz, vault=v2, transport=transport,
                    )
                finally:
                    c2.close()
                    if v2 is not None:
                        v2.close()

            res = await _asyncio.to_thread(_run_one)
            if res.get("status") != "ignored":
                processed_count += 1

        pending_grp_in = fstore.pending_group_incoming(conn)
        for ginc in pending_grp_in:
            if _is_locked():
                return {"sent": sent_count, "processed": processed_count}

            def _run_one_group(gid: int = int(ginc["group_id"]), mid: str = str(ginc["id"])) -> dict[str, Any]:
                c2 = connect(db_path)
                v2 = vault_fn() if callable(vault_fn) else None
                try:
                    return process_incoming_group_message(
                        c2, db_key=str(db_path), group_id=gid, msg_id=mid,
                        owner_name=owner_name, llm=llm, now=now, tz=tz, vault=v2, transport=transport,
                    )
                finally:
                    c2.close()
                    if v2 is not None:
                        v2.close()

            res = await _asyncio.to_thread(_run_one_group)
            if res.get("status") != "ignored":
                processed_count += 1

        if last_daily is not None and not _is_locked():
            today_s = now.date().isoformat()
            for fr in fstore.list_friends(conn):
                if _is_locked():
                    return {"sent": sent_count, "processed": processed_count}
                fid = int(fr["id"])
                if fr["status"] != "active" or last_daily.get(fid) == today_s:
                    continue
                last_daily[fid] = today_s
                note = fdaily.daily_check_message(conn, fid, now=now)
                if note:
                    fstore.insert_message(
                        conn, msg_id=str(uuid.uuid4()), friend_id=fid, direction="summary",
                        author="system", text=note, kind="status", status="received", now=now,
                    )
    finally:
        conn.close()
    return {"sent": sent_count, "processed": processed_count}
