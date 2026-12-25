"""Live data-protection self-check, retention pruning and clean-exit wipe.

Every check is computed from runtime state (config, database rows, the audit hash chain, the
finance vault file, the permission-tier code); nothing is hardcoded to PASS. The framework labels
name what each control is meant to evidence; they are not a legal compliance determination.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from secretary import requestlog, undo
from secretary.chat.intents import _INTENT_TIERS, IntentTier
from secretary.config import Settings
from secretary.llm.client import is_local
from secretary.safety.tiers import can_execute_tier
from secretary.store import finance_db, repo

# Every action kind the agent can record. T2: staged on this PC, owner-approved, nothing sent.
# create_draft: the finance pipeline's text-only bank query (agents/state.ProposedAction), never sent.
# export_study_plan: a study plan as an .ics file for the owner to import (docs/STUDY_PLAN_SPEC.md).
# fill_form: a filled copy of an uploaded PDF form, built in memory for the owner to sign and submit
# himself (docs/FORM_FILL_SPEC.md); the action row holds field names and keys, never values.
# export_my_data: the owner's own data file from "My data" (docs/TRUST_UPGRADES_SPEC.md U2); the row holds
# byte and row counts, never contents. forget_data: an owner-approved local delete from chat (ids and counts).
KNOWN_T2_ACTION_KINDS = frozenset({"scout_url", "export_ics", "draft_email", "create_draft", "export_study_plan",
                                   "fill_form", "export_my_data", "forget_data"})
# T2S: one email through the owner's Outlook, each with its own signed approval.
KNOWN_T2S_ACTION_KINDS = frozenset({"send_email"})
RETENTION_PLACEHOLDER = "[REDACTED_BY_RETENTION_TTL]"

# Documents the controls are mapped to (checked against public sources, Dec 2026). HKMA ART is written
# for banks: it is cited as an alignment reference for the finance vault, not as a rule that applies here.
REFERENCES: dict[str, dict[str, str]] = {
    "PCPD-AGENTIC-2026": {
        "issuer": "Office of the Privacy Commissioner for Personal Data, Hong Kong",
        "title": "Artificial Intelligence: Model Personal Data Protection Framework - Protecting Personal Data Privacy in the Use of Agentic AI (with Annex A Security Checklist)",
        "date": "2026-08-25",
    },
    "TC260-AGENT-2026": {
        "issuer": "National Technical Committee 260 on Cybersecurity of Standardization Administration of China",
        "title": "Practical Guidance of Cybersecurity Standards - Security Guidelines for the Deployment and Use of AI Agents",
        "date": "2026-07",
    },
    "HKMA-ART-2026": {
        "issuer": "Hong Kong Monetary Authority",
        "title": "\"ART\" Framework (Accountability, Resilience, Trust) for responsible A.I. adoption in banking",
        "date": "2026-10-15",
        "scope_note": "banking sector; alignment reference only",
    },
}


def _send_violations(conn: sqlite3.Connection, max_per_day: int, tz) -> list[str]:
    """Every recorded email send must carry the evidence of the T2S rules."""
    bad: list[str] = []
    per_day: dict[str, int] = {}
    # a source item the owner deleted himself (My data) is gone, not untrusted
    owner_deleted_data = conn.execute("SELECT 1 FROM audit WHERE event = 'my_data_delete' LIMIT 1").fetchone() is not None
    for r in conn.execute("SELECT id, payload_json, decision, executed_at FROM action WHERE kind = 'send_email'"):
        try:
            p = json.loads(r["payload_json"])
        except ValueError:
            bad.append(f"#{r['id']}:payload")
            continue
        if r["decision"] != "approved":
            bad.append(f"#{r['id']}:not_approved")
        if not p.get("approval_token_id"):
            bad.append(f"#{r['id']}:no_token")
        sources = p.get("recipient_sources") or {}
        recipients = list(p.get("to") or []) + list(p.get("cc") or [])
        if not recipients or any(sources.get(a) not in ("typed", "contact") for a in recipients):
            bad.append(f"#{r['id']}:recipient_not_owner_sourced")
        item_id = p.get("item_id")
        if item_id not in (None, 0, "0"):  # 0 = standalone owner-direct email with no untrusted source item
            item = conn.execute("SELECT suspicious FROM item WHERE id = ?", (item_id,)).fetchone()
            if (item is None and not owner_deleted_data) or (item is not None and item["suspicious"]):
                bad.append(f"#{r['id']}:untrusted_source_item")
        if r["executed_at"]:
            day = datetime.fromisoformat(r["executed_at"]).astimezone(tz).date().isoformat()
            per_day[day] = per_day.get(day, 0) + 1
    bad += [f"{d}:over_daily_limit" for d, n in sorted(per_day.items()) if n > max_per_day]
    return bad


def _rule_of_two_check(conn: sqlite3.Connection, settings: Settings) -> tuple[bool, str]:
    """Untrusted input never meets an external action without the owner.

    Paying, transferring, submitting, logging in and deleting are impossible (T3). Email sending
    (T2S) holds all three Rule-of-Two properties, so every send must show one approval of the exact
    message, recipients the owner gave, a non-suspicious source item and the daily limit."""
    t3_refused = not can_execute_tier("T3", approved=True)[0]
    blocked = sorted(k for k, t in _INTENT_TIERS.items() if t == IntentTier.T3_BLOCKED)
    send_intents = sorted(k for k, t in _INTENT_TIERS.items() if t == IntentTier.T2S_SEND)
    kinds = {r[0] for r in conn.execute("SELECT DISTINCT kind FROM action")}
    unknown = sorted(kinds - KNOWN_T2_ACTION_KINDS - KNOWN_T2S_ACTION_KINDS)
    pending = int(conn.execute("SELECT COUNT(*) FROM action WHERE decision = 'pending'").fetchone()[0])
    sends = int(conn.execute("SELECT COUNT(*) FROM action WHERE kind = 'send_email'").fetchone()[0])
    violations = _send_violations(conn, settings.email_send_max_per_day, settings.tz)
    ok = (t3_refused and blocked == ["prohibited_t3"] and send_intents == ["send_email"]
          and not unknown and not violations)
    return ok, (f"t3_refused_even_if_approved={t3_refused}, t3_intents={blocked}, "
                f"unknown_action_kinds={unknown}, pending_actions={pending}, "
                f"email_send_mode={settings.email_send_mode}, emails_recorded={sends}, "
                f"send_rule_violations={violations[:5]}")


def _network_check(conn: sqlite3.Connection, ts: datetime) -> dict[str, Any]:
    """A5: the real network ledger shows no unexpected destination in the last 7 days [Real]."""
    from secretary.safety import egress

    since = ts - timedelta(days=7)
    rows = conn.execute("SELECT category, SUM(attempts) AS n FROM egress_event WHERE hour >= ? GROUP BY category",
                        (repo.utc_iso(since)[:13],)).fetchall()
    base = {"id": "NET-EGRESS", "framework": "PDPO DPP 4 (security), data minimisation",
            "references": ["PCPD-AGENTIC-2026", "TC260-AGENT-2026"],
            "control": "No unexpected network destinations in the last 7 days [Real]"}
    if not rows:
        return {**base, "passed": None, "evidence": "No data yet: the network ledger has no connections recorded."}
    unexpected = sum(int(r["n"] or 0) for r in rows if r["category"] == egress.UNEXPECTED)
    total = sum(int(r["n"] or 0) for r in rows)
    return {**base, "passed": unexpected == 0, "evidence": f"connections_recorded={total}, unexpected={unexpected}"}


def build_compliance_report(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Live data-protection scorecard for the dashboard and the judge sandbox."""
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    local_llm_ok = is_local(settings.llm_base_url)
    chain_ok, chain_count = repo.verify_audit_chain(conn)
    vstatus = finance_db.vault_status(settings)
    quarantined_count = int(conn.execute("SELECT COUNT(*) FROM item WHERE suspicious = 1").fetchone()[0])
    cutoff = repo.utc_iso(ts - timedelta(days=settings.retention_raw_days))
    overdue_raw = int(conn.execute(
        "SELECT COUNT(*) FROM raw_item WHERE fetched_at < ? AND body_text != ? "
        "AND source_id NOT IN (SELECT id FROM source WHERE kind = 'decoy')",
        (cutoff, RETENTION_PLACEHOLDER)).fetchone()[0])
    vault_ok = (not vstatus["db_present"]) or (
        vstatus["encrypted_at_rest"] and vstatus["key_protection"] in ("passphrase", "dpapi", "macos_keychain", "env"))
    rule2_ok, rule2_evidence = _rule_of_two_check(conn, settings)

    checks = [
        {
            "id": "DPP1-LOCAL-INFERENCE",
            "framework": "PDPO DPP 1 & 3",
            "references": ["PCPD-AGENTIC-2026", "TC260-AGENT-2026"],
            "control": "Local-only inference (student data never leaves loopback)",
            "passed": local_llm_ok,
            "evidence": f"llm_base_url={settings.llm_base_url}",
        },
        {
            "id": "DPP2-RETENTION",
            "framework": "PDPO DPP 2 (retention)",
            "references": ["PCPD-AGENTIC-2026"],
            "control": "Raw mail bodies past the retention TTL have been purged",
            "passed": 1 <= settings.retention_raw_days <= 365 and overdue_raw == 0,
            "evidence": f"retention_raw_days={settings.retention_raw_days}, overdue_raw_bodies={overdue_raw}",
        },
        {
            "id": "DPP4-VAULT",
            "framework": "PDPO DPP 4 (security)",
            "references": ["PCPD-AGENTIC-2026", "HKMA-ART-2026"],
            "control": "Finance vault isolated and encrypted at rest with a protected key",
            "passed": bool(vault_ok),
            "evidence": (
                f"db_present={vstatus['db_present']}, encrypted_at_rest={vstatus['encrypted_at_rest']}, "
                f"campus_db_encrypted={vstatus.get('campus_db_encrypted')}, "
                f"passphrase_lock={vstatus.get('passphrase_lock')}, "
                f"key_protection={vstatus['key_protection']}, dpapi_evidence={vstatus['evidence_sealed_dpapi']}, "
                f"personal_details_saved={vstatus['personal_details']}"  # a count only
            ),
        },
        {
            "id": "RULE-OF-TWO",
            "framework": "Agents Rule of Two (human approval for external actions)",
            "references": ["TC260-AGENT-2026", "PCPD-AGENTIC-2026"],
            "control": ("Pay/transfer/submit/login/delete impossible (T3); every email sent has one owner "
                        "approval of the exact message, owner-given recipients, a trusted source item and "
                        "stays within the daily limit (T2S)"),
            "passed": rule2_ok,
            "evidence": f"{rule2_evidence}, quarantined_items={quarantined_count}",
        },
        {
            "id": "AUDIT-CHAIN",
            "framework": "Accountability",
            "references": ["HKMA-ART-2026"],
            "control": "Tamper-evident hash-chained audit_chain verifies",
            "passed": bool(chain_ok),
            "evidence": f"chain_valid={chain_ok}, entries={chain_count}",
        },
        _network_check(conn, ts),
    ]

    judged = [c for c in checks if c["passed"] is not None]  # "no data yet" is neither a pass nor a fail
    passed_n = sum(1 for c in judged if c["passed"])
    return {
        "generated_at": ts.isoformat(timespec="seconds"),
        "policy_version": settings.policy_version,
        "data_label": settings.data_label,
        "score": f"{passed_n}/{len(judged)}",
        "all_passed": passed_n == len(judged),
        "references": REFERENCES,
        "disclaimer": "Self-check of technical controls mapped to these documents; not a legal compliance opinion.",
        "asset_register": {
            "llm_endpoint": settings.llm_base_url,
            "llm_model": settings.llm_model,
            "campus_db": str(settings.db_path),
            "finance_db": str(settings.finance_db_path),
            "collectors_enabled": {
                "gmail_imap": settings.gmail_configured,
                "chrome_cdp": bool(settings.chrome_cdp_url),
                "dev_cortex": settings.dev_repo_path is not None,
                "notes_cortex": settings.notes_dir is not None,
                "finance_drop": True,
            },
        },
        "checks": checks,
    }


def prune_expired_raw_bodies(
    conn: sqlite3.Connection,
    *,
    retention_days: int,
    now: datetime | None = None,
) -> int:
    """DPP 2 retention: blank raw_item.body_text older than retention_days.

    Hashes, titles and extracted items (with their short evidence quotes) are kept. Uploaded blank
    PDF forms older than 7 days are deleted in the same call (the return value counts mail bodies only).
    """
    cutoff = repo.utc_iso((now or datetime.now(timezone.utc)) - timedelta(days=retention_days))
    from secretary.store import account_vault
    account_vault.purge_older_than(conn, cutoff)  # vault copies are deleted with the main copy (B4)
    cur = conn.execute(
        "UPDATE raw_item SET body_text = ?, meta_json = NULL, filtered_detail = NULL WHERE fetched_at < ? AND body_text != ? "
        "AND source_id NOT IN (SELECT id FROM source WHERE kind = 'decoy')",  # the decoy keeps its body (canary)
        (RETENTION_PLACEHOLDER, cutoff, RETENTION_PLACEHOLDER),
    )
    conn.commit()
    try:
        from secretary.safety import egress
        egress.prune(conn, now or datetime.now(timezone.utc))  # network ledger: 90 days
    except Exception:  # noqa: BLE001 - retention of the ledger must not stop the mail purge
        pass
    purge_expired_form_uploads(conn, now=now)  # same call sites: uploaded blank forms live 7 days
    stamp = now or datetime.now(timezone.utc)
    requestlog.purge(conn, now=stamp)  # the owner's own words behind a change: 30 days (PRIVACY_PROOF_SPEC B1)
    undo.purge(conn, now=stamp)  # undo states (they can hold an old profile value): the 7-day window plus a day
    repo.purge_proactive_sent(conn, now=stamp)  # proactive dedupe keys: 90 days (pipeline/proactive.py)
    return int(cur.rowcount)


def purge_expired_form_uploads(conn: sqlite3.Connection, *, now: datetime | None = None) -> int:
    """Delete uploaded blank PDF forms older than repo.FORM_UPLOAD_KEEP_DAYS (docs/FORM_FILL_SPEC.md)."""
    return repo.purge_form_uploads(conn, now=now or datetime.now(timezone.utc))


_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
_CHUNK = 1024 * 1024


def _overwrite_and_unlink(p: Path) -> None:
    size = p.stat().st_size
    with p.open("r+b") as f:
        written = 0
        while written < size:
            n = min(_CHUNK, size - written)
            f.write(b"\x00" * n)
            written += n
        f.flush()
        os.fsync(f.fileno())
    p.unlink()


def decommission_wipe(
    paths: list[Path],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Clean exit: zero-overwrite and delete local DBs/keys (plus SQLite -wal/-shm/-journal files).

    The overwrite is best effort: on SSDs, wear levelling can keep old blocks, so the strongest
    protection for finance.db is that it was SQLCipher-encrypted and its key file is wiped too.
    finance.db also holds the `personal_detail` table (HKID, phone, ...), so wiping it, its key and
    its Keychain entry shreds those details with everything else; the campus DB holds the uploaded
    blank forms (`form_upload`).
    The receipt digest makes the receipt tamper-evident; it is not a signature.
    """
    from secretary.store import vault_lock

    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    wiped: list[str] = []
    skipped: list[str] = []
    targets: list[Path] = []
    keychain_removed: list[str] = []
    dirs_to_lock: set[Path] = set()
    for p in paths:
        targets.append(p)
        targets.extend(p.with_name(p.name + s) for s in _SQLITE_SIDECARS)
        if p.suffix == ".db":
            # crypto-shredding: the SQLCipher key goes with the database (file and macOS Keychain entry)
            key_file = finance_db.key_file_for(p)
            if key_file not in paths:
                targets.append(key_file)
            mp = vault_lock.meta_path(p.parent)
            if mp not in targets:
                targets.append(mp)
            dirs_to_lock.add(p.parent)
            if finance_db.delete_keychain_key(p):
                keychain_removed.append(str(p))
    for d in dirs_to_lock:
        vault_lock.lock(d)
    for p in targets:
        if not p.is_file():
            if p in paths:
                skipped.append(str(p))
            continue
        _overwrite_and_unlink(p)
        wiped.append(str(p))

    receipt_body = f"{ts}|{'|'.join(sorted(wiped))}|keychain:{'|'.join(sorted(keychain_removed))}"
    return {
        "wiped_at": ts,
        "wiped_files": wiped,
        "not_present": skipped,
        "keychain_entries_removed": keychain_removed,
        "receipt_digest_sha256": hashlib.sha256(receipt_body.encode("utf-8")).hexdigest(),
    }
