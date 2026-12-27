"""Plain data passed between collectors, pipeline and store."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

ItemType = Literal[
    "academic_deadline",
    "admin_action",
    "schedule_change",
    "optional_event",
    "opportunity",
]

LifeKind = Literal["none", "bill", "renewal", "appointment", "pickup"]

COURSE_CODE_RE = re.compile(r"^[A-Z]{2,5}\d{3,4}[A-Z]?$")


def normalize_course_code(value: str | None) -> str | None:
    """Normalize a course code (e.g. ' comp 2011 ') to uppercase or return None if invalid."""
    if not value:
        return None
    cleaned = re.sub(r"\s+", "", value).strip().upper()
    if COURSE_CODE_RE.fullmatch(cleaned):
        return cleaned
    return None


@dataclass(frozen=True)
class Opportunity:
    name: str
    organiser: str | None = None
    official_url: str | None = None
    deadline: datetime | None = None
    deadline_time_known: bool = False
    eligibility: list[str] = field(default_factory=list)
    deliverables: list[str] = field(default_factory=list)
    prizes: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    missing_items: list[str] = field(default_factory=list)
    fit_score: float | None = None
    fit_reason: str | None = None
    status: str = "new"  # new | interested | registered | submitted | result | dropped
    id: int | None = None
    item_id: int | None = None


@dataclass(frozen=True)
class ItemRow:
    """One extracted fact, ready to store. due_at must be timezone-aware.

    `bill_payee`, `bill_amount` and `bill_currency` are transient fields for the finance vault
    and are never stored in the `item` table.
    """

    type: str  # deadline | event | mark | announcement | opportunity | noise
    title: str
    evidence_quote: str
    course: str | None = None
    due_at: datetime | None = None
    time_known: bool = True
    weight: str | None = None
    confidence: float = 1.0
    suspicious: bool = False
    item_type: ItemType = "academic_deadline"
    is_mandatory: bool = True
    due_date: str | None = None
    due_time: str | None = None
    life_kind: LifeKind = "none"
    bill_payee: str | None = None
    bill_amount: float | None = None
    bill_currency: str | None = None


@dataclass(frozen=True)
class RunLogEntry:
    started: datetime
    finished: datetime
    step: str
    model: str | None
    ms: int
    tokens_in: int | None = None
    tokens_out: int | None = None
    error: str | None = None


# --- Phase 7: read-only finance vault (local-only, high sensitivity) ----------------------------
# Nothing in these models may ever hold a full account/card number: every free-text field is
# masked on construction and account_masked must look like ****1234.
from datetime import date as _date  # noqa: E402

from pydantic import BaseModel, ConfigDict, Field, field_validator  # noqa: E402

TxCategory = Literal["tuition_fee", "food", "transport", "subscription", "shopping", "transfer", "other"]

ACCOUNT_MASK_RE = re.compile(r"^\*{4}\d{4}$")
UNKNOWN_ACCOUNT = "****0000"

# ISO / d-m-y dates are consumed first so they are never mistaken for long digit runs.
_MASK_TOKEN_RE = re.compile(
    r"(?P<date>\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[ -]\d{1,2}[ -]\d{4}\b)"
    r"|(?P<num>(?<![\d.,])\d(?:[ -]?\d){6,}\d(?!\d|[.,]\d))"
)
_LONG_RUN_RE = re.compile(r"(?<![\d.,])\d{8,}(?!\d|[.,]\d)")


def mask_account(value: object) -> str:
    """Turn any card/account number (8-19 digits, spaces/dashes allowed) into ****last4."""
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) < 4:
        return UNKNOWN_ACCOUNT
    return "****" + digits[-4:]


def mask_text(text: str) -> str:
    """Replace every 8+ digit run (card, account, phone-like) in free text with ****last4."""
    def _sub(m: re.Match[str]) -> str:
        if m.group("date"):
            return m.group("date")
        digits = re.sub(r"\D", "", m.group("num"))
        return mask_account(digits) if len(digits) >= 8 else m.group("num")
    return _MASK_TOKEN_RE.sub(_sub, text)


def _masked_text_field(value: object) -> str:
    text = mask_text(str(value))
    if _LONG_RUN_RE.search(text):  # defence in depth: should be unreachable after masking
        raise ValueError("long digit run survived masking")
    return text


class TransactionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tx_date: str
    merchant: str = Field(min_length=1, max_length=120)
    amount_hkd: float  # positive = money out (spend), negative = money in (refund / credit)
    currency: str = "HKD"
    category: TxCategory = "other"
    account_masked: str = UNKNOWN_ACCOUNT
    is_recurring: bool = False
    evidence_quote: str = Field(min_length=1, max_length=500)

    @field_validator("tx_date")
    @classmethod
    def _iso_date(cls, v: str) -> str:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            raise ValueError("tx_date must be YYYY-MM-DD")
        _date.fromisoformat(v)
        return v

    @field_validator("merchant", "evidence_quote", mode="before")
    @classmethod
    def _mask_free_text(cls, v: object) -> str:
        return _masked_text_field(v)

    @field_validator("currency", mode="before")
    @classmethod
    def _currency(cls, v: object) -> str:
        c = str(v or "HKD").strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", c):
            raise ValueError("currency must be a 3-letter code")
        return c

    @field_validator("account_masked", mode="before")
    @classmethod
    def _account(cls, v: object) -> str:
        s = str(v or "")
        if ACCOUNT_MASK_RE.fullmatch(s):
            return s
        return mask_account(s)


class BillDue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    biller: str = Field(min_length=1, max_length=120)
    amount_hkd: float | None = None
    due_date: str
    account_masked: str = UNKNOWN_ACCOUNT
    evidence_quote: str = Field(min_length=1, max_length=500)

    @field_validator("due_date")
    @classmethod
    def _iso_date(cls, v: str) -> str:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            raise ValueError("due_date must be YYYY-MM-DD")
        _date.fromisoformat(v)
        return v

    @field_validator("biller", "evidence_quote", mode="before")
    @classmethod
    def _mask_free_text(cls, v: object) -> str:
        return _masked_text_field(v)

    @field_validator("account_masked", mode="before")
    @classmethod
    def _account(cls, v: object) -> str:
        s = str(v or "")
        return s if ACCOUNT_MASK_RE.fullmatch(s) else mask_account(s)


class AnomalyFlag(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flag_type: Literal["duplicate_charge", "subscription_hike", "unexpected_fx", "phishing_invoice"]
    severity: Literal["low", "medium", "high"]
    summary: str = Field(min_length=1, max_length=300)
    evidence_quote: str = Field(min_length=1, max_length=500)

    @field_validator("summary", "evidence_quote", mode="before")
    @classmethod
    def _mask_free_text(cls, v: object) -> str:
        return _masked_text_field(v)
