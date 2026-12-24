"""Profile edits by chat (docs/NATURAL_LANGUAGE_SPEC.md A2).

Only a fixed set of fields can be written, and every value must come from the owner's own words:
the model picks a field and a value, and this module accepts it only if that value is in his
message. So a model (or text pasted from a mail) cannot invent a GPA or a name. Pure functions,
no database and no model.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from secretary.safety.untrusted import detect_injection

PROFILE_FIELDS = ("name", "name_chinese", "student_id", "programme", "major", "department", "degree_level",
                  "year", "gpa", "interests", "role", "full_time", "institution", "email")
MAX_VALUE_CHARS = 80
MAX_EDITS = 3

_ALIASES = {
    "program": "programme", "course": "programme", "degree": "degree_level", "level": "degree_level",
    "interest": "interests", "gpa_score": "gpa", "grade": "gpa", "fulltime": "full_time",
    "school": "institution", "university": "institution", "faculty": "department",
}
_FULL = re.compile(r"full[\s-]?time|全職|全日制|全日")
_PART = re.compile(r"part[\s-]?time|兼讀|兼读|兼職")
_TERM_SPLIT = re.compile(r"\s*(?:,|;|、|，|/|&|\band\b|同埋|同|和)\s*", re.IGNORECASE)

CANT_STORE = "I can't store that field. I can keep: " + ", ".join(PROFILE_FIELDS) + "."
SAY_PLAINLY = ('I could not find that value in your message, so I did not save it. '
               'Please say it plainly, for example "my GPA is 3.6".')


@dataclass(frozen=True)
class Edit:
    field: str
    value: str
    add: bool = False


class ProfileEditError(ValueError):
    """The message is a fixed, safe sentence for the owner (it never repeats his text)."""


def canonical_field(raw: str) -> str | None:
    key = re.sub(r"[\s-]+", "_", (raw or "").strip().lower())
    key = _ALIASES.get(key, key)
    return key if key in PROFILE_FIELDS else None


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _in_text(value: str, text: str | None) -> bool:
    return text is None or _norm(value) in _norm(text)


def normalize(edit: Edit, user_text: str | None, *, email_ok: Callable[[str], bool] | None = None) -> Edit:
    """The edit with a clean value, or ProfileEditError. user_text None skips only the
    'appears in the owner's words' check (the executor re-checks the rest).

    `email_ok` is the plain-address check (`email_address.is_plain_address`); chat/service.py passes it,
    because only that module may import the mail sender. Without it an email edit is refused."""
    field = canonical_field(edit.field)
    if field is None:
        raise ProfileEditError(CANT_STORE)
    value = " ".join((edit.value or "").split())
    if not value or len(value) > MAX_VALUE_CHARS:
        raise ProfileEditError(f"Not saved: {field} must be 1 to {MAX_VALUE_CHARS} characters.")
    if detect_injection(value):
        raise ProfileEditError("Not saved: that value looks like an instruction, not a profile detail.")
    if field == "email":
        if email_ok is None or not email_ok(value):
            raise ProfileEditError("Not saved: that is not a plain email address.")
        if not _in_text(value, user_text):
            raise ProfileEditError(SAY_PLAINLY)
        return Edit(field, value.lower())
    if field == "student_id":
        if not re.fullmatch(r"[A-Za-z0-9]{6,12}", value):
            raise ProfileEditError("Not saved: a student ID is 6 to 12 letters and digits, like 21012345D.")
        if not _in_text(value, user_text):
            raise ProfileEditError(SAY_PLAINLY)
        return Edit(field, value.upper())
    if field == "year":
        digits = set(re.findall(r"(?<!\d)[1-6](?!\d)", value))
        if len(digits) != 1:
            raise ProfileEditError("Not saved: year must be a number from 1 to 6.")
        d = digits.pop()
        if user_text is not None and not re.search(rf"(?<!\d){d}(?!\d)", user_text):
            raise ProfileEditError(SAY_PLAINLY)
        return Edit(field, d)
    if field == "gpa":
        m = re.search(r"\d(?:\.\d+)?", value)
        if not m or not 0 <= float(m.group(0)) <= 4.3:
            raise ProfileEditError("Not saved: GPA must be a number from 0 to 4.3.")
        if user_text is not None and not re.search(rf"(?<![\d.]){re.escape(m.group(0))}(?!\d)", user_text):
            raise ProfileEditError(SAY_PLAINLY)
        return Edit(field, m.group(0))
    if field == "full_time":
        if user_text is None:
            flag = value.casefold()
            if flag not in ("true", "false"):
                raise ProfileEditError("Not saved: full_time must be true or false.")
            return Edit(field, flag)
        full, part = bool(_FULL.search(user_text.lower())), bool(_PART.search(user_text.lower()))
        if full == part:  # neither said, or both: do not guess
            raise ProfileEditError(SAY_PLAINLY)
        return Edit(field, "true" if full else "false")
    if field == "interests":
        terms = [t for t in _TERM_SPLIT.split(value) if t.strip()]
        if not terms or len(terms) > 10 or not all(_in_text(t, user_text) for t in terms):
            raise ProfileEditError(SAY_PLAINLY)
        return Edit(field, ", ".join(dict.fromkeys(terms)), edit.add)
    if not _in_text(value, user_text):
        raise ProfileEditError(SAY_PLAINLY)
    return Edit(field, value)


def merge_interests(current: str, new: str, add: bool) -> str:
    if not add:
        return new
    terms = [t.strip() for t in (current or "").split(",") if t.strip()]
    for t in new.split(", "):
        if t.casefold() not in {x.casefold() for x in terms}:
            terms.append(t)
    return ", ".join(terms)


# --- keyword fallback (no model) -----------------------------------------------------------------

_TAIL = r"([^,.;!?\n]{2,60}?)(?=\s+and\s+i\b|\s*[,.;!?\n]|\s*$)"
_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bmy\s+name\s+is\s+" + _TAIL, re.I), "name"),
    (re.compile(r"\bmy\s+(?:programme|program)\s+is\s+" + _TAIL, re.I), "programme"),
    (re.compile(r"\bmy\s+chinese\s+name\s+is\s+" + _TAIL, re.I), "name_chinese"),
    (re.compile(r"我(?:嘅|的)?中文(?:姓)?名(?:係|是)\s*" + _TAIL), "name_chinese"),
    (re.compile(r"\bmy\s+student\s*(?:id|no\.?|number)\s+is\s+([A-Za-z0-9]{6,12})\b", re.I), "student_id"),
    (re.compile(r"\bmy\s+e-?mail(?:\s+address)?\s+is\s+([^\s,;]+@[^\s,;]+?)(?=[.,;!?]?(?:\s|$))", re.I), "email"),
    (re.compile(r"\bmy\s+major\s+is\s+" + _TAIL, re.I), "major"),
    (re.compile(r"\bmy\s+(?:department|faculty)\s+is\s+" + _TAIL, re.I), "department"),
    (re.compile(r"\bmy\s+role\s+is\s+" + _TAIL, re.I), "role"),
    (re.compile(r"\bmy\s+gpa\s+(?:is|=|:)?\s*(\d(?:\.\d+)?)", re.I), "gpa"),
    (re.compile(r"\bgpa\s*(?:係|是|:|=)\s*(\d(?:\.\d+)?)", re.I), "gpa"),
    (re.compile(r"\b(?:i'?m|i\s+am)\s+(?:a\s+|an\s+)?year\s*([1-6])\b", re.I), "year"),
    (re.compile(r"\bmy\s+year\s+is\s+([1-6])\b", re.I), "year"),
    (re.compile(r"我(?:而家)?(?:讀|读)(?:緊|紧)?\s*(?:year|Year|Y|第)?\s*([1-6])"), "year"),
)
_YEAR_MAJOR = re.compile(r"\byear\s*[1-6]\s+([A-Za-z&]{2,20})\s+student\b", re.I)
_ADD_INTERESTS = re.compile(r"\badd\s+(.{2,70}?)\s+to\s+my\s+interests?\b", re.I)
_MY_INTERESTS = re.compile(r"\bmy\s+interests?\s+(?:are|is)\s+" + _TAIL, re.I)


def keyword_edits(text: str) -> list[Edit]:
    """Up to MAX_EDITS profile edits spelled in plain words. Values are cut out of the text itself;
    the caller still runs `normalize` against the same text."""
    edits: list[Edit] = []
    for pattern, field in _RULES:
        if m := pattern.search(text):
            if field not in {e.field for e in edits}:
                edits.append(Edit(field, m.group(1).strip()))
    if m := _YEAR_MAJOR.search(text):
        if m.group(1).lower() not in ("full", "part", "time") and "major" not in {e.field for e in edits}:
            edits.append(Edit("major", m.group(1)))
    if m := _ADD_INTERESTS.search(text):
        edits.append(Edit("interests", m.group(1), add=True))
    elif m := _MY_INTERESTS.search(text):
        edits.append(Edit("interests", m.group(1)))
    low = text.lower()
    if re.search(r"\b(?:i'?m|i\s+am)\b.*\b(?:full[\s-]?time|part[\s-]?time)\b|我.*(?:全職|兼讀)", low):
        edits.append(Edit("full_time", "true" if _FULL.search(low) else "false"))
    return edits[:MAX_EDITS]
