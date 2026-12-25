"""Promo cleanup card (docs/LOYAL_UPGRADES_SPEC.md B1).

Lists the newsletter and promo senders of the last 30 days (built by code from mail the promo rules or the triage
skipped), each with Keep and Unsubscribe.

- Keep: an approved `keep_sender` lesson, the same row "What I've learned" shows and removes (T1, undoable there).
- Unsubscribe: saves a `skip_sender` lesson locally first (T1, undoable there), then (via `unsubscribe_sender`) opens
  the sender's https unsubscribe link in an isolated temporary Chrome profile with no sign-ins or cookies
  (`secretary/unsubscribe.py`), presses through it deterministically, and reports `confirmed`, `pressed`,
  `needs_you`, `unsafe`, or `failed`. Never touches Agent Chrome, never sends a one-click POST from Python, and
  never sends an email (mailto-only senders stay the student's step in Outlook). Never logs or stores the full URL.

Sender names, subjects and links are untrusted mail text: the page shows them with textContent only.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from secretary import lessons, prefs
from secretary.safety import phishing
from secretary.store import repo

WINDOW_DAYS = 30
MAX_SENDERS = 15
WEEKLY_SENDERS = 8  # names in the weekly Discord message
UNSUB_WORDS = ("unsubscribe", "opt out", "opt-out", "取消訂閱", "取消订阅", "退訂", "退订", "manage preferences",
               "email preferences")


@dataclass
class PromoSender:
    sender: str
    count: int
    skipped: int
    last_subject: str
    last_seen: str
    rule: str | None          # "keep" | "skip" | None
    can_skip: bool            # False when this sender has sent mail with a course code (never muted)
    unsubscribe_url: str | None
    unsubscribe_host: str | None
    unsubscribe_mailto: str | None
    link_warning: bool        # the unsubscribe link failed the phishing checks, so it is not offered

    def as_dict(self) -> dict:
        return asdict(self)


def _unsubscribe_from_meta(meta_json: str | None) -> dict:
    try:
        meta = json.loads(meta_json) if meta_json else {}
    except (TypeError, ValueError):
        return {}
    unsub = meta.get("unsubscribe") if isinstance(meta, dict) else None
    return unsub if isinstance(unsub, dict) else {}


def _link_is_safe(url: str, sender: str, meta_json: str | None) -> bool:
    """The phishing checks run on the unsubscribe link as if it were the mail's only link."""
    rec = phishing.link_record("unsubscribe", url)
    if rec is None or rec["scheme"] != "https":
        return False
    try:
        meta = json.loads(meta_json) if meta_json else {}
    except (TypeError, ValueError):
        meta = {}
    probe = {**(meta if isinstance(meta, dict) else {}), "links": [rec]}
    try:
        warnings = phishing.check_row(sender, "", "", json.dumps(probe))
    except Exception:  # noqa: BLE001 - a broken check means: don't offer the link
        return False
    return not phishing.has_high(warnings)


def list_promo_senders(conn: sqlite3.Connection, *, now: datetime, days: int = WINDOW_DAYS,
                       limit: int = MAX_SENDERS) -> list[PromoSender]:
    since = (now - timedelta(days=days)).isoformat()
    rows = conn.execute(
        """SELECT s.name AS name, COUNT(*) AS n, SUM(r.filtered_reason IS NOT NULL) AS skipped,
                  MAX(r.fetched_at) AS last_seen, MAX(r.id) AS last_id
           FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE s.kind = 'outlook' AND r.fetched_at >= ?
           GROUP BY s.name HAVING SUM(r.filtered_reason IS NOT NULL) > 0
           ORDER BY skipped DESC, n DESC LIMIT ?""", (since, int(limit) * 2)).fetchall()
    cur = prefs.load_interests(conn)
    out: list[PromoSender] = []
    for row in rows:
        sender = row["name"].split(":", 1)[-1].strip()
        if not sender:
            continue
        last = conn.execute("SELECT title, meta_json FROM raw_item WHERE id = ?", (row["last_id"],)).fetchone()
        key = prefs.sender_key(sender)
        rule = "keep" if key in cur.keep_senders else "skip" if key in cur.skip_senders else None
        unsub = _unsubscribe_from_meta(last["meta_json"] if last else None)
        url = str(unsub.get("url") or "") or None
        warn = bool(url) and not _link_is_safe(url, sender, last["meta_json"] if last else None)
        out.append(PromoSender(
            sender=sender[:120], count=int(row["n"]), skipped=int(row["skipped"] or 0),
            last_subject=" ".join(((last["title"] if last else "") or "").split())[:100],
            last_seen=row["last_seen"], rule=rule, can_skip=not lessons._course_code_seen(conn, sender),
            unsubscribe_url=None if warn else url, unsubscribe_host=(phishing.link_record("x", url) or {}).get("host")
            if url and not warn else None,
            unsubscribe_mailto=str(unsub.get("mailto") or "") or None, link_warning=warn))
        if len(out) >= limit:
            break
    return out


def weekly_summary(conn: sqlite3.Connection, *, now: datetime, minimal: bool = False) -> str | None:
    """The Sunday Discord message: this week's promo senders the student has not decided on yet. Sender names and
    counts only, never a subject or a link; minimal detail has no names. None when there is nothing to decide."""
    from secretary.bot import messages

    todo = [p for p in list_promo_senders(conn, now=now, days=7, limit=200) if p.rule is None]
    if not todo:
        return None
    n, k = sum(p.skipped for p in todo), len(todo)
    head = (f"**Promo mail this week**: {n} {'mail' if n == 1 else 'mails'} from {k} "
            f"{'sender' if k == 1 else 'senders'} set aside.")
    where = "To keep or unsubscribe, open the desktop app: Settings, Show advanced settings, Newsletters and promo senders."
    if minimal:
        return f"{head} {where}"
    lines = [f"\u2022 {messages.esc(p.sender)}: {p.skipped}" for p in todo[:WEEKLY_SENDERS]]
    if k > WEEKLY_SENDERS:
        lines.append(f"\u2022 and {k - WEEKLY_SENDERS} more")
    return messages.fit_message("\n".join([head, *lines, where]))


def _sender_lesson(conn: sqlite3.Connection, sender: str, kind: str, *, now: datetime) -> int:
    key = prefs.sender_key(sender)
    for old in conn.execute("SELECT id FROM lesson WHERE active = 1 AND sender = ? AND kind IN (?, ?)",
                            (key, lessons.KEEP_SENDER, lessons.SKIP_SENDER)).fetchall():
        lessons.remove(conn, int(old["id"]), now=now)
    cur = conn.execute("INSERT INTO lesson(created_at, kind, sender, active) VALUES (?, ?, ?, 1)",
                       (repo.utc_iso(now), kind, key))
    prefs.set_sender_rule(conn, sender, "keep" if kind == lessons.KEEP_SENDER else "skip")
    conn.commit()
    lid = int(cur.lastrowid)
    repo.audit(conn, "owner", "promo_sender_rule", {"lesson_id": lid, "kind": kind}, now=now)
    return lid


def apply(conn: sqlite3.Connection, sender: str, action: str, *, now: datetime) -> dict:
    """Keep / unsubscribe / clear for one sender on the card. Only senders the card listed can be changed."""
    listed = {p.sender: p for p in list_promo_senders(conn, now=now, limit=200)}
    p = listed.get(sender)
    if p is None:
        return {"ok": False, "message": "That sender is not on the promo list any more."}
    if action == "keep":
        if not prefs.can_add_sender(conn, sender, "keep"):
            return {"ok": False, "message": "The keep list is full (50 senders). Remove one under What I've learned."}
        _sender_lesson(conn, sender, lessons.KEEP_SENDER, now=now)
        return {"ok": True, "message": "Kept. Mail from this sender will always reach you."}
    if action == "unsubscribe":
        if not p.can_skip:
            return {"ok": False, "message": "This sender has sent mail about a course, so I won't hide their mail."}
        if not prefs.can_add_sender(conn, sender, "skip"):
            return {"ok": False, "message": "The skip list is full (50 senders). Remove one under What I've learned."}
        _sender_lesson(conn, sender, lessons.SKIP_SENDER, now=now)
        how = ("Open the unsubscribe page in your own browser to leave the list." if p.unsubscribe_url else
               f"To leave the list, send an unsubscribe email to {p.unsubscribe_mailto} from Outlook."
               if p.unsubscribe_mailto else
               "I found no unsubscribe link; I'll keep hiding this sender's mail.")
        if p.link_warning:
            how = "The unsubscribe link looked unsafe, so I'm not showing it. I'll keep hiding this sender's mail."
        return {"ok": True, "message": "Hidden from now on. " + how,
                "unsubscribe_url": p.unsubscribe_url, "unsubscribe_mailto": p.unsubscribe_mailto}
    if action == "clear":
        key = prefs.sender_key(sender)
        for old in conn.execute("SELECT id FROM lesson WHERE active = 1 AND sender = ? AND kind IN (?, ?)",
                                (key, lessons.KEEP_SENDER, lessons.SKIP_SENDER)).fetchall():
            lessons.remove(conn, int(old["id"]), now=now)
        prefs.set_sender_rule(conn, sender, None)
        conn.commit()
        return {"ok": True, "message": "Back to normal: the usual rules decide."}
    return {"ok": False, "message": "Unknown action."}


def match_promo_senders(conn: sqlite3.Connection, query: str, *, now: datetime,
                        days: int = WINDOW_DAYS) -> list[PromoSender]:
    """Match a student's sender name/address hint against the promo list (last 30 days)."""
    q = " ".join((query or "").strip().split()).casefold().lstrip("@")
    if not q:
        return []
    listed = list_promo_senders(conn, now=now, days=days, limit=200)
    exact = [p for p in listed if p.sender.casefold() == q or prefs.sender_key(p.sender).casefold() == q]
    if exact:
        return exact
    return [p for p in listed if q in p.sender.casefold() or q in prefs.sender_key(p.sender).casefold()]


def _last_meta_json(conn: sqlite3.Connection, sender: str, *, now: datetime, days: int = WINDOW_DAYS) -> str | None:
    since = (now - timedelta(days=days)).isoformat()
    row = conn.execute(
        """SELECT r.meta_json AS meta_json FROM raw_item r JOIN source s ON s.id = r.source_id
           WHERE s.kind = 'outlook' AND s.name = ? AND r.fetched_at >= ? AND r.filtered_reason IS NOT NULL
           ORDER BY r.id DESC LIMIT 1""",
        (f"outlook:{sender}", since),
    ).fetchone()
    if row is None:
        rows = conn.execute(
            """SELECT s.name AS name, r.meta_json AS meta_json FROM raw_item r JOIN source s ON s.id = r.source_id
               WHERE s.kind = 'outlook' AND r.fetched_at >= ? AND r.filtered_reason IS NOT NULL
               ORDER BY r.id DESC LIMIT 200""",
            (since,),
        ).fetchall()
        for r in rows:
            if r["name"].split(":", 1)[-1].strip() == sender:
                return r["meta_json"]
        return None
    return row["meta_json"]


def _audit_unsubscribe(conn: sqlite3.Connection, res, *, now: datetime) -> None:  # noqa: ANN001
    """Record sender, host, result, and time only. Never store the full link, token, or page text."""
    repo.audit(conn, "agent", "promo_unsubscribe", res.audit_detail(), now=now)


def unsubscribe_sender(
    conn: sqlite3.Connection,
    sender: str,
    *,
    settings,  # noqa: ANN001
    now: datetime,
    allow_network: bool = True,
    browser_runner=None,  # noqa: ANN001
    resolver=None,  # noqa: ANN001
) -> "unsubscribe.UnsubscribeResult":
    """Owner-requested unsubscribe for one listed promo sender.

    Saves the local `skip_sender` rule BEFORE opening the page (so mail stays hidden even if the
    page fails). Never stores or logs the full unsubscribe link.
    """
    from secretary import unsubscribe
    from secretary.pipeline import live_scout

    listed = {p.sender: p for p in list_promo_senders(conn, now=now, limit=200)}
    p = listed.get(sender)
    if p is None:
        return unsubscribe.UnsubscribeResult(sender, unsubscribe.STATUS_FAILED, reason="not_on_list")
    if not p.can_skip:
        return unsubscribe.UnsubscribeResult(sender, unsubscribe.STATUS_FAILED, reason="course_sender")
    already_skipped = p.rule == "skip"
    if not already_skipped and not prefs.can_add_sender(conn, sender, "skip"):
        return unsubscribe.UnsubscribeResult(sender, unsubscribe.STATUS_FAILED, reason="skip_list_full")

    # Save skip_sender BEFORE opening the page.
    if not already_skipped:
        _sender_lesson(conn, sender, lessons.SKIP_SENDER, now=now)

    if p.link_warning:
        res = unsubscribe.UnsubscribeResult(
            sender, unsubscribe.STATUS_UNSAFE, host=None, reason="phishing_warning",
            skip_saved=True, link_warning=True,
        )
        _audit_unsubscribe(conn, res, now=now)
        return res
    if not p.unsubscribe_url:
        reason = "mailto_only" if p.unsubscribe_mailto else "no_link"
        res = unsubscribe.UnsubscribeResult(
            sender, unsubscribe.STATUS_NEEDS_YOU, host=None, reason=reason,
            skip_saved=True, unsubscribe_mailto=p.unsubscribe_mailto,
        )
        _audit_unsubscribe(conn, res, now=now)
        return res

    meta_json = _last_meta_json(conn, sender, now=now)
    recipient = unsubscribe.resolve_recipient_email(meta_json, settings, conn=conn)
    res = unsubscribe.run_unsubscribe(
        url=p.unsubscribe_url,
        sender=sender,
        meta_json=meta_json,
        recipient_email=recipient,
        settings=settings,
        allow_network=allow_network,
        resolver=resolver or live_scout._resolve_public_ip,
        browser_runner=browser_runner,
        skip_saved=True,
    )
    # Keep mailto fallback hidden if link existed, keep safe manual URL only on needs_you.
    _audit_unsubscribe(conn, res, now=now)
    return res
