"""Message warnings at ingest and on show (docs/TRUST_UPGRADES_SPEC.md U3).

`scan_page` runs `safety/phishing.assess_message` for each new mail and stores only the codes
(`mail_warning`). A HIGH warning marks the items made from that mail `suspicious`, which the digest,
calendar export and the emailed-question path already skip. Nothing here fetches a link, opens an
attachment, unsubscribes, replies, reports or deletes mail.

The sentence the owner reads is rebuilt from the stored message each time (`warnings_for_raw`), so no mail
text is kept twice. If the body has since been blanked by retention, the code's own generic sentence is used.
"""
from __future__ import annotations

import dataclasses
import json
import sqlite3
from datetime import datetime
from typing import Any

from secretary.collectors.base import FetchedPage
from secretary import undo
from secretary.safety import phishing
from secretary.safety.phishing import MailWarning
from secretary.store import repo


def sender_of(source_name: str) -> str:
    """'outlook:Name <a@b>' -> 'Name <a@b>'."""
    return source_name.split(":", 1)[-1] if ":" in source_name else source_name


def scan_page(conn: sqlite3.Connection, raw_item_id: int, page: FetchedPage, *, now: datetime) -> list[MailWarning]:
    """Assess one newly stored mail and keep the codes. Never raises: a failed scan must not stop collection."""
    try:
        warnings = phishing.assess_message(sender_of(page.source_name), page.title, page.body_text, page.meta)
        if not warnings:
            return []
        repo.add_mail_warnings(conn, raw_item_id, [(w.code, w.severity) for w in warnings], now=now)
        repo.audit(conn, "collector", "mail_warning",
                   {"raw_item_id": raw_item_id, "codes": [w.code for w in warnings],
                    "high": phishing.has_high(warnings)}, now=now)
        return warnings
    except Exception as e:  # noqa: BLE001 - type only: messages may quote mail text
        repo.audit(conn, "collector", "mail_warning_error", {"raw_item_id": raw_item_id, "error": type(e).__name__},
                   now=now)
        return []


def apply_to_items(conn: sqlite3.Connection, raw_item_id: int) -> int:
    """Hold the items made from a message that has an open HIGH warning. Returns how many were marked."""
    if repo.has_high_mail_warning(conn, raw_item_id):
        return repo.mark_items_suspicious_for_raw(conn, raw_item_id)
    return 0


ASK_CODE = "asks_to_email"
AI_SCAM_CODE = "ai_scam"
AI_CAREFUL_CODE = "ai_careful"
QUESTION_CODES = (ASK_CODE, AI_SCAM_CODE)


def _show_careful(conn: sqlite3.Connection) -> bool:
    """True unless the owner explicitly turned off `scam_show_careful`."""
    raw = repo.get_setting(conn, "override.scam_show_careful")
    if raw is None:
        return True
    try:
        return json.loads(raw) is not False
    except ValueError:
        return True


def run_ai_scam_check(conn: sqlite3.Connection, llm: Any, raw_item_id: int, *, now: datetime,
                      force: bool = False, own_address: str = "") -> Any:
    """Judge one stored mail with the local AI once, before the sorter may skip it.
    If the AI is off, stores `not_checked` so it is checked when the AI is on again."""
    from secretary.pipeline import scam_check as sc

    existing = repo.get_scam_check(conn, raw_item_id)
    stored = None
    if existing is not None and existing["status"] == "checked":
        stored = sc.ScamCheckResult(
            status="checked",
            verdict=existing["verdict"],
            pretends_to_be=existing["pretends_to_be"],
            wants=existing["wants"],
            reason=existing["reason"],
            quote=existing["quote"],
            raised_by=tuple(x for x in (existing["raised_by"] or "").split(",") if x),
        )
        if not force:
            return stored
    mail = repo.raw_item_mail(conn, raw_item_id)
    if mail is None:
        return None
    from secretary.pipeline import scam_second_look as second

    res = sc.check_message(
        llm,
        known_domains=second.owner_domains(conn),
        sender=sender_of(mail["name"]),
        subject=mail["title"],
        body=mail["body_text"] or "",
        meta=mail["meta_json"],
        conn=conn,
        exclude_raw_item_id=raw_item_id,
    )
    if stored is not None and res.status != "checked":
        if res.status == "not_checked":
            return res  # the AI is off: what is stored stays
        res = stored  # no usable answer this time: the second look starts from the first one
    if res.status == "checked" and res.verdict in ("scam", "careful"):
        res = _with_second_look(conn, llm, raw_item_id, mail, res, own_address)
    repo.upsert_scam_check(
        conn, raw_item_id,
        status=res.status,
        verdict=res.verdict,
        pretends_to_be=res.pretends_to_be,
        wants=res.wants,
        reason=res.reason,
        quote=res.quote,
        raised_by=",".join(res.raised_by),
        now=now,
    )
    if res.status == "checked" and res.verdict == "scam":
        repo.add_mail_warnings(conn, raw_item_id, [(AI_SCAM_CODE, phishing.HIGH)], now=now)
        apply_to_items(conn, raw_item_id)
        repo.audit(conn, "collector", "mail_warning",
                   {"raw_item_id": raw_item_id, "codes": [AI_SCAM_CODE], "high": True}, now=now)
    elif res.status == "checked" and res.verdict == "careful" and _show_careful(conn):
        repo.add_mail_warnings(conn, raw_item_id, [(AI_CAREFUL_CODE, phishing.MEDIUM)], now=now)
        repo.audit(conn, "collector", "mail_warning",
                   {"raw_item_id": raw_item_id, "codes": [AI_CAREFUL_CODE], "high": False}, now=now)
    return res


def _with_second_look(conn: sqlite3.Connection, llm: Any, raw_item_id: int, mail: Any, res: Any, own_address: str) -> Any:
    """The same mail judged again with what the owner's own data says about it (`scam_second_look`)."""
    from secretary.pipeline import scam_second_look as second

    known = second.known_facts(conn, raw_item_id, mail,
                               own_addresses=second.own_addresses(conn, own_address))
    fine = second.look_again(llm, res, sender=sender_of(mail["name"]), subject=mail["title"],
                             body=mail["body_text"] or "", known=known)
    if fine is None:
        return res
    return dataclasses.replace(res, raised_by=(*res.raised_by, second.LOOKED),
                               **({"verdict": "no_signs"} if fine else {}))


def look_at_open_warnings(conn: sqlite3.Connection, llm: Any, *, now: datetime, own_address: str = "",
                          limit: int = 40) -> int:
    """Warnings given before the second look existed (or while the AI was off) get it once. Returns how many went away."""
    from secretary.pipeline import scam_second_look as second

    gone = 0
    for (rid,) in conn.execute(
            """SELECT DISTINCT w.raw_item_id FROM mail_warning w JOIN scam_check c ON c.raw_item_id = w.raw_item_id
               WHERE w.code IN (?, ?) AND w.dismissed_at IS NULL AND instr(c.raised_by, ?) = 0
               ORDER BY w.raw_item_id DESC LIMIT ?""", (AI_SCAM_CODE, AI_CAREFUL_CODE, second.LOOKED, limit)).fetchall():
        before = {r["code"] for r in repo.mail_warning_rows(conn, rid)}
        if not (repo.raw_item_mail(conn, rid)["body_text"] or "").strip():
            continue  # the text is gone: nothing to judge
        conn.commit()  # no open write while the AI thinks: the rest of the app would wait and fail
        res = run_ai_scam_check(conn, llm, rid, now=now, force=True, own_address=own_address)
        if res is not None and res.status == "not_checked":
            break  # the AI is off: the others wait for the next run
        if res is None or res.status != "checked" or res.verdict != "no_signs":
            continue
        gone += 1
        if before <= {AI_SCAM_CODE, AI_CAREFUL_CODE}:
            dismiss(conn, rid, now=now, actor="collector")  # also lets go of what was held only for this
        else:
            conn.execute("DELETE FROM mail_warning WHERE raw_item_id = ? AND code IN (?, ?)", (rid, AI_SCAM_CODE, AI_CAREFUL_CODE))
            conn.commit()
    return gone


def ask_about_held(conn: sqlite3.Connection, *, now: datetime) -> int:
    """Turn "held for the words 'send an email' and nothing else" into a question for the owner. Runs after every
    ingest, so messages held earlier are asked about too. Nothing is released here. Returns how many are new."""
    from secretary.agents.nodes import INJECTION_PATTERN_RE, PHISHING_PATTERN_RE  # lazy: nodes is heavy

    asked = 0
    for (rid,) in conn.execute(
            """SELECT DISTINCT i.raw_item_id FROM item i JOIN raw_item r ON r.id = i.raw_item_id
               JOIN source s ON s.id = r.source_id
               WHERE i.suspicious = 1 AND i.status = 'active' AND s.kind != 'decoy'
                 AND NOT EXISTS (SELECT 1 FROM mail_warning w WHERE w.raw_item_id = i.raw_item_id)
               ORDER BY i.raw_item_id DESC LIMIT 200""").fetchall():
        mail = repo.raw_item_mail(conn, rid)
        text = f"{mail['title']}\n{mail['body_text'] or ''}" if mail else ""
        if INJECTION_PATTERN_RE.search(text) or PHISHING_PATTERN_RE.search(text) \
                or not phishing.asks_to_email_line(text):
            continue
        repo.add_mail_warnings(conn, rid, [(ASK_CODE, phishing.CODES[ASK_CODE][0])], now=now)
        repo.audit(conn, "collector", "mail_warning", {"raw_item_id": rid, "codes": [ASK_CODE], "high": False}, now=now)
        asked += 1
    return asked


def open_questions(conn: sqlite3.Connection, *, limit: int = 5, unasked_only: bool = False) -> list[dict[str, Any]]:
    """Messages waiting for the owner's yes or no (asks_to_email or ai_scam), newest first.
    Title, sender, reason and quote are untrusted text."""
    out = []
    q_sql = ("SELECT raw_item_id, code FROM mail_warning WHERE code IN (?, ?) AND dismissed_at IS NULL"
             + (" AND alerted_at IS NULL" if unasked_only else "")
             + " ORDER BY raw_item_id DESC LIMIT ?")
    seen: set[int] = set()
    for r in conn.execute(q_sql, (ASK_CODE, AI_SCAM_CODE, limit)).fetchall():
        rid = int(r[0])
        if rid in seen:
            continue
        seen.add(rid)
        code = str(r[1])
        mail = repo.raw_item_mail(conn, rid)
        if mail is None:
            continue
        if code == AI_SCAM_CODE:
            sc_row = repo.get_scam_check(conn, rid)
            reason = (sc_row["reason"] if sc_row else "") or phishing.CODES[AI_SCAM_CODE][1]
            quote = (sc_row["quote"] if sc_row else "") or ""
            out.append({"raw_item_id": rid, "kind": AI_SCAM_CODE, "code": AI_SCAM_CODE, "title": mail["title"][:200],
                        "source": repo.source_display_label(mail["kind"], mail["name"])[0][:200],
                        "reason": reason[:280], "quote": quote[:200]})
        else:
            out.append({"raw_item_id": rid, "kind": ASK_CODE, "code": ASK_CODE, "title": mail["title"][:200],
                        "source": repo.source_display_label(mail["kind"], mail["name"])[0][:200],
                        "reason": "", "quote": phishing.asks_to_email_line(f"{mail['title']}\n{mail['body_text'] or ''}") or ""})
    return out


def open_careful_lines(conn: sqlite3.Connection, *, limit: int = 5) -> list[dict[str, Any]]:
    """Messages marked `careful` by the AI (shown as one line on Home; items are not held)."""
    if not _show_careful(conn):
        return []
    out = []
    for r in conn.execute(
        "SELECT raw_item_id FROM mail_warning WHERE code = ? AND dismissed_at IS NULL ORDER BY raw_item_id DESC LIMIT ?",
        (AI_CAREFUL_CODE, limit),
    ).fetchall():
        rid = int(r[0])
        mail = repo.raw_item_mail(conn, rid)
        if mail is None:
            continue
        sc_row = repo.get_scam_check(conn, rid)
        out.append({
            "raw_item_id": rid,
            "title": mail["title"][:200],
            "source": repo.source_display_label(mail["kind"], mail["name"])[0][:200],
            "reason": ((sc_row["reason"] if sc_row else "") or phishing.CODES[AI_CAREFUL_CODE][1])[:280],
        })
    return out


def keep_hidden(conn: sqlite3.Connection, raw_item_id: int, *, now: datetime) -> bool:
    """The owner's 'Keep it hidden': the question is closed and the items stay held. Recorded in corrections."""
    rows = repo.mail_warning_rows(conn, raw_item_id)
    matched = [r["code"] for r in rows]
    if not any(r["code"] in QUESTION_CODES or r["severity"] == phishing.HIGH for r in rows):
        return False
    tr = undo.begin(conn, "mail_warning_dismiss", {"raw_item_id": raw_item_id})
    conn.execute(
        "UPDATE mail_warning SET dismissed_at = ? WHERE raw_item_id = ? AND dismissed_at IS NULL",
        (repo.utc_iso(now), raw_item_id),
    )
    repo.audit(conn, "owner", "mail_warning_kept", {"raw_item_id": raw_item_id, "codes": matched}, now=now)
    conn.execute(
        "INSERT INTO correction(ts, kind, raw_item_id, item_id, sender, before, after) VALUES (?, ?, ?, NULL, NULL, ?, ?)",
        (repo.utc_iso(now), "scam_confirmed", raw_item_id, ",".join(sorted(set(matched))), "kept_hidden"),
    )
    conn.commit()
    undo.finish(tr, conn, now=now)
    return True


def refresh_assessments(db_path, *, now: datetime) -> None:
    """Re-evaluate obsolete derived findings, not owner decisions or independent item holds."""
    from secretary.store.db import connect

    conn = connect(db_path)
    try:
        for rid in repo.warned_raw_item_ids(conn, limit=-1):
            rows = repo.mail_warning_rows(conn, rid)
            review = {r["code"] for r in rows} & {
                "link_mismatch", "urgent_threat", "brand_mismatch", "reply_to_differs",
            }
            if not review:
                continue
            mail = repo.raw_item_mail(conn, rid)
            if not mail or not (mail["body_text"] or "").strip():
                continue  # retention or an unavailable vault is not evidence of safety
            try:
                meta = json.loads(mail["meta_json"] or "{}")
                if not isinstance(meta, dict) or not isinstance(meta.get("links"), list):
                    continue
                if not meta["links"]:
                    review.discard("link_mismatch")
                if not meta.get("reply_to_domain"):
                    review.discard("reply_to_differs")
                fresh = phishing.assess_message(sender_of(mail["name"]), mail["title"], mail["body_text"], meta)
            except (TypeError, ValueError):
                continue
            obsolete = review.difference(w.code for w in fresh)
            if not obsolete:
                continue
            with conn:
                conn.executemany("DELETE FROM mail_warning WHERE raw_item_id=? AND code=? AND dismissed_at IS NULL",
                                 [(rid, code) for code in obsolete])
                repo.add_mail_warnings(conn, rid, [(w.code, w.severity) for w in fresh], now=now, commit=False)
                if repo.has_high_mail_warning(conn, rid):
                    repo.mark_items_suspicious_for_raw(conn, rid, commit=False)
                # The historical suspicious bit is shared with injection and extraction checks.
                # Never clear it merely because an address warning changed.
                repo.audit(conn, "collector", "mail_warning_reassessed",
                           {"raw_item_id": rid, "obsolete": sorted(obsolete)}, now=now, commit=False)
    finally:
        conn.close()


def warnings_for_raw(conn: sqlite3.Connection, raw_item_id: int, *, include_dismissed: bool = False) -> list[MailWarning]:
    """The open warnings of one stored message, with their sentences rebuilt from the message itself."""
    rows = repo.mail_warning_rows(conn, raw_item_id, include_dismissed=include_dismissed)
    if not rows:
        return []
    mail = repo.raw_item_mail(conn, raw_item_id)
    fresh: dict[str, MailWarning] = {}
    if mail is not None:
        try:
            fresh = {w.code: w for w in phishing.check_row(sender_of(mail["name"]), mail["title"], mail["body_text"],
                                                           mail["meta_json"])}
        except Exception:  # noqa: BLE001
            fresh = {}
        if line := phishing.asks_to_email_line(f"{mail['title']}\n{mail['body_text'] or ''}"):
            fresh[ASK_CODE] = dataclasses.replace(phishing.generic_warning(ASK_CODE), evidence_line=line)
    sc_row = repo.get_scam_check(conn, raw_item_id)
    if sc_row is not None and sc_row["status"] == "checked":
        if sc_row["verdict"] == "scam":
            fresh[AI_SCAM_CODE] = MailWarning(
                AI_SCAM_CODE, phishing.HIGH,
                sc_row["reason"] or phishing.CODES[AI_SCAM_CODE][1],
                sc_row["reason"] or phishing.CODES[AI_SCAM_CODE][2],
                sc_row["quote"] or "",
            )
        elif sc_row["verdict"] == "careful":
            fresh[AI_CAREFUL_CODE] = MailWarning(
                AI_CAREFUL_CODE, phishing.MEDIUM,
                sc_row["reason"] or phishing.CODES[AI_CAREFUL_CODE][1],
                sc_row["reason"] or phishing.CODES[AI_CAREFUL_CODE][2],
                sc_row["quote"] or "",
            )
    out = [fresh.get(r["code"]) or phishing.generic_warning(r["code"]) for r in rows]
    return phishing.sort_warnings(w for w in out if w is not None)


def link_hosts(meta_json: str | None, limit: int = 6) -> list[str]:
    """Distinct link host names recorded for a mail (names only, never a full link)."""
    if not meta_json:
        return []
    try:
        meta = json.loads(meta_json)
    except ValueError:
        return []
    hosts: list[str] = []
    for lk in (meta.get("links") if isinstance(meta, dict) and isinstance(meta.get("links"), list) else []):
        h = phishing.clean_host(lk.get("host") if isinstance(lk, dict) else "")
        if h and h not in hosts:
            hosts.append(h)
    return hosts[:limit]


def _api(w: MailWarning) -> dict[str, str]:
    en, zh = phishing.render(w, "en"), phishing.render(w, "zh-HK")
    return {"code": w.code, "severity": w.severity, "headline": en["headline"], "headline_zh": zh["headline"],
            "reason": en["reason"], "reason_zh": zh["reason"], "evidence": en["evidence"]}


def warned_mails(conn: sqlite3.Connection, *, limit: int = 50) -> list[dict[str, Any]]:
    """Messages with an open warning, for the dashboard. Untrusted strings (title, sender, evidence) are sent
    as plain text and shown with textContent."""
    show_careful = _show_careful(conn)
    out: list[dict[str, Any]] = []
    for rid in repo.warned_raw_item_ids(conn, limit=limit):
        mail = repo.raw_item_mail(conn, rid)
        if mail is None:
            continue
        ws = warnings_for_raw(conn, rid)
        if not show_careful:
            ws = [w for w in ws if w.code != AI_CAREFUL_CODE]
        if not ws:
            continue
        items = [int(r[0]) for r in conn.execute("SELECT id FROM item WHERE raw_item_id = ? ORDER BY id", (rid,))]
        out.append({"raw_item_id": rid, "title": mail["title"][:200], "sender": sender_of(mail["name"])[:200],
                    "received": mail["fetched_at"], "severity": ws[0].severity, "item_ids": items,
                    "link_hosts": link_hosts(mail["meta_json"]), "warnings": [_api(w) for w in ws]})
    return out


def dismiss(conn: sqlite3.Connection, raw_item_id: int, *, now: datetime, actor: str = "owner") -> dict[str, Any] | None:
    """'It's fine': owner override for ONE message. Audited with ids and codes only, and recorded in corrections."""
    rows = repo.mail_warning_rows(conn, raw_item_id)
    if not rows:
        return None
    codes = [r["code"] for r in rows]
    tr = undo.begin(conn, "mail_warning_dismiss", {"raw_item_id": raw_item_id}) if actor == "owner" else None
    dismissed, released = repo.dismiss_mail_warnings(conn, raw_item_id, now=now)
    repo.audit(conn, actor, "mail_warning_dismissed",
               {"raw_item_id": raw_item_id, "codes": codes, "items_released": released}, now=now)
    if actor == "owner" and any(c in (AI_SCAM_CODE, AI_CAREFUL_CODE) for c in codes):
        conn.execute(
            "INSERT INTO correction(ts, kind, raw_item_id, item_id, sender, before, after) VALUES (?, ?, ?, NULL, NULL, ?, ?)",
            (repo.utc_iso(now), "not_phishing", raw_item_id, ",".join(sorted(set(codes))), "dismissed"),
        )
        conn.commit()
    if tr is not None:
        undo.finish(tr, conn, now=now)
    repo.append_audit_chain(conn, run_id=f"mail-warning-{raw_item_id}", node_name="mail_warning_dismissed",
                            tier="T1", status="ok", now=now)
    return {"raw_item_id": raw_item_id, "dismissed": dismissed, "items_released": released}
