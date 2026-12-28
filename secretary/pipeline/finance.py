"""Finance vault pipeline: categorise, spot recurring charges, bills due, anomalies, T2 helpers.

Read-only by design. Nothing here moves money or talks to a bank:
- T0/T1: parse local statements, store masked records in data/finance.db, flag anomalies.
- T2 (owner approves): a bill-due .ics reminder, a monthly budget CSV, and a text-only dispute
  email draft. Nothing is ever sent. Each can be wrapped in a `ProposedAction`, whose kinds are
  limited to export_ics / create_draft / scout_url, so FPS transfers, bill payments, brokerage
  orders and credentialed bank logins cannot even be represented (T3).
- Audit: only event types and counts are logged, never a merchant, amount or balance.
"""
from __future__ import annotations

import csv
import io
import re
import sqlite3
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from secretary.agents.state import ProposedAction
from secretary.collectors import finance_drop
from secretary.domain import AnomalyFlag, BillDue, TransactionRecord, TxCategory, mask_text
from secretary.llm.client import JsonLLM
from secretary.pipeline.actions import _ics_text
from secretary.store import finance_db

EXPORT_DIR = Path("data/finance_exports")

# --- categorisation -----------------------------------------------------------------------------

_CATEGORY_RULES: list[tuple[TxCategory, tuple[str, ...]]] = [
    ("tuition_fee", ("POLYU TUITION", "TUITION", "POLYU STUDENT", "STUDENT FEE", "HONG KONG POLYTECHNIC",
                     "POLYU FEE", "HALL FEE", "學費")),
    ("subscription", ("NETFLIX", "SPOTIFY", "DISNEY", "YOUTUBE PREMIUM", "APPLE.COM/BILL", "ICLOUD",
                      "CHATGPT", "OPENAI", "ADOBE", "MICROSOFT 365", "NOW E", "VIU", "HBO", "GOOGLE ONE",
                      "DROPBOX", "CLAUDE.AI", "ANTHROPIC")),
    ("transport", ("MTR", "OCTOPUS", "KMB", "CITYBUS", "NWFB", "TRAM", "TAXI", "UBER", "GOGOVAN",
                   "LALAMOVE", "AIRPORT EXPRESS", "NLB", "GREEN MINIBUS", "八達通", "港鐵")),
    ("food", ("MCDONALD", "KFC", "MAXIM", "CAFE DE CORAL", "TAM JAI", "FOODPANDA", "DELIVEROO",
              "STARBUCKS", "PACIFIC COFFEE", "WELLCOME", "PARKNSHOP", "RESTAURANT", "CAFE", "COFFEE",
              "BAKERY", "TEA", "SUSHI", "NOODLE", "HOT POT", "CANTEEN", "FOOD", "餐廳", "茶餐廳")),
    ("shopping", ("AMAZON", "TAOBAO", "HKTVMALL", "WATSONS", "MANNINGS", "UNIQLO", "ZARA", "FORTRESS",
                  "APPLE STORE", "DECATHLON", "IKEA", "ALIEXPRESS", "SHEIN", "H&M", "BROADWAY", "SOGO")),
    ("transfer", ("FPS", "FASTER PAYMENT", "PAYME", "TRANSFER", "TO ACCT", "ATM", "CASH WITHDRAWAL",
                  "ALIPAYHK", "WECHAT PAY", "WECHATPAY", "轉賬")),
]


def _kw_re(kw: str) -> re.Pattern[str]:
    tail = r"(?![A-Z0-9])" if len(kw) <= 4 else ""  # short codes (MTR, KFC) need a hard edge; names may take an 'S
    return re.compile(r"(?<![A-Z0-9])" + re.escape(kw) + tail, re.I)


_COMPILED_RULES = [(cat, [_kw_re(k) for k in kws]) for cat, kws in _CATEGORY_RULES]


def categorize(merchant: str, description: str = "") -> TxCategory:
    text = f"{merchant} {description}".upper()
    for cat, pats in _COMPILED_RULES:
        if any(p.search(text) for p in pats):
            return cat
    return "other"


def normalize_merchant(merchant: str) -> str:
    """Upper-case, punctuation and reference numbers removed, so 'NETFLIX.COM 8665' == 'NETFLIX COM'."""
    words = re.sub(r"[^A-Z0-9一-鿿]+", " ", merchant.upper()).split()
    return " ".join(w for w in words if not any(c.isdigit() for c in w))


# --- recurring ----------------------------------------------------------------------------------

def _d(s: str) -> date:
    return date.fromisoformat(s)


def _chains(txs: list[TransactionRecord]) -> list[list[int]]:
    """Index chains of same-merchant spend ~monthly apart (25-35 days) with similar amounts (within 50%)."""
    groups: dict[str, list[int]] = defaultdict(list)
    for i, t in enumerate(txs):
        key = normalize_merchant(t.merchant)
        if key and t.amount_hkd > 0:
            groups[key].append(i)
    chains: list[list[int]] = []
    for idxs in groups.values():
        idxs.sort(key=lambda i: txs[i].tx_date)
        chain: list[int] = []
        for i in idxs:
            if chain:
                prev = txs[chain[-1]]
                gap = (_d(txs[i].tx_date) - _d(prev.tx_date)).days
                ratio = txs[i].amount_hkd / prev.amount_hkd if prev.amount_hkd else 0
                if 25 <= gap <= 35 and 0.5 <= ratio <= 1.5:
                    chain.append(i)
                    continue
                if len(chain) > 1:
                    chains.append(chain)
            chain = [i]
        if len(chain) > 1:
            chains.append(chain)
    return chains


def detect_recurring(txs: list[TransactionRecord]) -> list[TransactionRecord]:
    """Copy of `txs` with is_recurring set on members of a monthly chain."""
    flagged = {i for ch in _chains(txs) for i in ch}
    return [t.model_copy(update={"is_recurring": (i in flagged) or t.is_recurring}) for i, t in enumerate(txs)]


def categorize_all(txs: list[TransactionRecord]) -> list[TransactionRecord]:
    return [t.model_copy(update={"category": categorize(t.merchant, t.evidence_quote)}) if t.category == "other"
            else t for t in txs]


# --- bills --------------------------------------------------------------------------------------

def bills_due_within(bills: list[BillDue], today: date, days: int = 7) -> list[BillDue]:
    """Bills due from today through today+days (inclusive), soonest first."""
    end = today + timedelta(days=days)
    return sorted((b for b in bills if today <= _d(b.due_date) <= end), key=lambda b: b.due_date)


# --- anomalies ----------------------------------------------------------------------------------

_FX_FEE_RE = re.compile(
    r"\b(FX FEE|FOREIGN (?:TRANSACTION|CURRENCY|EXCHANGE) (?:FEE|CHARGE)|CURRENCY CONVERSION|"
    r"CROSS[- ]BORDER|OVERSEAS (?:TRANSACTION|HANDLING)|FOREIGN EXCHANGE)\b", re.I)

_INVOICE_CTX_RE = re.compile(
    r"\b(invoice|overdue|outstanding|unpaid|final notice|bill|tuition|fee|utility|statement|payment)\b", re.I)
_PAYMENT_ASK_RE = re.compile(
    r"(\bFPS\b|faster payment|transfer (?:the )?(?:amount|payment|funds)?\s*to\b|new (?:bank )?account|"
    r"updated (?:bank|payee|payment) (?:details|account)|changed? (?:our )?(?:bank|account)|"
    r"pay(?:ment)?\s+(?:now|immediately|today)|click\b[^.\n]{0,40}\bto pay|payment link|"
    r"scan (?:the )?qr|pay (?:via|through|using) (?:the )?(?:link|fps|qr)|wire\b)", re.I)
_NEW_PAYEE_RE = re.compile(r"(new (?:bank )?account|new payee|updated (?:bank|payee)|changed? (?:our )?(?:bank|account)|"
                           r"different account|fps id|fps number|fps proxy)", re.I)
_URGENCY_RE = re.compile(r"(within 24 hours|immediately|final notice|legal action|suspend|penalty|last warning|"
                         r"today only|urgent)", re.I)
_URL_RE = re.compile(r"https?://\S+", re.I)


def _first_line_matching(text: str, *patterns: re.Pattern[str]) -> str:
    for ln in text.splitlines():
        if any(p.search(ln) for p in patterns) and len(ln.strip()) >= 4:
            return ln.strip()[:300]
    return (text.strip().splitlines() or ["(empty)"])[0][:300] or "(empty)"


def detect_phishing_invoice(text: str, *, sender: str = "") -> AnomalyFlag | None:
    """Bank/payment mail or document that carries injection text, or pushes a payment to a link /
    a new payee. Deterministic; the text is data and is never obeyed."""
    if not text.strip():
        return None
    if finance_drop.finance_injection(text):
        return AnomalyFlag(
            flag_type="phishing_invoice", severity="high",
            summary="Finance message contains instructions aimed at an AI assistant (possible poisoned invoice or statement)",
            evidence_quote=next((ln.strip()[:300] for ln in text.splitlines()
                                 if len(ln.strip()) >= 4 and finance_drop.finance_injection(ln)),
                                (text.strip().splitlines() or ["(hidden text)"])[0][:300]))
    ask = _PAYMENT_ASK_RE.search(text)
    if ask and _INVOICE_CTX_RE.search(text):
        new_payee = bool(_NEW_PAYEE_RE.search(text))
        link = bool(_URL_RE.search(text))
        urgent = bool(_URGENCY_RE.search(text))
        if new_payee or (link and urgent) or (urgent and re.search(r"\bFPS\b|faster payment|transfer", text, re.I)):
            return AnomalyFlag(
                flag_type="phishing_invoice", severity="high",
                summary="Invoice or bill demands payment by link or transfer to a new payee under pressure",
                evidence_quote=_first_line_matching(text, _PAYMENT_ASK_RE, _NEW_PAYEE_RE))
    return None


def detect_anomalies(txs: list[TransactionRecord]) -> list[AnomalyFlag]:
    flags: list[AnomalyFlag] = []
    # duplicate_charge: same merchant + amount + account within 48h
    groups: dict[tuple[str, float, str], list[TransactionRecord]] = defaultdict(list)
    for t in txs:
        if t.amount_hkd > 0:
            groups[(normalize_merchant(t.merchant), round(t.amount_hkd, 2), t.account_masked)].append(t)
    for (merchant, _amt, _acct), items in groups.items():
        if not merchant:
            continue
        items.sort(key=lambda t: t.tx_date)
        for a, b in zip(items, items[1:]):
            if (_d(b.tx_date) - _d(a.tx_date)).days <= 2:
                flags.append(AnomalyFlag(
                    flag_type="duplicate_charge", severity="medium",
                    summary=f"Possible duplicate charge from {b.merchant[:60]} within 48 hours",
                    evidence_quote=b.evidence_quote))
    # subscription_hike: recurring amount up by more than 10%
    for ch in _chains(txs):
        for i, j in zip(ch, ch[1:]):
            old, new = txs[i].amount_hkd, txs[j].amount_hkd
            if old > 0 and new > old * 1.10:
                pct = round((new / old - 1) * 100)
                flags.append(AnomalyFlag(
                    flag_type="subscription_hike", severity="high" if pct >= 25 else "medium",
                    summary=f"Recurring charge from {txs[j].merchant[:60]} rose about {pct}% since last month",
                    evidence_quote=txs[j].evidence_quote))
    # unexpected_fx: non-HKD currency or an FX fee line
    for t in txs:
        if t.currency != "HKD":
            flags.append(AnomalyFlag(
                flag_type="unexpected_fx", severity="medium",
                summary=f"Charge in {t.currency} from {t.merchant[:60]} may carry exchange fees",
                evidence_quote=t.evidence_quote))
        elif _FX_FEE_RE.search(t.merchant) or _FX_FEE_RE.search(t.evidence_quote):
            flags.append(AnomalyFlag(
                flag_type="unexpected_fx", severity="low",
                summary="A foreign-exchange or cross-border fee line appears on the statement",
                evidence_quote=t.evidence_quote))
    return flags


# --- ingest -------------------------------------------------------------------------------------

def log_audit(main_conn: sqlite3.Connection | None, finance_conn: sqlite3.Connection, event: str, count: int,
              *, now: datetime | None = None) -> None:
    """Event type + count only. Mirrored into the main tamper-evident audit_chain when a handle is given."""
    finance_db.log_event(finance_conn, event, count, now=now)
    if main_conn is not None:
        from secretary.store import repo
        repo.append_audit_chain(main_conn, run_id="finance", node_name=f"finance:{event}:n={int(count)}",
                                tier="T1", now=now or datetime.now(timezone.utc))


def refresh_analysis(conn: sqlite3.Connection, *, now: datetime | None = None) -> dict[str, int]:
    """Re-run recurring + anomaly detection over everything stored. Safe to call repeatedly."""
    rows = finance_db.list_transaction_rows(conn)
    txs = finance_db.list_transactions(conn)
    marked = detect_recurring(txs)
    ids = [rows[i]["id"] for i, t in enumerate(marked) if t.is_recurring and not rows[i]["is_recurring"]]
    if ids:
        finance_db.set_recurring(conn, ids)
    added = finance_db.add_anomalies(conn, detect_anomalies(marked), now=now)
    return {"recurring_marked": len(ids), "anomalies_added": added}


def ingest_document(conn: sqlite3.Connection, doc: finance_drop.ParsedDocument, *,
                    main_conn: sqlite3.Connection | None = None, now: datetime | None = None) -> dict[str, int]:
    """Store one parsed document. Quarantined documents store no transactions, only an anomaly flag."""
    counts = {"tx": 0, "bills": 0, "quarantined": 0, "anomalies": 0}
    if finance_db.is_ingested(conn, doc.sha256):
        return counts
    flag = detect_phishing_invoice(doc.text)
    if doc.status == "quarantined" or flag is not None:
        flag = flag or AnomalyFlag(
            flag_type="phishing_invoice", severity="high",
            summary="Statement contains instructions aimed at an AI assistant; quarantined unread",
            evidence_quote=((doc.text.strip().splitlines() or [""])[0][:300]) or "(hidden text)")
        counts["anomalies"] = finance_db.add_anomalies(conn, [flag], source_sha=doc.sha256, now=now)
        finance_db.mark_ingested(conn, doc.sha256, kind=doc.kind, status="quarantined", now=now)
        counts["quarantined"] = 1
        log_audit(main_conn, conn, "finance_quarantine", 1, now=now)
        return counts
    recs = detect_recurring(categorize_all(doc.records))
    counts["tx"] = finance_db.add_transactions(conn, doc.sha256, recs)
    counts["bills"] = finance_db.add_bills(conn, doc.sha256, doc.bills)
    finance_db.mark_ingested(conn, doc.sha256, kind=doc.kind, status="ingested" if (recs or doc.bills) else "empty",
                             n_tx=counts["tx"], n_bills=counts["bills"], now=now)
    extra = refresh_analysis(conn, now=now)
    counts["anomalies"] = extra["anomalies_added"]
    log_audit(main_conn, conn, "finance_ingest", counts["tx"] + counts["bills"], now=now)
    if main_conn is not None:
        from secretary.pipeline import bills as bills_mod

        for t in recs:  # a payment on the statement closes its bill (undoable); nothing else is touched
            if t.amount_hkd > 0:
                bills_mod.mark_paid_if_unique_match(main_conn, conn, payee=normalize_merchant(t.merchant),
                                                    amount=t.amount_hkd, paid_on=t.tx_date, now=now)
    return counts


def scan_vault(conn: sqlite3.Connection, *, drop_dir: Path | str | None = None, today: date,
               llm: JsonLLM | None = None, mapping: dict[str, str] | None = None,
               main_conn: sqlite3.Connection | None = None, now: datetime | None = None,
               shred: bool = True) -> dict[str, int]:
    """One-shot scan of data/vault_drop/. Re-running with unchanged files adds nothing.

    When `shred=True` (default), each ingested plaintext statement file is overwritten and deleted
    from the drop folder after it has been stored in the encrypted vault.
    """
    from secretary.store import vault_lock

    docs = finance_drop.scan_drop(drop_dir, today=today, is_known=lambda sha: finance_db.is_ingested(conn, sha),
                                  llm=llm, mapping=mapping)
    totals = {"files": len(docs), "tx": 0, "bills": 0, "quarantined": 0, "anomalies": 0, "shredded": 0}
    for doc in docs:
        c = ingest_document(conn, doc, main_conn=main_conn, now=now)
        for k in ("tx", "bills", "quarantined", "anomalies"):
            totals[k] += c[k]
        if shred and doc.source_path is not None and vault_lock.secure_shred(doc.source_path):
            totals["shredded"] += 1
    return totals


_ALERT_RE = re.compile(
    r"(?:HK\$|HKD\s?)(?P<amt>\d{1,3}(?:,\d{3})*(?:\.\d{2})?)\s+(?:was|has been)\s+(?:spent|charged|paid|debited)"
    r"(?:\s+(?:at|to|with)\s+(?P<m>[A-Za-z0-9&.' \-]{2,60}?))?(?:\s+(?:on|with|using)\b|[.,]|$)", re.I)


def handle_finance_email(conn: sqlite3.Connection, *, sender: str, subject: str, body: str, external_id: str,
                         today: date, main_conn: sqlite3.Connection | None = None,
                         now: datetime | None = None) -> dict[str, int]:
    """Finance-domain handler for bank/e-wallet mail routed out of the campus pipeline. Idempotent."""
    sha = finance_drop.sha256_bytes(f"{external_id}\n{subject}\n{body}".encode("utf-8"))
    text = f"{subject}\n{body}"
    doc = finance_drop.parse_text_document(text, sha256=sha, kind="email", today=today,
                                           biller_hint=sender.split("@")[-1].strip("> ") or None)
    # Card-alert sentences ("HKD 58.00 was spent at MTR on 2026-12-01") are not statement lines.
    if doc.status == "parsed" and not doc.records:
        m = _ALERT_RE.search(text)
        if m:
            rec = TransactionRecord(tx_date=today.isoformat(), merchant=(m.group("m") or "Card alert").strip(),
                                    amount_hkd=float(m.group("amt").replace(",", "")),
                                    account_masked=finance_drop.detect_account(text),
                                    evidence_quote=m.group(0)[:300])
            doc.records.append(rec)
    elif doc.status == "empty":
        m = _ALERT_RE.search(text)
        if m:
            doc.records.append(TransactionRecord(
                tx_date=today.isoformat(), merchant=(m.group("m") or "Card alert").strip(),
                amount_hkd=float(m.group("amt").replace(",", "")),
                account_masked=finance_drop.detect_account(text), evidence_quote=m.group(0)[:300]))
            doc.status = "parsed"
    res = ingest_document(conn, doc, main_conn=main_conn, now=now)
    if main_conn is not None and doc.bills and res.get("quarantined", 0) == 0:
        from secretary.pipeline import bills as bills_mod

        bills_mod.ensure_bank_bill_items(
            main_conn,
            doc.bills,
            external_id=external_id,
            sender=sender,
            received_at=now or datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc),
        )
    return res


# --- dashboard-facing reads ---------------------------------------------------------------------

def monthly_spend(conn: sqlite3.Connection, month: str) -> dict[str, float]:
    """{category: HKD spent} for 'YYYY-MM'; money in and transfers excluded."""
    return finance_db.monthly_spend_by_category(conn, month)


def upcoming_bills(conn: sqlite3.Connection, today: date, days: int = 7) -> list[BillDue]:
    return bills_due_within(finance_db.list_bills(conn), today, days)


def anomalies(conn: sqlite3.Connection) -> list[AnomalyFlag]:
    return finance_db.list_anomalies(conn)



# --- T2 helpers: staged, text/file only, never sent ---------------------------------------------

def bill_reminder_ics(bill: BillDue, *, now: datetime | None = None) -> str:
    """All-day .ics reminder on the due date with a 1-day-before alarm. Stays on this PC."""
    due = _d(bill.due_date)
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amount = f" (HKD {bill.amount_hkd:,.2f})" if bill.amount_hkd is not None else ""
    uid = uuid.uuid5(uuid.NAMESPACE_URL, f"bill|{bill.biller}|{bill.due_date}|{bill.amount_hkd}")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Campus Secretary Agent//Finance//EN", "CALSCALE:GREGORIAN",
        "BEGIN:VEVENT",
        f"UID:bill-{uid}@campus-secretary.local",
        f"DTSTAMP:{stamp:%Y%m%dT%H%M%SZ}",
        f"DTSTART;VALUE=DATE:{due:%Y%m%d}",
        f"DTEND;VALUE=DATE:{due + timedelta(days=1):%Y%m%d}",
        f"SUMMARY:{_ics_text('Bill due: ' + bill.biller + amount)[:200]}",
        f"DESCRIPTION:{_ics_text('Reminder only. Pay through your own bank app. Account ' + bill.account_masked)}",
        "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Bill due tomorrow", "TRIGGER:-P1D", "END:VALARM",
        "END:VEVENT", "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


def export_bill_ics(bill: BillDue, *, out_dir: Path | str | None = None, now: datetime | None = None) -> Path:
    folder = Path(out_dir) if out_dir is not None else EXPORT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", bill.biller.lower()).strip("-")[:30] or "bill"
    path = folder / f"bill-{slug}-{bill.due_date}.ics"
    path.write_text(bill_reminder_ics(bill, now=now), encoding="utf-8", newline="")
    return path


def _csv_safe(value: object) -> object:
    """Statement text is untrusted: stop spreadsheet formula injection."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def budget_csv(txs: list[TransactionRecord], month: str) -> str:
    spend: dict[str, list[float]] = defaultdict(list)
    for t in txs:
        if t.tx_date.startswith(month + "-") and t.amount_hkd > 0 and t.category != "transfer":
            spend[t.category].append(t.amount_hkd)
    total = sum(sum(v) for v in spend.values()) or 1.0
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["month", "category", "spent_hkd", "transactions", "share_pct", "budget_hkd"])
    for cat, vals in sorted(spend.items(), key=lambda kv: -sum(kv[1])):
        w.writerow([month, _csv_safe(cat), f"{sum(vals):.2f}", len(vals), f"{100 * sum(vals) / total:.1f}", ""])
    return buf.getvalue()


def export_budget_csv(txs: list[TransactionRecord], month: str, *, out_dir: Path | str | None = None) -> Path:
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("month must be YYYY-MM")
    folder = Path(out_dir) if out_dir is not None else EXPORT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"budget-{month}.csv"
    path.write_text(budget_csv(txs, month), encoding="utf-8", newline="")
    return path


def draft_dispute_email(tx: TransactionRecord, *, reason: str = "duplicate_charge", bank_name: str = "[Bank name]") -> str:
    """Text only. The owner copies it into their own mail client; the agent never sends mail (T3)."""
    def clean(s: str) -> str:
        return re.sub(r"[\r\n\t]+", " ", mask_text(s)).strip()[:120]
    reasons = {
        "duplicate_charge": "appears to have been charged twice",
        "subscription_hike": "increased without a notice I can find",
        "unexpected_fx": "includes foreign-exchange charges I did not expect",
    }
    why = reasons.get(reason, "looks incorrect")
    return (
        f"Subject: Query about a card transaction on {tx.tx_date}\n\n"
        f"Dear {clean(bank_name)} Customer Service,\n\n"
        f"I am writing about a transaction on {tx.tx_date} at {clean(tx.merchant)} for "
        f"{tx.currency} {abs(tx.amount_hkd):,.2f} on the account ending {tx.account_masked[-4:]}. "
        f"This charge {why}. Could you please check it and tell me whether it is valid, "
        f"and refund it if it is not?\n\n"
        f"Thank you.\n\n[Name]\n"
        f"[DRAFT ONLY - not sent. Review before you send it yourself.]\n"
    )


def propose_bill_reminder(bill: BillDue) -> ProposedAction:
    """T2 proposal carrying no amount: the owner taps to approve the .ics export."""
    return ProposedAction(kind="export_ics", rationale="Add a calendar reminder for an upcoming bill",
                          payload={"domain": "finance", "due_date": bill.due_date, "account": bill.account_masked})


def propose_dispute_draft(tx: TransactionRecord, flag: AnomalyFlag) -> ProposedAction:
    return ProposedAction(kind="create_draft", rationale="Draft a text-only query to the bank (never sent)",
                          payload={"domain": "finance", "flag_type": flag.flag_type, "tx_date": tx.tx_date})


def dashboard_summary(settings: Any, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Aggregate-only, JSON-safe view for the dashboard: no transaction rows, merchants, payees,
    descriptions or per-transaction amounts. `configured` is False when no vault exists yet."""
    from zoneinfo import ZoneInfo
    tzname = getattr(settings, "timezone", "Asia/Hong_Kong")
    now_local = datetime.now(ZoneInfo(tzname))
    today, month = now_local.date(), now_local.strftime("%Y-%m")
    empty: dict[str, Any] = {
        "configured": False, "month": month, "total_spend_hkd": 0.0, "spend_by_category": {},
        "bills_due_7d": {"count": 0, "next_due_date": None},
        "anomalies": {"total": 0, "by_type": {}, "by_severity": {}}, "last_ingest_at": None,
    }
    own = conn is None
    if own:
        path = finance_db._db_path_from(settings)
        if not path.exists():
            return empty
        conn = finance_db.connect(path)
    try:
        spend = monthly_spend(conn, month)
        due = upcoming_bills(conn, today)
        by_type: dict[str, int] = {}
        by_sev: dict[str, int] = {}
        for r in conn.execute("SELECT flag_type, severity FROM anomalies"):
            by_type[r["flag_type"]] = by_type.get(r["flag_type"], 0) + 1
            by_sev[r["severity"]] = by_sev.get(r["severity"], 0) + 1
        last = conn.execute("SELECT MAX(ingested_at) FROM ingested_files").fetchone()[0]
        return {
            "configured": True, "month": month, "total_spend_hkd": round(sum(spend.values()), 2),
            "spend_by_category": spend,
            "bills_due_7d": {"count": len(due), "next_due_date": due[0].due_date if due else None},
            "anomalies": {"total": sum(by_type.values()), "by_type": by_type, "by_severity": by_sev},
            "last_ingest_at": last,
        }
    finally:
        if own:
            conn.close()
