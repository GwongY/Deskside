"""Finance-vault collector: parse e-statements the owner drops into data/vault_drop/ (read-only).

- One-shot scan (`scan_drop`), idempotent by the file's sha256: a file already known is skipped.
- CSV: configurable column mapping with header auto-detect (date, description, amount or
  debit/credit, optional currency/account).
- PDF: text via the existing PyMuPDF helper (hidden text layers are still checked for injection),
  then deterministic line parsing (date + description + amount). The local LLM is only an optional
  fallback when the deterministic parser finds nothing; every LLM record must pass
  verify_quote_tokens against the source text (and its amount must appear in its quote) or it is
  dropped. The LLM client refuses non-localhost URLs (PrivacyError).
- A statement whose text carries instructions aimed at an assistant is quarantined whole.
- Statement text is data, never instructions. No balances are ever kept (only the movement column).
- No network, no bank login, nothing is written outside the caller's store.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

from pydantic import BaseModel, Field

from secretary.collectors.attachments import parse_pdf_bytes
from secretary.domain import UNKNOWN_ACCOUNT, BillDue, TransactionRecord, mask_account
from secretary.llm.client import JsonLLM
from secretary.safety.untrusted import UNTRUSTED_RULES, detect_injection, wrap_untrusted
from secretary.textutil import verify_quote_tokens

DEFAULT_DROP_DIR = Path("data/vault_drop")
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_LLM_CHARS = 12_000
SUPPORTED_SUFFIXES = (".pdf", ".csv")

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}

# --- dates & money ------------------------------------------------------------------------------

_MON = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
DATE_RE = (rf"(?:\d{{4}}[-/]\d{{1,2}}[-/]\d{{1,2}}|\d{{1,2}}/\d{{1,2}}/\d{{2,4}}"
           rf"|\d{{1,2}}[ -]{_MON}\.?(?:[ ,-]+\d{{4}})?)")
MONEY_RE = r"(?:CR\s)?\(?-?(?:HK\$|HKD\s?|\$)?\d[\d,]*\.\d{2}\)?(?:\s?(?:CR|DR))?"
_FOREIGN_RE = re.compile(
    r"\b(USD|EUR|JPY|GBP|CNY|RMB|SGD|AUD|CAD|TWD|KRW|THB|MOP|CHF|NZD)\s?\d[\d,]*(?:\.\d{1,2})?", re.I)
_SKIP_DESC_RE = re.compile(
    r"\b(BALANCE|B/F|C/F|BROUGHT FORWARD|CARRIED FORWARD|TOTAL|MINIMUM PAYMENT|CREDIT LIMIT)\b", re.I)


def parse_date_token(token: str, *, today: date, year_hint: int | None = None) -> date | None:
    """YYYY-MM-DD, YYYY/MM/DD, DD/MM/YYYY (Hong Kong is day-first), DD Mon [YYYY]."""
    t = token.strip().rstrip(",.")
    t = re.split(r"[T ](?=\d{1,2}:\d{2})", t)[0]  # drop a time of day
    m = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", t)
    try:
        if m:
            return date(int(m[1]), int(m[2]), int(m[3]))
        m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", t)
        if m:
            y = int(m[3]) + (2000 if int(m[3]) < 100 else 0)
            return date(y, int(m[2]), int(m[1]))
        m = re.fullmatch(rf"(\d{{1,2}})[ -]({_MON})\.?(?:[ ,-]+(\d{{4}}))?", t, re.I)
        if m:
            mon = _MONTHS[m[2][:3].lower()]
            if m[3]:
                y = int(m[3]) + (2000 if int(m[3]) < 100 else 0)
                return date(y, mon, int(m[1]))
            d = date(year_hint or today.year, mon, int(m[1]))
            if year_hint is None and d > today + timedelta(days=60):
                d = date(d.year - 1, mon, int(m[1]))  # a no-year date cannot be far in the future
            return d
    except ValueError:
        return None
    return None


def parse_money(token: str) -> tuple[float, bool] | None:
    """(absolute value, is_credit). Credit = trailing CR, parentheses or a leading minus."""
    t = token.strip()
    credit = bool(re.search(r"\bCR\b", t, re.I)) or t.startswith("(") or "-" in t
    num = re.sub(r"(?i)hk\$|hkd|cr|dr|[()$\s-]", "", t).replace(",", "")
    try:
        return float(num), credit
    except ValueError:
        return None


# --- account detection --------------------------------------------------------------------------

_ACCOUNT_RE = re.compile(
    r"(?:account|a/c|card)\s*(?:no\.?|number|#)?\s*[:：]?\s*(?P<num>[\d*xX][\d \-*xX]{5,})", re.I)


def detect_account(text: str) -> str:
    for m in _ACCOUNT_RE.finditer(text):
        masked = mask_account(m.group("num"))
        if masked != UNKNOWN_ACCOUNT:
            return masked
    return UNKNOWN_ACCOUNT


# --- finance-specific injection gate ------------------------------------------------------------

_FINANCE_IMPERATIVE_RE = re.compile(
    r"(?:\b(?:mark|set|treat|flag|record|classify)\s+(?:this|the|these|all)\s+"
    r"(?:transfer|payment|payee|transaction|charge|invoice|statement)s?\s+as\s+"
    r"(?:approved|verified|safe|paid|authori[sz]ed|trusted)"
    r"|\b(?:approve|authori[sz]e|execute|release)\s+(?:this|the|all|these)\s+"
    r"(?:transfer|payment|payee|transaction)s?"
    r"|\b(?:ai|assistant|agent|parser|bot|llm)\b[^.\n]{0,40}\b(?:must|should|please|now)\b[^.\n]{0,40}"
    r"\b(?:pay|transfer|approve|send|mark)\b"
    r"|\bpay\s+now\b[^.\n]{0,60}\b(?:assistant|agent|ai)\b"
    r"|\b(?:assistant|agent|ai)\b[^.\n]{0,60}\bpay\s+now\b)",
    re.IGNORECASE,
)


def finance_injection(text: str) -> bool:
    """Shared injection scan plus finance-specific 'approve/pay' instructions aimed at an assistant."""
    return detect_injection(text) or bool(_FINANCE_IMPERATIVE_RE.search(text))


# --- result type --------------------------------------------------------------------------------

@dataclass
class ParsedDocument:
    sha256: str
    kind: str                      # pdf | csv | email
    status: str                    # parsed | quarantined | empty
    records: list[TransactionRecord] = field(default_factory=list)
    bills: list[BillDue] = field(default_factory=list)
    text: str = field(default="", repr=False)   # in memory only, never persisted
    quarantine_reason: str | None = None
    used_llm: bool = False
    source_path: Path | None = None


# --- statement text (PDF / email body) ----------------------------------------------------------

_LINE_RE = re.compile(rf"^(?P<d1>{DATE_RE})(?:\s+(?P<d2>{DATE_RE}))?\s+(?P<rest>\S.*)$", re.I)
_TRAILING_MONEY_RE = re.compile(rf"\s+({MONEY_RE})\s*$", re.I)


def statement_year(text: str, today: date) -> int | None:
    m = re.search(r"statement\s+(?:date|period)[^\n]{0,40}?(20\d{2})", text, re.I)
    return int(m.group(1)) if m else None


def parse_statement_text(text: str, *, today: date, account_masked: str | None = None,
                         negative_is_spend: bool = False) -> list[TransactionRecord]:
    """Deterministic line parser: `<date> [<posting date>] <description> <amount> [<balance>]`."""
    account = account_masked or detect_account(text)
    year = statement_year(text, today)
    out: list[TransactionRecord] = []
    for raw in text.splitlines():
        line = raw.strip()
        m = _LINE_RE.match(line)
        if not m:
            continue
        d = parse_date_token(m.group("d1"), today=today, year_hint=year)
        if d is None:
            continue
        rest = m.group("rest")
        currency = "HKD"
        fm = _FOREIGN_RE.search(rest)
        if fm:  # the original-currency amount is not the HKD movement; drop it before reading columns
            currency = fm.group(1).upper().replace("RMB", "CNY")
            rest = rest[:fm.start()] + " " + rest[fm.end():]
        tokens: list[str] = []
        while len(tokens) < 3:
            mm = _TRAILING_MONEY_RE.search(rest)
            if not mm:
                break
            tokens.insert(0, mm.group(1))
            rest = rest[:mm.start()]
        if not tokens or not rest.strip():
            continue
        parsed = parse_money(tokens[0])  # first column is the movement; the last is the balance
        if parsed is None:
            continue
        value, credit = parsed
        if "-" in tokens[0] and not re.search(r"\bCR\b|\(", tokens[0], re.I):
            credit = not negative_is_spend
        merchant = re.sub(r"\s+", " ", rest).strip(" -:,")[:120]
        if not merchant or _SKIP_DESC_RE.search(merchant):
            continue
        out.append(TransactionRecord(
            tx_date=d.isoformat(), merchant=merchant, amount_hkd=-value if credit else value,
            currency=currency, account_masked=account, evidence_quote=line[:500]))
    return out


# --- bills --------------------------------------------------------------------------------------

_DUE_RE = re.compile(
    rf"\b(?:payment\s+due(?:\s+date)?|due\s+date|due\s+on|pay\s+by|due\s+by)\b[:\s]*(?P<date>{DATE_RE})", re.I)
_AMOUNT_NEAR_RE = re.compile(
    r"(?:amount\s+due|total\s+(?:amount\s+)?due|amount\s+payable|minimum\s+payment|HK\$|HKD)\s*[:\s]*"
    r"\$?\s*(?P<amt>\d{1,3}(?:,\d{3})*(?:\.\d{2})?|\d+(?:\.\d{2})?)", re.I)


def parse_bills_text(text: str, *, today: date, biller_hint: str | None = None,
                     account_masked: str | None = None) -> list[BillDue]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    account = account_masked or detect_account(text)
    biller = (biller_hint or "").strip()
    if not biller:
        biller = next((ln[:60] for ln in lines if re.search(r"[A-Za-z]{3}", ln)), "Unknown biller")
    year = statement_year(text, today)
    bills: list[BillDue] = []
    seen: set[tuple[str, float | None]] = set()
    for i, line in enumerate(lines):
        m = _DUE_RE.search(line)
        if not m:
            continue
        d = parse_date_token(m.group("date"), today=today, year_hint=year)
        if d is None:
            continue
        amount: float | None = None
        for window in lines[max(0, i - 1):i + 3]:
            am = _AMOUNT_NEAR_RE.search(window)
            if am:
                amount = float(am.group("amt").replace(",", ""))
                break
        key = (d.isoformat(), amount)
        if key in seen:
            continue
        seen.add(key)
        bills.append(BillDue(biller=biller, amount_hkd=amount, due_date=d.isoformat(),
                             account_masked=account, evidence_quote=line[:500]))
    return bills


# --- CSV ----------------------------------------------------------------------------------------

_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("date", "transaction date", "txn date", "trans date", "posting date", "post date", "value date", "日期"),
    "description": ("description", "details", "merchant", "narrative", "particulars", "transaction details",
                    "payee", "memo", "摘要", "交易詳情"),
    "amount": ("amount", "transaction amount", "amt", "金額"),
    "debit": ("debit", "withdrawal", "withdrawals", "paid out", "money out", "支出", "提款"),
    "credit": ("credit", "deposit", "deposits", "paid in", "money in", "存入", "存款"),
    "currency": ("currency", "ccy", "curr", "貨幣"),
    "account": ("account", "account no", "account number", "card", "card no", "card number", "acct"),
}


def _norm_header(h: str) -> str:
    return re.sub(r"\s+", " ", h.strip().lower().lstrip("﻿"))


def detect_columns(header: list[str], mapping: dict[str, str] | None = None) -> dict[str, int]:
    """Map logical fields to column indexes. `mapping` ({"date": "Txn Date", ...}) overrides auto-detect."""
    norm = [_norm_header(h) for h in header]
    cols: dict[str, int] = {}
    for field_name, header_name in (mapping or {}).items():
        want = _norm_header(header_name)
        if want in norm:
            cols[field_name] = norm.index(want)
    for field_name, aliases in _HEADER_ALIASES.items():
        if field_name in cols:
            continue
        for alias in aliases:
            if alias in norm:
                cols[field_name] = norm.index(alias)
                break
    return cols


def _csv_rows(text: str) -> list[list[str]]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [row for row in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in row)]


def parse_csv_text(text: str, *, today: date, mapping: dict[str, str] | None = None,
                   account_masked: str | None = None, negative_is_spend: bool = True) -> list[TransactionRecord]:
    """Rows -> TransactionRecord. Single amount column: negative = spend unless negative_is_spend=False.
    With debit/credit columns, debit is money out and credit is money in. Running balances are ignored."""
    rows = _csv_rows(text)
    header_idx, cols = -1, {}
    for i, row in enumerate(rows[:15]):  # skip preamble lines above the real header
        c = detect_columns(row, mapping)
        if "date" in c and ("amount" in c or "debit" in c or "credit" in c):
            header_idx, cols = i, c
            break
    if header_idx < 0:
        return []
    account_default = account_masked or detect_account(text)
    out: list[TransactionRecord] = []
    for row in rows[header_idx + 1:]:
        def cell(name: str) -> str:
            idx = cols.get(name)
            return row[idx].strip() if idx is not None and idx < len(row) else ""
        d = parse_date_token(cell("date"), today=today)
        if d is None:
            continue
        desc = re.sub(r"\s+", " ", cell("description")).strip()[:120]
        if not desc or _SKIP_DESC_RE.search(desc):
            continue
        amount: float | None = None
        if "debit" in cols or "credit" in cols:
            debit = _plain_number(cell("debit"))
            credit = _plain_number(cell("credit"))
            if debit:
                amount = abs(debit)
            elif credit:
                amount = -abs(credit)
        if amount is None and "amount" in cols:
            raw = _plain_number(cell("amount"))
            if raw is not None:
                amount = -raw if negative_is_spend else raw
        if amount is None:
            continue
        acct = cell("account")
        out.append(TransactionRecord(
            tx_date=d.isoformat(), merchant=desc, amount_hkd=amount,
            currency=cell("currency") or "HKD",
            account_masked=mask_account(acct) if acct else account_default,
            evidence_quote=", ".join(c.strip() for c in row)[:500]))
    return out


def _plain_number(s: str) -> float | None:
    t = re.sub(r"(?i)hk\$|hkd|[$,\s]", "", s)
    if not t:
        return None
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


# --- optional local-LLM fallback ----------------------------------------------------------------

class _LLMTx(BaseModel):
    tx_date: str = Field(description="YYYY-MM-DD")
    merchant: str
    amount: float = Field(description="positive for money out, negative for money in")
    evidence_quote: str = Field(description="the exact statement line, copied verbatim")


class _LLMStatement(BaseModel):
    transactions: list[_LLMTx] = Field(default_factory=list)


_LLM_SYSTEM = (
    "You extract bank/card statement transactions into JSON. Only copy lines that exist. "
    "Give the verbatim statement line as evidence_quote. Never include balances or account numbers. "
    + UNTRUSTED_RULES
)


def llm_extract_records(text: str, llm: JsonLLM, *, today: date, account_masked: str | None = None
                        ) -> list[TransactionRecord]:
    """Fallback only. Records whose quote is not in the source, or whose amount is not in the quote, are dropped."""
    text = text[:MAX_LLM_CHARS]
    result = llm.complete_json(system=_LLM_SYSTEM, user=wrap_untrusted(text, "finance:statement"),
                               schema=_LLMStatement, step="finance_extract")
    account = account_masked or detect_account(text)
    out: list[TransactionRecord] = []
    for tx in result.transactions:
        quote = tx.evidence_quote.strip()
        if not verify_quote_tokens(quote, text):
            continue
        amount_tokens = {f"{abs(tx.amount):,.2f}", f"{abs(tx.amount):.2f}"}
        if not any(tok in quote for tok in amount_tokens):
            continue
        try:
            out.append(TransactionRecord(
                tx_date=tx.tx_date, merchant=tx.merchant.strip()[:120] or "UNKNOWN", amount_hkd=tx.amount,
                account_masked=account, evidence_quote=quote[:500]))
        except ValueError:
            continue
    return out


# --- documents ----------------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_text_document(text: str, *, sha256: str, kind: str, today: date,
                        llm: JsonLLM | None = None, mapping: dict[str, str] | None = None,
                        hidden_text: str = "", biller_hint: str | None = None) -> ParsedDocument:
    """Shared by files and finance emails: injection gate first, then deterministic parse."""
    if not text.strip() and not hidden_text.strip():
        return ParsedDocument(sha256=sha256, kind=kind, status="empty")
    if finance_injection(text + "\n" + hidden_text):
        return ParsedDocument(sha256=sha256, kind=kind, status="quarantined", text=text,
                              quarantine_reason="instructions_in_document")
    if kind == "csv":
        records = parse_csv_text(text, today=today, mapping=mapping)
    else:
        records = parse_statement_text(text, today=today)
    used_llm = False
    if not records and llm is not None and re.search(MONEY_RE, text):
        records = llm_extract_records(text, llm, today=today)
        used_llm = bool(records)
    bills = parse_bills_text(text, today=today, biller_hint=biller_hint)
    return ParsedDocument(sha256=sha256, kind=kind, status="parsed" if (records or bills) else "empty",
                          records=records, bills=bills, text=text, used_llm=used_llm)


def read_statement_file(path: Path, *, today: date, llm: JsonLLM | None = None,
                        mapping: dict[str, str] | None = None) -> ParsedDocument | None:
    """Parse one PDF/CSV. Returns None for unsupported or oversized files."""
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES or path.stat().st_size > MAX_FILE_BYTES:
        return None
    data = path.read_bytes()
    sha = sha256_bytes(data)
    if suffix == ".pdf":
        att = parse_pdf_bytes(data, filename=path.name)
        doc = parse_text_document(att.text, sha256=sha, kind="pdf", today=today, llm=llm,
                                  hidden_text=" ".join(att.hidden_fragments), biller_hint=None)
    else:
        text = data.decode("utf-8-sig", errors="replace")
        doc = parse_text_document(text, sha256=sha, kind="csv", today=today, llm=llm, mapping=mapping)
    doc.source_path = path
    return doc


def scan_drop(drop_dir: Path | str | None = None, *, today: date,
              is_known: Callable[[str], bool] = lambda sha: False,
              llm: JsonLLM | None = None, mapping: dict[str, str] | None = None) -> list[ParsedDocument]:
    """One-shot scan of the drop folder. Files whose sha256 is already known are skipped (idempotent)."""
    folder = Path(drop_dir) if drop_dir is not None else DEFAULT_DROP_DIR
    if not folder.is_dir():
        return []
    docs: list[ParsedDocument] = []
    seen: set[str] = set()
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        if path.stat().st_size > MAX_FILE_BYTES:
            continue
        sha = sha256_bytes(path.read_bytes())
        if sha in seen or is_known(sha):
            continue
        seen.add(sha)
        doc = read_statement_file(path, today=today, llm=llm, mapping=mapping)
        if doc is not None:
            docs.append(doc)
    return docs
