"""Pages -> raw_item -> Stage-0 rules -> Stage-1 9B triage -> Stage-2 chunked extract
-> Stage-3 deadline-move detection, opportunity sync, and T2 .ics proposals.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

from secretary.collectors.base import FetchedPage
from secretary.collectors.blackboard import collect_blackboard
from secretary.collectors.canvas import collect_canvas
from secretary.collectors.cdp import connect_cdp
from secretary.collectors.fixture_pages import load_fixture_pages
from secretary.collectors.gmail import collect_gmail_messages
from secretary.config import Settings
from secretary.llm.client import JsonLLM
from secretary.pipeline.actions_t2 import propose_ics_action
from secretary.pipeline.briefing import detect_deadline_change
from secretary.pipeline.extract import extract_from_text
from secretary.pipeline.filter import decide_mail
from secretary.pipeline.opportunities import sync_opportunity_for_item
from secretary.pipeline.triage import should_auto_mute_sender, triage_mail
from secretary.prefs import Interests, load_interests
from secretary.safety.untrusted import detect_injection
from secretary.store import proactive_repo, repo
from secretary.store.db import connect


MAIL_KINDS = ("outlook",)  # course pages (Canvas, Blackboard) are never promo-filtered


def mail_skip_decision(
    row: sqlite3.Row,
    interests: Interests,
    *,
    conn: sqlite3.Connection | None = None,
) -> tuple[bool, str]:
    """Stage-0 deterministic filter before any LLM call. Attacks are never skipped."""
    if row["kind"] not in MAIL_KINDS:
        return False, "course_page"
    full_text = row["title"] + "\n" + row["body_text"]
    if detect_injection(full_text):
        return False, "possible_injection"
    sender = row["name"].split(":", 1)[-1]
    skip, reason = decide_mail(row["title"], row["body_text"], sender, interests)
    if skip:
        return True, reason
    if conn is not None and reason != "owner_keep":
        fb = proactive_repo.get_sender_feedback(conn, sender)
        if fb and should_auto_mute_sender(int(fb["dismissed_count"]), int(fb["kept_count"])):
            return True, "sender_auto_muted"
    return False, reason


def requeue_after_prefs_change(conn: sqlite3.Connection, *, now: datetime) -> int:
    """Re-check skipped mail against current lists; mail now wanted is extracted next collect."""
    interests = load_interests(conn)
    back = [
        r["id"]
        for r in repo.filtered_raw_items(conn)
        if not mail_skip_decision(r, interests, conn=conn)[0]
    ]
    if back:
        repo.clear_filtered(conn, back)
        repo.audit(conn, "owner", "requeue_filtered", {"count": len(back)}, now=now)
    return len(back)


def ingest(
    conn: sqlite3.Connection,
    llm: JsonLLM,
    settings: Settings,
    pages: list[FetchedPage],
    *,
    now: datetime,
    enable_triage: bool = True,
) -> dict:
    if repo.is_paused(conn):
        return {"paused": 1}

    proactive_repo.apply_migrations(conn)
    stats = {
        "pages": len(pages),
        "new": 0,
        "extracted": 0,
        "items": 0,
        "dropped": 0,
        "errors": 0,
        "filtered": 0,
        "triaged_promo": 0,
        "moved_deadlines": 0,
        "opps_synced": 0,
        "actions_proposed": 0,
    }
    received_by_raw: dict[int, datetime] = {}
    source_ids: dict[str, int] = {}

    for page in pages:
        source_id = repo.upsert_source(conn, page.kind, page.source_name)
        source_ids[page.source_name] = source_id
        raw_id, is_new = repo.insert_raw_item(
            conn, source_id=source_id, external_id=page.external_id, title=page.title,
            body_text=page.body_text, url=page.url, fetched_at=now, label=settings.data_label,
        )
        received_by_raw[raw_id] = page.received
        stats["new"] += int(is_new)
    for source_id in source_ids.values():
        repo.mark_source_run(conn, source_id, status="ok", when=now)

    interests = load_interests(conn)
    profile = repo.get_profile(conn)
    triage_examples = proactive_repo.list_recent_triage_examples(conn, limit=5)

    for row in repo.pending_raw_items(conn):
        received = received_by_raw.get(row["id"]) or datetime.fromisoformat(row["fetched_at"])
        text = row["title"] + "\n\n" + row["body_text"]
        skip, reason = mail_skip_decision(row, interests, conn=conn)
        if skip:
            repo.mark_filtered(conn, row["id"], reason)
            stats["filtered"] += 1
            continue

        # Stage 1: Narrow 9B triage on outlook mail (attacks & course pages always bypass)
        sender = row["name"].split(":", 1)[-1]
        if enable_triage and row["kind"] in MAIL_KINDS and not detect_injection(text):
            try:
                decision = triage_mail(
                    llm,
                    sender=sender,
                    title=row["title"],
                    body_text=row["body_text"],
                    profile=profile,
                    examples=triage_examples,
                )
            except Exception as e:  # noqa: BLE001
                repo.audit(conn, "collector", "triage_error",
                           {"raw_item_id": row["id"], "error": type(e).__name__}, now=now)
                stats["errors"] += 1
                continue
            proactive_repo.set_raw_triage(conn, row["id"], bucket=decision.bucket, reason=decision.reason)
            if decision.bucket == "promo_or_fyi":
                repo.mark_filtered(conn, row["id"], f"llm_triage:{decision.reason}")
                stats["filtered"] += 1
                stats["triaged_promo"] += 1
                continue

        # Stage 2: Chunked verbatim extraction (LLM call runs outside SQLite write transaction)
        try:
            items, dropped = extract_from_text(
                llm, text=text, source=f"{row['kind']}:{row['name']}", received=received,
                now=now, tz=settings.tz,
            )
        except Exception as e:  # noqa: BLE001
            repo.audit(conn, "collector", "extract_error",
                       {"raw_item_id": row["id"], "error": type(e).__name__}, now=now)
            stats["errors"] += 1
            continue

        # Stage 3: Atomic commit of items + deadline-move diff + opportunity sync + T2 .ics proposals
        try:
            existing_deadlines = proactive_repo.active_deadlines(conn)
            for item in items:
                item_id = repo.insert_item(conn, row["id"], item, now=now, commit=False)
                if item.type == "deadline" and item.due_at is not None and item_id is not None:
                    move = detect_deadline_change(
                        title=item.title,
                        course=item.course,
                        due_at=item.due_at,
                        existing_active=existing_deadlines,
                    )
                    if move:
                        proactive_repo.apply_deadline_move(
                            conn,
                            old_item_id=move.old_item_id,
                            new_item_id=item_id,
                            old_due_at=move.old_due_at,
                            now=now,
                            commit=False,
                        )
                        stats["moved_deadlines"] += 1
                if item.type == "opportunity" and item_id is not None:
                    sync_opportunity_for_item(
                        conn,
                        item_id=item_id,
                        item=item,
                        raw_title=row["title"],
                        raw_body=row["body_text"],
                        raw_url=row["url"],
                        organiser=sender if row["kind"] in MAIL_KINDS else row["kind"],
                        profile=profile,
                        interests=interests,
                        commit=False,
                    )
                    stats["opps_synced"] += 1
                if item.type in ("deadline", "event") and item.due_at is not None and item_id is not None:
                    if propose_ics_action(conn, item_id=item_id, item=item, now=now, commit=False):
                        stats["actions_proposed"] += 1
            repo.mark_extracted(conn, row["id"], now=now, commit=False)
            conn.commit()
        except Exception as e:  # noqa: BLE001
            conn.rollback()
            repo.audit(conn, "collector", "commit_error",
                       {"raw_item_id": row["id"], "error": type(e).__name__}, now=now)
            stats["errors"] += 1
            continue

        stats["extracted"] += 1
        stats["items"] += len(items)
        stats["dropped"] += dropped

    repo.audit(conn, "collector", "ingest", stats, now=now)
    return stats


def collect_all(settings: Settings, llm: JsonLLM, *, now: datetime, live: bool = False) -> dict:
    """One collection run on its own connection. Collects from fixtures or live sources."""
    conn = connect(settings.db_path)
    try:
        pages: list[FetchedPage] = []
        if settings.fixture_pages_dir:
            pages = load_fixture_pages(settings.fixture_pages_dir)
        elif live:
            if settings.gmail_configured:
                try:
                    pages.extend(collect_gmail_messages(
                        address=settings.gmail_address.strip(),
                        app_password=settings.gmail_app_password.replace(" ", ""),
                        query=settings.gmail_query, max_results=settings.gmail_max_messages, now=now,
                    ))
                except Exception as e:
                    repo.audit(conn, "collector", "gmail_error", {"error": type(e).__name__}, now=now)
            else:
                repo.audit(conn, "collector", "gmail_skipped", {"reason": "not_configured"}, now=now)

            try:
                with connect_cdp(settings.chrome_cdp_url) as browser:
                    try:
                        pages.extend(collect_canvas(browser, now=now))
                    except Exception as e:
                        repo.audit(conn, "collector", "canvas_error", {"error": type(e).__name__}, now=now)

                    try:
                        pages.extend(collect_blackboard(browser, now=now))
                    except Exception as e:
                        repo.audit(conn, "collector", "blackboard_error", {"error": type(e).__name__}, now=now)
            except Exception as e:
                repo.audit(conn, "collector", "cdp_error", {"error": type(e).__name__}, now=now)

        return ingest(conn, llm, settings, pages, now=now)
    finally:
        conn.close()
