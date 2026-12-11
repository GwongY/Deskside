"""Sensitive personal details (HKID, passport, date of birth, phone, address, bank) for form filling.

Pure functions, no database and no model. Three jobs:

- `validate` checks and normalises one value (HKID check digit, a real past date of birth, ...).
- `mask` makes the only form of a value that may leave the vault or reach a card, a log or an API
  response.
- `detect_personal_details` and `contains_hkid_pattern` read the owner's own words ("my HKID is ...")
  without a model, so a value typed in chat is saved by code and never reaches a prompt.

Error messages are fixed sentences. They never repeat the value.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

from secretary.safety.untrusted import detect_injection

KEYS = ("hkid", "passport_no", "date_of_birth", "phone", "address", "bank_name", "bank_account")

TITLES = {
    "hkid": "HKID number",
    "passport_no": "Passport number",
    "date_of_birth": "Date of birth",
    "phone": "Phone number",
    "address": "Address",
    "bank_name": "Bank name",
    "bank_account": "Bank account number",
}
# Format hints shown next to the input (made-up shapes, never a real value).
HINTS = {
    "hkid": "letters, 6 digits, (check digit)",
    "passport_no": "letters and digits",
    "date_of_birth": "YYYY-MM-DD",
    "phone": "8 digits, or + and country code",
    "address": "one line",
    "bank_name": "e.g. a bank's name",
    "bank_account": "digits only",
}

MAX_VALUE_CHARS = 120


class PersonalDetailError(ValueError):
    """The message is a fixed, safe sentence; it never repeats the value."""


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_HKID_FULL = re.compile(r"^([A-Z]{1,2})(\d{6})\(?([0-9A])\)?$")
# A bare HKID-shaped token anywhere in a message (letters, 6 digits, check character).
_HKID_ANYWHERE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{1,2}\d{6}\s?[(（]?[0-9Aa][)）]?(?![A-Za-z0-9])")


def hkid_check_char(letters: str, digits: str) -> str:
    """The standard HKID check character (0-9 or A)."""
    vals = [36] + [ord(c) - 55 for c in letters] if len(letters) == 1 else [ord(c) - 55 for c in letters]
    vals += [int(d) for d in digits]
    weights = range(9, 1, -1)
    total = sum(v * w for v, w in zip(vals, weights))
    check = (11 - total % 11) % 11
    return "A" if check == 10 else str(check)


def normalise_hkid(raw: str) -> str | None:
    """`A123456(3)` for a well-formed HKID with a correct check character, else None."""
    m = _HKID_FULL.match(re.sub(r"[\s\-]+", "", raw or "").upper().replace("（", "(").replace("）", ")"))
    if not m:
        return None
    letters, digits, check = m.groups()
    if hkid_check_char(letters, digits) != check:
        return None
    return f"{letters}{digits}({check})"


def contains_hkid_pattern(text: str) -> bool:
    """True when the text holds something shaped like an HKID (whatever its check digit)."""
    return bool(_HKID_ANYWHERE.search(text or ""))


_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y",
                 "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y")


def _parse_date(raw: str) -> date | None:
    text = re.sub(r"\s+", " ", raw.strip().rstrip("."))
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def validate(key: str, value: str, *, today: date | None = None) -> str:
    """The normalised value to store, or PersonalDetailError."""
    if key not in KEYS:
        raise PersonalDetailError("I can't store that kind of detail.")
    text = " ".join((value or "").split())
    if not text or len(text) > MAX_VALUE_CHARS or _CONTROL.search(text):
        raise PersonalDetailError(f"Not saved: the {TITLES[key].lower()} must be 1 to {MAX_VALUE_CHARS} characters.")
    if detect_injection(text):
        raise PersonalDetailError("Not saved: that looks like an instruction, not a personal detail.")
    if key == "hkid":
        hk = normalise_hkid(text)
        if hk is None:
            raise PersonalDetailError("Not saved: that is not a valid HKID number. Check the letters, digits and "
                                      "the check digit in brackets.")
        return hk
    if key == "date_of_birth":
        d = _parse_date(text)
        if d is None or d >= (today or date.today()) or d.year < 1900:
            raise PersonalDetailError("Not saved: the date of birth must be a real past date, "
                                      "for example 2005-03-21 or 21/03/2005.")
        return d.isoformat()
    if key == "phone":
        compact = re.sub(r"[\s\-()]+", "", text)
        if not (re.fullmatch(r"\d{8}", compact) or re.fullmatch(r"\+\d{8,15}", compact)):
            raise PersonalDetailError("Not saved: a phone number is 8 digits (Hong Kong) or + and 8 to 15 digits.")
        return compact
    if key == "passport_no":
        compact = re.sub(r"[\s\-]+", "", text).upper()
        if not re.fullmatch(r"[A-Z0-9]{6,12}", compact):
            raise PersonalDetailError("Not saved: a passport number is 6 to 12 letters and digits.")
        return compact
    if key == "bank_account":
        compact = re.sub(r"[\s\-]+", "", text)
        if not re.fullmatch(r"\d{6,20}", compact):
            raise PersonalDetailError("Not saved: a bank account number is 6 to 20 digits.")
        return compact
    if key == "bank_name":
        if len(text) < 2 or len(text) > 60:
            raise PersonalDetailError("Not saved: the bank name must be 2 to 60 characters.")
        return text
    if len(text) < 6:  # address
        raise PersonalDetailError("Not saved: the address looks too short.")
    return text


def mask(key: str, value: str) -> str:
    """The only form of a sensitive value that may leave the vault (cards, logs, API responses)."""
    v = value or ""
    if key == "hkid":
        m = _HKID_FULL.match(v.upper())
        return f"{m.group(1)}{m.group(2)[:max(0, 3 - len(m.group(1)))]}****({m.group(3)})" if m else "****"
    if key == "passport_no":
        return f"{v[:2]}****" if len(v) > 2 else "****"
    if key in ("phone", "bank_account"):
        return f"****{v[-4:]}" if len(v) >= 8 else "****"
    if key == "date_of_birth":
        return f"**/**/{v[:4]}" if re.match(r"^\d{4}-\d{2}-\d{2}$", v) else "**/**/****"
    if key in ("address", "bank_name"):
        return v[:6] + "…" if len(v) > 6 else v[:max(1, len(v) // 2)] + "…"
    return "****"


# --- the owner's own words ("my HKID is ...") -----------------------------------------------------

_IS = r"\s*(?:is|are|=|:|：|係|是)\s*"
_NUM = r"(?:\s+(?:number|no\.?|num|card\s+number))?"
_VAL = (r"(?P<v>[^\n]{2,200}?)(?=\s*(?:[,;，；]|\band\b)\s*my\b|\s*[.!?。！]?\s*$)")
_ZH_MY = r"我(?:嘅|的|个|個)?"
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (key, re.compile(pat + _IS + _VAL, re.IGNORECASE))
    for key, pat in (
        ("hkid", r"\bmy\s+(?:hkid|hk\s*id|hkic|hong\s*kong\s+(?:id|identity)(?:\s+card)?|"
                 r"(?:id|identity)\s+card)" + _NUM),
        ("hkid", _ZH_MY + r"(?:身份證|身分證|身份证)(?:號碼|号码|號|號數)?"),
        ("passport_no", r"\bmy\s+passport" + _NUM),
        ("passport_no", _ZH_MY + r"護照(?:號碼|號)?"),
        ("date_of_birth", r"\bmy\s+(?:date\s+of\s+birth|dob|birth\s*date|birthday)"),
        ("date_of_birth", _ZH_MY + r"(?:出生日期|出世日期|生日)"),
        ("bank_account", r"\bmy\s+(?:bank\s+)?account" + _NUM),
        ("bank_account", _ZH_MY + r"(?:銀行)?戶口(?:號碼|號)?"),
        ("bank_name", r"\bmy\s+bank(?:\s+name)?"),
        ("bank_name", _ZH_MY + r"銀行(?:名稱)?"),
        ("phone", r"\bmy\s+(?:(?:mobile|cell|phone|contact|telephone|tel)(?:\s+(?:phone|mobile))?)" + _NUM),
        ("phone", _ZH_MY + r"(?:電話|手提|手機|聯絡電話)(?:號碼|號)?"),
        ("address", r"\bmy\s+(?:(?:home|residential|mailing|correspondence)\s+)?address"),
        ("address", _ZH_MY + r"(?:地址|住址)"),
    )
)


@dataclass(frozen=True)
class DetectedDetail:
    key: str
    value: str
    extra: bool  # the message also holds other details (only the first is taken)


def detect_personal_details(text: str) -> DetectedDetail | None:
    """The first 'my <detail> is <value>' statement in the owner's message, else None.

    The value is cut out of the text itself and is NOT validated here: the caller validates, so a
    typo gets a fixed 'not saved' sentence instead of falling through to the model."""
    hits: list[tuple[int, str, str]] = []
    for key, pat in _RULES:
        m = pat.search(text or "")
        if m:
            hits.append((m.start(), key, m.group("v").strip()))
    if not hits:
        return None
    hits.sort()
    first = hits[0]
    return DetectedDetail(key=first[1], value=first[2], extra=len({k for _, k, _ in hits}) > 1)
