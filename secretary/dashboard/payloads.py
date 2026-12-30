"""The JSON bodies the dashboard accepts (strict: unknown fields are refused)."""
from __future__ import annotations

from datetime import date

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from secretary.store import repo, vault_lock

class PassphraseSetupPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    passphrase: str = Field(..., repr=False, min_length=1, max_length=512)
    auto_lock_minutes: int = Field(default=vault_lock.DEFAULT_AUTO_LOCK_MINUTES, ge=0, le=1440)
    scope: Literal["vault", "full"] = "vault"


class PassphraseUnlockPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    passphrase: str = Field(..., repr=False, min_length=1, max_length=512)


class PassphraseChangePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    old_passphrase: str = Field(..., repr=False, min_length=1, max_length=512)
    new_passphrase: str = Field(..., repr=False, min_length=1, max_length=512)
    auto_lock_minutes: int | None = Field(default=None, ge=0, le=1440)


class RestageEmailPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token_id: str = Field(..., min_length=1, max_length=120)
    to: list[str] | str
    cc: list[str] | str = Field(default_factory=list)
    subject: str = Field(..., max_length=200)
    body: str = Field(..., max_length=5000)


class SnoozePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hours: int = Field(default=24, ge=1, le=336)


class ResolveConflictPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keep_item_id: int = Field(ge=1)


class EffortPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hours: float | None = Field(default=None, ge=0.5, le=60)  # None = back to the keyword estimate


class StudyPrefsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_start: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    window_end: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    days: str | None = Field(default=None, max_length=40)
    max_hours_per_day: float | None = Field(default=None, ge=0.5, le=12)
    block_minutes: int | None = Field(default=None, ge=30, le=180)
    gap_minutes: int | None = Field(default=None, ge=0, le=60)
    prefer: str | None = Field(default=None, max_length=12)
    finish_buffer_hours: float | None = Field(default=None, ge=0, le=72)
    skip_public_holidays: bool | None = None


class FixDatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date_str: str = Field(..., max_length=10)
    time_str: str = Field(default="", max_length=5)


class ExportPayload(BaseModel):
    """Body of the My data export and its preview. `password` is used once to lock the file and is never stored,
    logged or audited."""

    model_config = ConfigDict(extra="forbid")
    confirm: bool = False
    categories: list[str] | None = None
    encrypt: bool = False  # the page turns it on by default; the API keeps the old plain file unless asked
    password: str | None = Field(default=None, repr=False, max_length=512)


class AboutYouPayload(BaseModel):
    user_kind: Literal["student", "working", "family", "retired", "other"] | None = None
    show_study_tools: bool | None = None


class SecretPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str | None = Field(default=None, max_length=300)
    clear: bool = False
    confirm: bool = False


class MailAccountPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str | None = Field(default=None, max_length=260)
    app_password: str | None = Field(default=None, max_length=100)
    confirm: bool = False
    remove: bool = False


class CodesTogglePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool



class AiSetupPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    what: Literal["main", "vision", "speed", "voice"] = "main"


class ModelStartPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    experts: bool = False


class OpenSitePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)


class LookPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    width: Literal["wide", "normal"] | None = None
    theme: str | None = Field(None, pattern=r"^(?:system|dark|white|#[0-9a-f]{6})$")
    water: bool | None = None


class ConfirmPayload(BaseModel):
    """Body of every My data export / delete: JSON, with an explicit confirm."""

    model_config = ConfigDict(extra="forbid")
    confirm: bool = False


class DiscordDetailPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["full", "minimal"]


class MyDataDeletePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["item", "source", "contact", "personal_detail", "notes_index", "health"]
    key: str = Field(default="all", max_length=200)
    confirm: bool = False  # False: only say what would go (the counts for the confirm dialog)


class HealthTypedPayload(BaseModel):
    day: date
    values: dict[str, float]  # measure -> number; checked in pipeline/health_typed.py
    replace: bool = False  # editing a day: fields left empty are removed


class HealthTypedDeletePayload(BaseModel):
    day: date
    confirm: bool = False


class HealthSettingsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lighter_day: bool | None = None
    drop_dir: str | None = Field(default=None, max_length=260)


class WipePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_text: str = Field(default="", max_length=40)


class SiteAddPayload(BaseModel):
    """A site the student adds (docs/PORTAL_READER_SPEC.md section 3): local config, tier T1."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=60)
    start_url: str = Field(default="", max_length=500)
    kind: Literal["", "canvas", "moodle", "blackboard", "brightspace", "generic", "outlook"] = ""
    preset: str = Field(default="", max_length=40)
    allowed_hosts: list[str] = Field(default_factory=list, max_length=10)


class SiteEditPayload(BaseModel):
    """The dashboard's site edit form. Host changes that widen what the reader opens need a T2 card."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=60)
    start_url: str | None = Field(default=None, max_length=500)
    kind: Literal["canvas", "moodle", "blackboard", "brightspace", "generic", "outlook"] | None = None
    allowed_hosts: list[str] | None = Field(default=None, max_length=10)
    signin_hosts: list[str] | None = Field(default=None, max_length=10)
    page_budget: int | None = Field(default=None, ge=1, le=500)
    time_limit_s: int | None = Field(default=None, ge=5, le=1800)
    enabled: bool | None = None


class SiteEnabledPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class PairingApprovePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=20)


class PairingRevokePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int


class RepairPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["approve", "reject"]


class TeachPayload(BaseModel):
    """Teach mode on the dashboard (docs/PORTAL_READER_SPEC.md section 6)."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "cancel", "done"]
    keep: list[int] = Field(default_factory=list, max_length=20)


class ItemTextPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=repo.ITEM_TEXT_MAX)
    course: str | None = Field(default=None, max_length=repo.ITEM_TEXT_MAX)


def _one_line(text: str | None) -> str | None:
    """Owner-typed text for a title or course: trimmed, one line, no control characters; None if not given."""
    if text is None:
        return None
    t = " ".join(text.split())
    if re.search(r"[\x00-\x1f\x7f]", t):
        raise ValueError("control characters")
    return t


class SandboxInjectPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(default="simulated_email", max_length=64)
    payload_text: str = Field(..., min_length=1, max_length=12000)


class ScamCheckPayload(BaseModel):
    """Pasted SMS, WhatsApp, or email text for the local AI scam check (never stored)."""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(..., min_length=1, max_length=20000)
    lang: Literal["en", "zh-HK"] = "en"


class ScamCheckImagePayload(BaseModel):
    """Uploaded or pasted screenshot (base64) for local OCR + scam check (never stored)."""

    model_config = ConfigDict(extra="forbid")
    image_b64: str = Field(..., min_length=16, max_length=14_000_000)
    mime: Literal["image/png", "image/jpeg", "image/webp", "image/bmp"] = "image/png"
    lang: Literal["en", "zh-HK"] = "en"
