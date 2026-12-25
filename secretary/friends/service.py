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
    share_topics, ask_topics, never_topics = frules.partition_topics(rules, list(ask.topics))

    if never_topics and not share_topics and not ask_topics:
        refusal = "I cannot share details on that topic."
        ok, out_id, st = fsend.send_message(
            conn, db_key=db_key, friend_id=friend_id, author="ai", text=refusal,
            facts=[], shared_chat_texts=shared_texts, now=now, vault=vault, transport=transport,
        )
        _save_owner_summary(conn, friend_id=friend_id, friend_name=str(friend["name"]),
                            incoming_text=text, outcome="Refused (topic rule is set to never).", now=now)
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
            llm, shared_messages=shared, facts=ask_facts, friend_name=str(friend["name"])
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
                            incoming_text=text, outcome=f"Created a held draft for {', '.join(ask_topics)}.", now=now)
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

    reply_text = converse.draft_reply(llm, shared_messages=shared, facts=share_facts, friend_name=str(friend["name"]))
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
                        incoming_text=text, outcome=f"Replied automatically ({', '.join(share_topics) or 'smalltalk'}).", now=now)
    return {"status": "replied" if ok else "blocked", "sent_id": out_id, "send_status": st}


def _save_owner_summary(
    conn: sqlite3.Connection,
    *,
    friend_id: int,
    friend_name: str,
    incoming_text: str,
    outcome: str,
    now: datetime,
) -> None:
    snippet = " ".join((incoming_text or "").split())[:140]
    summary = f"{friend_name}'s AI says: \"{snippet}\". {outcome}"
    fstore.insert_message(
        conn, msg_id=str(uuid.uuid4()), friend_id=friend_id, direction="summary",
        author="system", text=summary, kind="status", status="received", now=now,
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
