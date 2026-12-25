"""Strict, single-use recording-password gate (Part 4).

This is the ONE narrow exception allowing code to fill a recording's own passcode/password box
(never a school or account password). Every condition is enforced in code:
1. Page URL is on a known recording host from `hosts.py` (never unknown/unapproved/look-alike).
2. Page is NOT a sign-in / SSO / login page.
3. Page has EXACTLY ONE password field and NO username or email field.
4. Password was given WITH that exact same recording link, in the same mail/announcement,
   or by the student in chat.
5. Fill it at most ONCE. If refused (password field still shown or error text), stop immediately.
6. The model, logs, audit, database, and Discord never see the password.
7. Normal agent tools (`agent_loop/gate.py`, `agent_actions.py`) continue to block all password fields.

Nothing here logs, persists, imports `urllib.parse`, or makes network calls.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Literal

from secretary.collectors.portal.agent_actions import is_signin_page_host
from secretary.lectures.hosts import is_known_recording_host, url_host_and_path
from secretary.lectures.store import recording_key_from_url

PasswordSourceKind = Literal["mail", "announcement", "chat"]
ALLOWED_PASSWORD_SOURCES = frozenset(("mail", "announcement", "chat"))

# Login/SSO URL path hints (even on a known recording host, never auto-fill a sign-in form).
_LOGIN_PATH_RE = re.compile(
    r"(?:^|/)(?:login|log-in|log_in|signin|sign-in|sign_in|signon|sso|adfs|oauth|oauth2|saml|cas|"
    r"authenticate|auth/login|accounts/login|user/login|portal/login|idp)(?:/|$|\?|\.)",
    re.IGNORECASE,
)

# Page text strongly indicating an account sign-in page rather than a recording passcode gate.
_SIGNIN_TEXT_RE = re.compile(
    r"(?:"
    r"sign\s+in\s+(?:with|to\s+your)\s+(?:your\s+)?(?:school|university|work|microsoft|google|panopto|zoom|campus|account|sso|organization|organisation)"
    r"|log\s+in\s+(?:with|to\s+your)\s+(?:your\s+)?(?:account|email|username|netid|id|sso|credentials)"
    r"|single\s+sign[\s-]on|\bsso\s+(?:login|sign[\s-]?in)\b"
    r"|forgot\s+(?:your\s+)?password|reset\s+(?:your\s+)?password"
    r"|create\s+(?:an\s+)?account|don't\s+have\s+an\s+account"
    r"|two[\s-]?factor|verification\s+code|authenticator\s+app|\bone[\s-]?time\s+(?:code|password)\b|\bmfa\b|\b2fa\b|\botp\b"
    r"|統一認證|單一登入|忘記密碼|重設密碼|使用.*?帳戶登入|登入您的帳戶"
    r")",
    re.IGNORECASE,
)

# Field attribute/label patterns indicating a username, email, account, or login identifier field.
_USER_FIELD_RE = re.compile(
    r"(?:user\s*name|userid|user_id|\buser\b|e-?mail|net\s*id|\blogin\b|account|student\s*id|\buid\b|\bupn\b|"
    r"handle|member\s*id|staff\s*id|campus\s*id|sign[\s-]?in\s*id|用戶名|使用者|帳號|帳戶|電郵|郵箱|學號)",
    re.IGNORECASE,
)

# Refusal wording after submitting a recording passcode.
_REFUSED_TEXT_RE = re.compile(
    r"(?:incorrect\s+(?:password|passcode)|wrong\s+(?:password|passcode)|invalid\s+(?:password|passcode)|"
    r"password\s+(?:is\s+)?incorrect|passcode\s+(?:is\s+)?incorrect|unable\s+to\s+verify\s+(?:password|passcode)|"
    r"authentication\s+failed|access\s+denied|too\s+many\s+attempts|try\s+again|"
    r"密碼錯誤|密碼不正確|通行碼錯誤|驗證失敗)",
    re.IGNORECASE,
)

# Explicit recording passcode/password wording in the same mail/announcement/chat message.
_EXTRACT_PW_RE = re.compile(
    r"(?:recording\s+)?(?:passcode|password|access\s*code|pass\s*phrase|pwd|密碼|密码|通行碼|通行码|存取碼|存取码)"
    r"\s*(?:is|為|为|:|：|=)\s*"
    r"[`\"'「『]?\s*([^\s`\"'」』,;<>]{3,64})\s*[`\"'」』]?",
    re.IGNORECASE,
)
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")
_NON_USER_INPUT_TYPES = frozenset({
    "password", "hidden", "submit", "button", "reset", "image", "checkbox", "radio", "file", "range", "color",
})


@dataclass
class RecordingPassword:
    """Ephemeral, single-use recording password bound to one exact recording link.

    Never logged, persisted, or included in prompts/audit/Discord.
    """

    _value: str = field(repr=False)
    bound_url: str
    source_kind: PasswordSourceKind
    source_ref: str = ""
    used: bool = False

    def __repr__(self) -> str:
        return (
            f"RecordingPassword(<redacted>, source_kind={self.source_kind!r}, "
            f"used={self.used!r})"
        )

    def __str__(self) -> str:
        return "<redacted recording password>"

    def secret_value(self) -> str:
        """Return the raw password solely for the single Playwright fill call."""
        return self._value

    def clear(self) -> None:
        """Best-effort wipe of the in-memory reference once finished."""
        self._value = ""


@dataclass(frozen=True)
class PasswordFormInspection:
    password_count: int
    has_user_or_email_field: bool
    has_otp_field: bool
    visible_text: str
    form_actions: tuple[str, ...] = ()
    password_selector: str = "input[type='password']"


@dataclass(frozen=True)
class PasswordCheckResult:
    allowed: bool
    reason: str
    password_count: int = 0
    has_user_or_email_field: bool = False


class _FormParser(HTMLParser):
    """Inspect `<input>` elements, `<label>` text, and visible body text (ignoring script/style/template)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self.password_count = 0
        self.has_user_or_email_field = False
        self.has_otp_field = False
        self.password_selector = "input[type='password']"
        self.form_actions: list[str] = []
        self._text_parts: list[str] = []
        self._label_for: dict[str, list[str]] = {}
        self._active_label_for: str | None = None
        self._inputs: list[dict[str, str]] = []
        self._in_password_label = False
        self._current_label_text: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        t = tag.lower()
        if t in ("script", "style", "noscript", "template"):
            self._skip += 1
            return
        if self._skip:
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        if t == "form" and a.get("action"):
            self.form_actions.append(a["action"])
        elif t == "label":
            self._active_label_for = a.get("for", "").strip()
            self._current_label_text = []
        elif t == "input":
            # Skip hidden/disabled inputs inside hidden containers
            style = a.get("style", "").replace(" ", "").lower()
            if "display:none" in style or "visibility:hidden" in style:
                return
            self._inputs.append(a)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "template"):
            if self._skip:
                self._skip -= 1
            return
        if self._skip:
            return
        if t == "label":
            if self._active_label_for:
                joined = " ".join(self._current_label_text).strip()
                if joined:
                    self._label_for.setdefault(self._active_label_for, []).append(joined)
            self._active_label_for = None
            self._current_label_text = []

    def handle_data(self, data: str) -> None:
        if self._skip or not data:
            return
        cleaned = " ".join(data.split())
        if cleaned:
            self._text_parts.append(cleaned)
            if self._active_label_for is not None:
                self._current_label_text.append(cleaned)

    def finalize(self) -> PasswordFormInspection:
        for inp in self._inputs:
            inp_type = inp.get("type", "text").strip().lower() or "text"
            inp_id = inp.get("id", "").strip()
            inp_name = inp.get("name", "").strip()
            autocomplete = inp.get("autocomplete", "").strip().lower()
            blob = " ".join([
                inp_name,
                inp_id,
                inp.get("placeholder", ""),
                inp.get("aria-label", ""),
                inp.get("title", ""),
                autocomplete,
                " ".join(self._label_for.get(inp_id, ())),
            ])
            if inp_type == "password":
                self.password_count += 1
                if self.password_count == 1:
                    if inp_id and re.fullmatch(r"[A-Za-z0-9_\-]+", inp_id):
                        self.password_selector = f"#{inp_id}"
                    elif inp_name and re.fullmatch(r"[A-Za-z0-9_\-\[\]]+", inp_name):
                        self.password_selector = f"input[type='password'][name='{inp_name}']"
                continue
            if inp_type in _NON_USER_INPUT_TYPES:
                continue
            if inp_type == "email" or autocomplete in ("username", "email") or _USER_FIELD_RE.search(blob):
                self.has_user_or_email_field = True
            if autocomplete == "one-time-code" or re.search(r"\b(?:otp|2fa|mfa|totp|verification\s*code)\b", blob, re.I):
                self.has_otp_field = True

        return PasswordFormInspection(
            password_count=self.password_count,
            has_user_or_email_field=self.has_user_or_email_field,
            has_otp_field=self.has_otp_field,
            visible_text=" ".join(self._text_parts),
            form_actions=tuple(self.form_actions),
            password_selector=self.password_selector,
        )


def inspect_password_form(html: str) -> PasswordFormInspection:
    """Parse HTML to count password fields and detect user/email/OTP fields."""
    parser = _FormParser()
    parser.feed(html or "")
    parser.close()
    return parser.finalize()


def is_signin_or_login_page(url: str, html: str, *, inspection: PasswordFormInspection | None = None) -> bool:
    """True if URL host/path or visible wording indicates a sign-in / SSO / account login page."""
    host, path = url_host_and_path(url)
    if host and is_signin_page_host(host):
        return True
    if path and _LOGIN_PATH_RE.search(path):
        return True
    info = inspection if inspection is not None else inspect_password_form(html)
    if info.has_otp_field:
        return True
    for action in info.form_actions:
        a_host, a_path = url_host_and_path(action)
        if a_host and is_signin_page_host(a_host):
            return True
        if a_path and _LOGIN_PATH_RE.search(a_path):
            return True
    return bool(_SIGNIN_TEXT_RE.search(info.visible_text))


def is_password_refused(html: str) -> bool:
    """True when the page still shows a password box or displays an invalid-password error."""
    info = inspect_password_form(html)
    if info.password_count > 0:
        return True
    return bool(_REFUSED_TEXT_RE.search(info.visible_text))


def extract_recording_password(
    text: str,
    *,
    url: str,
    source_kind: PasswordSourceKind,
    source_ref: str = "",
) -> RecordingPassword | None:
    """Extract a recording password given with `url` inside the same mail, announcement, or chat message.

    Refuses if `source_kind` is not one of mail/announcement/chat, or if `url` itself does not
    appear in the same text (preventing cross-mail/cross-link password reuse).
    """
    if source_kind not in ALLOWED_PASSWORD_SOURCES:
        return None
    raw_text = text or ""
    target_key = recording_key_from_url(url)
    urls_in_text = [u.rstrip(".,;:!?。，；：！？") for u in _URL_IN_TEXT_RE.findall(raw_text)]
    if not any(recording_key_from_url(u) == target_key for u in urls_in_text):
        return None
    match = _EXTRACT_PW_RE.search(_URL_IN_TEXT_RE.sub(" ", raw_text))
    if not match:
        return None
    pw = match.group(1).strip()
    if len(pw) < 3:
        return None
    return RecordingPassword(
        _value=pw,
        bound_url=url,
        source_kind=source_kind,
        source_ref=source_ref[:80],
    )


def check_recording_password_allowed(
    url: str,
    html: str,
    grant: RecordingPassword | None,
    *,
    already_attempted: bool = False,
) -> PasswordCheckResult:
    """Enforce EVERY recording-password condition in code before touching any password field."""
    info = inspect_password_form(html)

    # Condition 5 (single try): never retry
    if already_attempted or (grant is not None and grant.used):
        return PasswordCheckResult(
            False, "already_attempted", info.password_count, info.has_user_or_email_field
        )

    # Condition 4 (password present and came from allowed source with exact same link)
    if grant is None or not grant.secret_value():
        return PasswordCheckResult(
            False, "password_missing", info.password_count, info.has_user_or_email_field
        )
    if grant.source_kind not in ALLOWED_PASSWORD_SOURCES:
        return PasswordCheckResult(
            False, "invalid_password_source", info.password_count, info.has_user_or_email_field
        )
    if recording_key_from_url(grant.bound_url) != recording_key_from_url(url):
        return PasswordCheckResult(
            False, "password_link_mismatch", info.password_count, info.has_user_or_email_field
        )

    # Condition 1 (known recording host from hosts.py — never unknown/unapproved/look-alike)
    if not is_known_recording_host(url):
        return PasswordCheckResult(
            False, "not_known_recording_host", info.password_count, info.has_user_or_email_field
        )

    # Condition 2 (not a sign-in / SSO / login page)
    if is_signin_or_login_page(url, html, inspection=info):
        return PasswordCheckResult(
            False, "signin_page", info.password_count, info.has_user_or_email_field
        )

    # Condition 3 (exactly one password field, NO user name or email field)
    if info.password_count == 0:
        return PasswordCheckResult(
            False, "no_password_field", info.password_count, info.has_user_or_email_field
        )
    if info.password_count > 1:
        return PasswordCheckResult(
            False, "multiple_password_fields", info.password_count, info.has_user_or_email_field
        )
    if info.has_user_or_email_field:
        return PasswordCheckResult(
            False, "user_or_email_field_present", info.password_count, info.has_user_or_email_field
        )

    return PasswordCheckResult(
        True, "allowed", info.password_count, info.has_user_or_email_field
    )


def redact_secret(text: str, secret: str | None) -> str:
    """Defence-in-depth removal of a password string from any error/status text."""
    out = text or ""
    if secret and len(secret) >= 2:
        out = out.replace(secret, "[redacted]")
    return out
