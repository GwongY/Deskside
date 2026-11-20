"""Pages -> raw_item -> evidence-checked items. Failures stay pending and are retried next run."""
from __future__ import annotations

import sqlite3
from datetime import datetime

from secretary.collectors.base import FetchedPage
from secretary.collectors.blackboard import collect_blackboard
from secretary.collectors.canvas import collect_canvas
from secretary.collectors.cdp import CDPConnectionError, SessionExpired, connect_cdp
from secretary.collectors.fixture_pages import load_fixture_pages
from secretary.collectors.gmail import collect_gmail_messages
from secretary.config import Settings
from secretary.llm.client import JsonLLM
from secretary.pipeline.deadlines import record_move_if_any
from secretary.pipeline.extract import extract_from_text
from secretary.pipeline.filter import decide_mail
from secretary.pipeline.opportunities import sync_opportunity_cards
from secretary.pipeline.triage import should_triage, skip_reason, triage_mail
from secretary.prefs import Interests, load_interests
from secretary.safety.untrusted import detect_injection
from secretary.store import repo
from secretary.store.db import connect


MAIL_KINDS = ("outlook",)  # course pages (Canvas, Blackboard) are never promo-filtered


MUTE_AFTER = 3  # "Not relevant" taps on one sender, with nothing ever kept from it


def mail_skip_decision(row: sqlite3.Row, interests: Interests,
                       muted: frozenset[str] | set[str] = frozenset()) -> tuple[bool, str]:
    """Whether a pending raw item is skipped before the LLM.

    Order: attacks are never skipped (they must be flagged) -> the owner's keep words always win ->
    skip words and built-in promo rules -> senders the owner keeps dismissing.
    """
    if row["kind"] not in MAIL_KINDS:
        return False, "course_page"
    if detect_injection(row["title"] + "\n" + row["body_text"]):
        return False, "possible_injection"
    sender = row["name"].split(":", 1)[-1]
    skip, reason = decide_mail(row["title"], row["body_text"], sender, interests)
    if skip or reason.startswith("keep:"):
        return skip, reason
    if sender.strip().casefold() in muted:
        return True, "sender_muted"
    return False, reason


TRIAGE_REASON = "triage:promo"


def triage_skips(conn: sqlite3.Connection, llm: JsonLLM, row: sqlite3.Row, interests: Interests,
                 profile: dict[str, str], *, now: datetime) -> bool:
    """True when the model calls the mail a mass promo. Any error keeps the mail (fail open)."""
    sender = row["name"].split(":", 1)[-1]
    try:
        decision = triage_mail(llm, sender=sender, title=row["title"], body=row["body_text"],
                               interests=interests, profile=profile)
    except Exception as e:  # noqa: BLE001 - type only: messages may quote mail text
        repo.audit(conn, "collector", "triage_error", {"raw_item_id": row["id"], "error": type(e).__name__}, now=now)
        return False
    return skip_reason(decision) is not None


def requeue_after_prefs_change(conn: sqlite3.Connection, *, now: datetime) -> int:
    """Re-check skipped mail against the current lists; mail now wanted is extracted next collect."""
    interests = load_interests(conn)
    muted = repo.muted_senders(conn, threshold=MUTE_AFTER)
    back = []
    for r in repo.filtered_raw_items(conn):
        skip, reason = mail_skip_decision(r, interests, muted)
        if r["filtered_reason"] == TRIAGE_REASON:  # the model skipped it: only a keep word brings it back
            skip = not reason.startswith("keep:")
        if not skip:
            back.append(r["id"])
    if back:
        repo.clear_filtered(conn, back)
        repo.audit(conn, "owner", "requeue_filtered", {"count": len(back)}, now=now)
    return len(back)


def ingest(conn: sqlite3.Connection, llm: JsonLLM, settings: Settings, pages: list[FetchedPage],
           *, now: datetime) -> dict:
    if repo.is_paused(conn):
        return {"paused": 1}

    stats = {"pages": len(pages), "new": 0, "extracted": 0, "items": 0, "dropped": 0, "errors": 0,
             "filtered": 0, "triaged_out": 0, "moved": 0}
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
    muted = repo.muted_senders(conn, threshold=MUTE_AFTER)
    profile = repo.get_profile(conn)
    for row in repo.pending_raw_items(conn):
        received = received_by_raw.get(row["id"]) or datetime.fromisoformat(row["fetched_at"])
        text = row["title"] + "\n\n" + row["body_text"]
        skip, reason = mail_skip_decision(row, interests, muted)
        if not skip and settings.llm_triage and reason not in ("course_page", "possible_injection") \
                and not reason.startswith("keep:") and should_triage(row["title"], row["body_text"]):
            if triage_skips(conn, llm, row, interests, profile, now=now):
                skip, reason = True, TRIAGE_REASON
                stats["triaged_out"] += 1
        if skip:
            repo.mark_filtered(conn, row["id"], reason)
            stats["filtered"] += 1
            continue
        try:
            items, dropped = extract_from_text(
                llm, text=text, source=f"{row['kind']}:{row['name']}", received=received,
                now=now, tz=settings.tz, chunk_tokens=settings.chunk_tokens,
            )
            for item in items:  # all items of this raw item, any moves and its mark commit together
                item_id = repo.insert_item(conn, row["id"], item, now=now, commit=False)
                if record_move_if_any(conn, raw_item_id=row["id"], new_item_id=item_id, item=item, now=now):
                    stats["moved"] += 1
            repo.mark_extracted(conn, row["id"], now=now, commit=False)
            conn.commit()
        except Exception as e:  # noqa: BLE001 - one bad item must not stop the rest
            conn.rollback()
            repo.audit(conn, "collector", "extract_error",
                       {"raw_item_id": row["id"], "error": type(e).__name__}, now=now)
            stats["errors"] += 1
            continue
        stats["extracted"] += 1
        stats["items"] += len(items)
        stats["dropped"] += dropped

    stats["opportunity_cards"] = sync_opportunity_cards(conn, now=now)  # also backfills older items
    repo.audit(conn, "collector", "ingest", stats, now=now)
    return stats


def collect_all(settings: Settings, llm: JsonLLM, *, now: datetime, live: bool = False) -> dict:
    """One collection run on its own connection. Collects from fixtures or live sources."""
    conn = connect(settings.db_path)
    try:
        pages: list[FetchedPage] = []
        needs_login: list[str] = []
        chrome_closed = False
        if settings.fixture_pages_dir:
            pages = load_fixture_pages(settings.fixture_pages_dir)
        elif live:
            # 1. Forwarded Outlook via Gmail
            if settings.gmail_configured:
                try:
                    pages.extend(collect_gmail_messages(
                        address=settings.gmail_address.strip(),
                        app_password=settings.gmail_app_password.replace(" ", ""),
                        query=settings.gmail_query, max_results=settings.gmail_max_messages, now=now,
                    ))
                except Exception as e:  # type only: the message could echo account details
                    repo.audit(conn, "collector", "gmail_error", {"error": type(e).__name__}, now=now)
            else:
                repo.audit(conn, "collector", "gmail_skipped", {"reason": "not_configured"}, now=now)

            # 2. Blackboard & Canvas via agent Chrome CDP
            try:
                with connect_cdp(settings.chrome_cdp_url) as browser:
                    for name, collector in (("canvas", collect_canvas), ("blackboard", collect_blackboard)):
                        try:
                            pages.extend(collector(browser, now=now))
                        except SessionExpired:
                            needs_login.append(name)
                            repo.audit(conn, "collector", "session_expired", {"source": name}, now=now)
                        except Exception as e:
                            repo.audit(conn, "collector", f"{name}_error", {"error": type(e).__name__}, now=now)
            except Exception as e:
                chrome_closed = isinstance(e, CDPConnectionError)
                repo.audit(conn, "collector", "cdp_error", {"error": type(e).__name__}, now=now)

        stats = ingest(conn, llm, settings, pages, now=now)
        if live and not settings.fixture_pages_dir:
            stats["needs_login"] = needs_login  # the bot turns these into "please sign in" DMs
            stats["chrome_closed"] = chrome_closed
        return stats
    finally:
        conn.close()
