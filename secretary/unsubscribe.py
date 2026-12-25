"""Isolated promo-sender unsubscribe runner (docs/LOYAL_UPGRADES_SPEC.md B1).

Runs ONLY when the student directly asks to unsubscribe from a promo sender (chat/Discord) or presses
Unsubscribe on the promo card. Never chosen by the model, never started by mail/page/file/skill text or
scheduled runs.

Safety rules enforced here (separate from agent_actions._T3_ACTION_RE and agent_loop/gate.py, which stay
strictly blocked for the normal agent and Agent Chrome):
- Never touches Agent Chrome: launches Google Chrome with a fresh temporary empty profile folder and
  deletes that folder afterwards (also after an error, timeout, or stop).
- https only; at most 5 pages, 4 presses, and 45 seconds per sender.
- Blocks downloads, pop-ups, and new tabs.
- Every URL (initial link and every redirect/navigation target) must pass https, public-IP/non-local
  checks (`live_scout.check_url` + resolver), and phishing/look-alike checks (`safety/phishing.py`).
  Non-navigation subresources are also checked against local/private addresses.
- Code chooses every control; the model is never called.
- Never types anything except the student's own mail address, only in an email field, and only when it
  is verified to be the address that received the mail.
- Stops with `needs_you` on login/password, captcha, payment, unclear pages, or two equally good controls.
- Never sends a one-click unsubscribe POST from Python and never sends an email.
- Never logs or stores the full URL, query token, or page text: only sender, host, result, and time.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from secretary import chrome_launcher
from secretary.agent_loop.runner import OWNER_STOP
from secretary.collectors.browser_worker import BrowserStuckError, BrowserWorker
from secretary.collectors.portal.agent_actions import InteractiveControl, observe_html
from secretary.pipeline import live_scout
from secretary.safety import phishing
from secretary.safety.allowlist import is_blocked_ip
from secretary.safety.untrusted import strip_hidden_content

log = logging.getLogger("secretary.unsubscribe")

MAX_PAGES = 5
MAX_PRESSES = 4
TIMEOUT_S = 45.0
MAX_BATCH_SENDERS = 10
STEP_TIMEOUT_S = 15.0
SETTLE_S = 0.6

ResultStatus = Literal["confirmed", "pressed", "needs_you", "unsafe", "failed"]
STATUS_CONFIRMED: ResultStatus = "confirmed"
STATUS_PRESSED: ResultStatus = "pressed"
STATUS_NEEDS_YOU: ResultStatus = "needs_you"
STATUS_UNSAFE: ResultStatus = "unsafe"
STATUS_FAILED: ResultStatus = "failed"

URL_CHECK_FN = Callable[[str], tuple[bool, str | None, str]]
RESOLVER_FN = Callable[[str, int], str]

# ---------------------------------------------------------------------------
# Pure data types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UnsubscribeResult:
    sender: str
    status: ResultStatus
    host: str | None = None
    reason: str = ""
    presses: int = 0
    pages: int = 0
    skip_saved: bool = False
    # Held ONLY for the promo card to offer the manual link when Chrome is missing or needs_you
    # (and the link passed safety checks). NEVER logged, audited, or sent to Discord.
    unsubscribe_url: str | None = None
    unsubscribe_mailto: str | None = None
    link_warning: bool = False

    def audit_detail(self) -> dict[str, Any]:
        """Safe fields only: never full URL, query string, token, or page text."""
        return {
            "sender": self.sender[:120],
            "host": self.host,
            "result": self.status,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class PlannedAction:
    kind: Literal["fill_email", "select_all", "press", "stop"]
    control: InteractiveControl | None = None
    value: str = ""
    status: ResultStatus = STATUS_NEEDS_YOU
    reason: str = ""


# ---------------------------------------------------------------------------
# URL & redirect safety checks
# ---------------------------------------------------------------------------


def _host_of(url: str) -> str | None:
    try:
        host = (urlparse((url or "").strip()).hostname or "").lower().rstrip(".")
        return host or None
    except ValueError:
        return None


def check_unsubscribe_url(
    url: str,
    *,
    sender: str = "",
    meta_json: str | None = None,
    resolver: RESOLVER_FN = live_scout._resolve_public_ip,
    check_phishing: bool = True,
) -> tuple[bool, str | None, str]:
    """Validate one URL (initial or redirect target) without keeping tokens or query strings.

    Returns `(ok, host, reason)`.
    """
    raw = (url or "").strip()
    if not raw:
        return False, None, "invalid_url"
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https":
        return False, _host_of(raw), "not_https"
    try:
        scheme, host, port = live_scout.check_url(raw)
    except live_scout.BlockedURL as exc:
        msg = str(exc).lower()
        if "port" in msg:
            return False, _host_of(raw), "blocked_port"
        if "private" in msg or "non-public" in msg:
            return False, _host_of(raw), "private_ip"
        if "local" in msg:
            return False, _host_of(raw), "local_or_private_host"
        if "credential" in msg:
            return False, _host_of(raw), "invalid_url"
        return False, _host_of(raw), "invalid_url"
    if scheme != "https" or port != 443:
        return False, host, "blocked_port"
    try:
        ip_str = resolver(host, port)
    except live_scout.BlockedURL:
        return False, host, "private_ip"
    except OSError:
        return False, host, "dns_failed"
    if is_blocked_ip(ip_str):
        return False, host, "private_ip"
    if check_phishing:
        rec = phishing.link_record("unsubscribe", raw)
        if rec is None or rec["scheme"] != "https":
            return False, host, "invalid_url"
        # Look-alike host check directly (check_row downgrades non-school lookalike_sender alone to medium).
        if phishing.lookalike_brand(host) is not None:
            return False, host, "lookalike_host"
        try:
            meta = json.loads(meta_json) if meta_json else {}
        except (TypeError, ValueError):
            meta = {}
        probe = {**(meta if isinstance(meta, dict) else {}), "links": [rec]}
        try:
            warnings = phishing.check_row(sender, "", "", json.dumps(probe))
        except Exception:  # noqa: BLE001 - broken check fails closed
            return False, host, "phishing_warning"
        if phishing.has_high(warnings):
            return False, host, "phishing_warning"
    return True, host, ""


def _check_subresource_url(url: str, *, resolver: RESOLVER_FN) -> bool:
    """Allow https/data/blob subresources only if remote hosts are public and non-local."""
    low = (url or "").strip().lower()
    if low.startswith(("data:", "blob:", "about:")):
        return True
    if not low.startswith("https://"):
        return False
    ok, _host, _reason = check_unsubscribe_url(url, resolver=resolver, check_phishing=False)
    return ok


# ---------------------------------------------------------------------------
# Recipient email resolution (verified owner address only)
# ---------------------------------------------------------------------------


def resolve_recipient_email(meta_json: str | None, settings: Any, *, conn: Any = None) -> str | None:
    """Return the student's OWN email address that received this mail, or None if not certain.

    Never trusts a bare To header from mail without matching it against an address the student
    configured themselves (gmail_address, outlook_send_account, or profile.email).
    """
    owner_addrs: dict[str, str] = {}
    for raw in (getattr(settings, "gmail_address", ""), getattr(settings, "outlook_send_account", "")):
        val = str(raw or "").strip()
        if "@" in val:
            owner_addrs.setdefault(val.lower(), val)
    if conn is not None:
        try:
            row = conn.execute("SELECT value FROM profile WHERE key = 'email'").fetchone()
            val = str(row["value"] if row else "").strip()
            if "@" in val:
                owner_addrs.setdefault(val.lower(), val)
        except Exception:  # noqa: BLE001 - missing profile table/row just leaves owner_addrs as-is
            pass
    if not owner_addrs:
        return None
    try:
        meta = json.loads(meta_json) if meta_json else {}
    except (TypeError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        return None
    # Prefer an explicit recipient address recorded from the mail headers, verified against owner_addrs.
    candidates: list[str] = []
    if meta.get("to_address"):
        candidates.append(str(meta["to_address"]))
    if isinstance(meta.get("to_addresses"), list):
        candidates.extend(str(x) for x in meta["to_addresses"][:5])
    for cand in candidates:
        key = cand.strip().lower()
        if key in owner_addrs:
            return owner_addrs[key]
    # Outlook web mail belongs to outlook_send_account if configured.
    if meta.get("read_by") == "outlook_web":
        owa = str(getattr(settings, "outlook_send_account", "") or "").strip()
        if owa and owa.lower() in owner_addrs:
            return owner_addrs[owa.lower()]
    # Only fall back to gmail_address if there is no conflicting To header (e.g. direct Gmail newsletter).
    if not candidates and meta.get("read_by") != "outlook_web":
        gmail = str(getattr(settings, "gmail_address", "") or "").strip()
        if gmail and "@" in gmail and not str(getattr(settings, "outlook_send_account", "") or "").strip():
            return gmail
    return None


# ---------------------------------------------------------------------------
# Pure HTML analysis & deterministic control choice (no model)
# ---------------------------------------------------------------------------

_NEG_CONFIRMED_RE = re.compile(
    r"\b(?:not(?:\s+been)?|never|haven't\s+been|has\s+not\s+been|have\s+not\s+been|failed\s+to|unable\s+to|"
    r"could\s+not|cannot|error|still)\s+(?:unsubscrib\w*|subscrib\w*|opt(?:ed)?\s+out|remov\w*)"
    r"|未取消訂閱|未取消订阅|取消訂閱失敗|取消订阅失败|無法取消訂閱|无法取消订阅|未能退訂|未能退订|退訂失敗|退订失败",
    re.I,
)

_CONFIRMED_RE = re.compile(
    r"\byou(?:\s+have\s+been|\s+are|'re)(?:\s+now|\s+successfully)?\s+unsubscribed\b"
    r"|\bsuccessfully\s+unsubscribed\b|\bunsubscribed\s+successfully\b"
    r"|\balready\s+unsubscribed\b|\balready\s+opted\s+out\b"
    r"|\byou(?:\s+are|'re)\s+already\s+off\s+(?:our|this|the)\s+(?:mailing\s+)?list\b"
    r"|\bwe(?:'ve|\s+have)\s+unsubscribed\s+you\b"
    r"|\byou(?:'ve|\s+have)\s+opted\s+out\b"
    r"|\bopt[- ]?out\s+(?:confirmed|complete|completed|successful)\b"
    r"|\byou\s+will\s+no\s+longer\s+receive\s+(?:these|our|this|any|marketing|promotional|newsletter|\s)*"
    r"(?:emails|e-mails|messages|newsletters|updates)\b"
    r"|\b(?:removed|unsubscribed)\s+(?:you|your\s+(?:email(?:\s+address)?|address))\s+from\s+(?:our|this|the)\s+"
    r"(?:mailing\s+)?list\b"
    r"|\byour\s+(?:email(?:\s+address)?|address)\s+(?:has\s+been|is)\s+(?:unsubscribed|opted\s+out|removed)\b"
    r"|\bsubscription\s+(?:has\s+been\s+|is\s+)?cancel(?:l)?ed\b"
    r"|已取消訂閱|已取消订阅|取消訂閱成功|取消订阅成功|成功取消訂閱|成功取消订阅"
    r"|已經取消訂閱|已经取消订阅|已退訂|已退订|退訂成功|退订成功|成功退訂|成功退订|已經退訂|已经退订"
    r"|已將你從.{0,12}(?:名單|列表)中移除|已将你从.{0,12}(?:名单|列表)中移除"
    r"|不再收到.{0,12}(?:電郵|郵件|邮件|電子報|电子报|推廣|推广)"
    r"|你已退出|您已退出|已經退出|已经退出",
    re.I,
)

_CAPTCHA_HTML_RE = re.compile(
    r"g-recaptcha|h-captcha|cf-turnstile|recaptcha/api|hcaptcha\.com|challenges\.cloudflare\.com/turnstile|"
    r"data-sitekey\s*=",
    re.I,
)
_CAPTCHA_TEXT_RE = re.compile(
    r"\b(?:recaptcha|hcaptcha|turnstile|captcha|verify\s+(?:that\s+)?you(?:'re|\s+are)\s+human|"
    r"i(?:'m|\s+am)\s+not\s+a\s+robot|security\s+check|human\s+verification)\b|"
    r"人機驗證|人机验证|請完成驗證|请完成验证|我不是機械人|我不是机器人|安全驗證|安全验证",
    re.I,
)
_PAYMENT_TEXT_RE = re.compile(
    r"\b(?:credit\s+card|debit\s+card|card\s+number|cvv|cvc|billing\s+(?:address|info|details)|"
    r"payment\s+(?:method|details|info|required)|pay\s+now|complete\s+payment|checkout|bank\s+account|"
    r"enter\s+your\s+card)\b|"
    r"信用卡|付款方式|繳費|缴费|結帳|结账|銀行戶口|銀行帳戶|银行账户|立即付款",
    re.I,
)
_LOGIN_WALL_TEXT_RE = re.compile(
    r"\b(?:sign\s+in\s+to\s+(?:continue|unsubscribe|manage|access)|"
    r"log\s+in\s+to\s+(?:continue|unsubscribe|manage|access)|"
    r"please\s+(?:sign|log)\s+in|must\s+(?:sign|log)\s+in|"
    r"enter\s+your\s+password|one[- ]time\s+(?:password|code)|verification\s+code|2fa\s+code|mfa\s+code)\b|"
    r"請先登入|请先登录|登入後繼續|登录后继续|登入以管理|登录以管理|輸入密碼|输入密码|驗證碼|验证码",
    re.I,
)

_FORBID_RE = re.compile(
    r"\b(?:keep\s+me\s+subscribed|stay\s+subscribed|remain\s+subscribed|"
    r"don'?t\s+unsubscribe|do\s+not\s+unsubscribe|undo\s+unsubscribe|cancel\s+unsubscribe|"
    r"keep\s+receiving|keep\s+my\s+subscription|"
    r"resubscribe|re-subscribe|subscribe\s+again|subscribe\s+now|turn\s+on|enable\s+all|"
    r"no,?\s+thanks|never\s*mind|go\s+back|back\s+to|return\s+to|"
    r"delete\s+(?:my\s+)?account|close\s+(?:my\s+)?account|cancel\s+(?:my\s+)?account|deactivate|remove\s+(?:my\s+)?account|"
    r"sign\s*in|log\s*in|login|sign\s*out|log\s*out|password|"
    r"checkout|pay\s+now|payment|billing|refund|purchase|my\s+orders?|view\s+orders?|cancel\s+(?:my\s+)?order|"
    r"account\s+settings?|manage\s+account|privacy\s+policy|terms\s+of\s+(?:use|service)|"
    r"cookie|accept\s+all|download)\b|"
    r"保持訂閱|保持订阅|繼續訂閱|继续订阅|重新訂閱|重新订阅|不要取消|唔好取消|取消退訂|取消退订|取消取消訂閱|取消取消订阅|撤銷|撤销|"
    r"刪除帳戶|删除账户|刪除帳號|删除账号|註銷帳戶|注销账户|"
    r"登入|登录|登出|付款|繳費|缴费|訂單|订单|密碼|密码|隱私|私隱|條款|条款|返回",
    re.I,
)

_ALL_EMAILS_RE = re.compile(
    r"\b(?:unsubscribe\s+from\s+all|opt[- ]?out\s+(?:of|from)\s+all|stop\s+all\s+(?:emails|messages|newsletters)|"
    r"all\s+(?:emails|e-mails|newsletters|communications|marketing|promotions|promotional\s+emails|mailing\s+lists))\b|"
    r"全部(?:電郵|郵件|邮件|取消|退訂|退订|電子報|电子报)|所有(?:電郵|郵件|邮件|電子報|电子报)|"
    r"取消全部|退訂全部|退订全部",
    re.I,
)

_SCORE_3_RE = re.compile(
    r"\b(?:confirm\s+unsubscribe|yes,?\s+unsubscribe(?:\s+me)?|unsubscribe\s+me|unsubscribe\s+from\s+all|"
    r"unsubscribe\s+now|opt[- ]?out\s+(?:of|from)\s+all|opt[- ]?out\s+now|"
    r"remove\s+me\s+from\s+(?:this|the|all)\s+(?:mailing\s+)?lists?|stop\s+all\s+emails)\b|"
    r"確認取消訂閱|确认取消订阅|確定取消訂閱|确定取消订阅|確認退訂|确认退订|確定退訂|确定退订|"
    r"取消全部訂閱|取消全部订阅|確定退出|确定退出",
    re.I,
)
_SCORE_2_RE = re.compile(
    r"\b(?:unsubscribe|opt[- ]?out|leave\s+(?:this\s+)?list|cancel\s+subscription|"
    r"stop\s+(?:receiving\s+)?(?:these|our|marketing|promotional)?\s*emails)\b|"
    r"取消訂閱|取消订阅|退訂|退订|退出名單|退出列表",
    re.I,
)
_SCORE_1_RE = re.compile(
    r"\b(?:confirm|yes|submit|save\s+changes|done|apply)\b|"
    r"確認|确认|確定|确定|提交|儲存|保存|完成",
    re.I,
)
_PREFS_SUBMIT_RE = re.compile(
    r"\b(?:save\s+preferences|update\s+preferences)\b|更新偏好",
    re.I,
)

_EMAIL_FIELD_RE = re.compile(r"\b(?:e[- ]?mail(?:\s+address)?)\b|電郵|郵箱|电邮|邮箱", re.I)
_SENSITIVE_FIELD_RE = re.compile(
    r"\b(?:password|passwd|passcode|otp|2fa|mfa|pin|code|cvv|cvc|card|credit|bank|phone|mobile|tel|"
    r"hkid|passport|ssn)\b|密碼|密码|驗證碼|验证码|電話|电话|信用卡|銀行|银行|身份證|身份证",
    re.I,
)


class _LabelParser(HTMLParser):
    """Extract `<label for=...>`, wrapping `<label>`, `checked` and `disabled` flags for inputs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.labels_by_for: dict[str, str] = {}
        self.input_meta: list[dict[str, Any]] = []
        self._in_label: str | None = None
        self._label_buf: list[str] = []
        self._label_inputs: list[int] = []
        self._skip: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        t = tag.lower()
        a = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if t in ("script", "style", "noscript", "template", "svg"):
            self._skip.append(t)
            return
        if self._skip:
            return
        if t == "label":
            self._in_label = a.get("for") or ""
            self._label_buf = []
            self._label_inputs = []
        elif t == "input":
            itype = (a.get("type") or "text").lower()
            if itype == "hidden":
                return
            info = {
                "id": a.get("id") or "",
                "name": a.get("name") or "",
                "type": itype,
                "checked": "checked" in a,
                "disabled": "disabled" in a,
                "label": "",
            }
            idx = len(self.input_meta)
            self.input_meta.append(info)
            if self._in_label is not None:
                self._label_inputs.append(idx)

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_label is not None:
            self._label_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip:
            if t == self._skip[-1]:
                self._skip.pop()
            return
        if t == "label" and self._in_label is not None:
            txt = " ".join("".join(self._label_buf).split())
            if txt:
                if self._in_label:
                    self.labels_by_for[self._in_label] = txt
                for idx in self._label_inputs:
                    self.input_meta[idx]["label"] = txt
            self._in_label = None
            self._label_buf = []
            self._label_inputs = []


def _parse_input_meta(html: str) -> list[dict[str, Any]]:
    cleaned, _f, _h = strip_hidden_content(html or "")
    p = _LabelParser()
    try:
        p.feed(cleaned)
        p.close()
    except Exception:  # noqa: BLE001
        pass
    for info in p.input_meta:
        if not info["label"] and info["id"] and info["id"] in p.labels_by_for:
            info["label"] = p.labels_by_for[info["id"]]
    return p.input_meta


def _enrich_controls(controls: list[InteractiveControl], html: str) -> tuple[list[InteractiveControl], dict[int, dict[str, Any]]]:
    """Attach `<label>` text, `checked`, and `disabled` flags from HTML to `observe_html` controls."""
    input_meta = _parse_input_meta(html)
    meta_by_n: dict[int, dict[str, Any]] = {}
    i = 0
    out: list[InteractiveControl] = []
    for c in controls:
        if c.tag == "input" and i < len(input_meta):
            m = input_meta[i]
            i += 1
            meta_by_n[c.n] = m
            if m["label"] and (not c.label or c.label in (c.name, c.type_attr, c.kind)):
                c = InteractiveControl(**{**c.__dict__, "label": m["label"][:80]})
        out.append(c)
    return out, meta_by_n


def detect_stop_reason(html: str, visible_text: str, *, has_password: bool = False) -> str | None:
    """Return a stop reason if the page asks for login/password, captcha, or payment."""
    if has_password:
        return "login_required"
    cleaned, _f, _h = strip_hidden_content(html or "")
    if _CAPTCHA_HTML_RE.search(cleaned) or _CAPTCHA_TEXT_RE.search(visible_text or ""):
        return "captcha"
    if _PAYMENT_TEXT_RE.search(visible_text or ""):
        return "payment_page"
    if _LOGIN_WALL_TEXT_RE.search(visible_text or ""):
        return "login_required"
    return None


def is_confirmed_text(text: str) -> bool:
    """True only when the page clearly confirms unsubscribe / opt-out, without negation."""
    norm = " ".join((text or "").split())
    if not norm:
        return False
    if _NEG_CONFIRMED_RE.search(norm):
        return False
    return bool(_CONFIRMED_RE.search(norm))


def _is_forbidden(label: str) -> bool:
    return bool(_FORBID_RE.search(label or ""))


def _button_score(c: InteractiveControl, *, allow_confirm: bool, allow_prefs: bool = False) -> int:
    text = f"{c.label} {c.name}".strip()
    if _is_forbidden(text):
        return 0
    if _SCORE_3_RE.search(text):
        return 3
    if _SCORE_2_RE.search(text):
        return 2
    if allow_prefs and _PREFS_SUBMIT_RE.search(text):
        return 1
    if allow_confirm and _SCORE_1_RE.search(text):
        return 1
    return 0


def choose_action(
    url: str,
    html: str,
    *,
    title: str = "",
    visible_text: str | None = None,
    recipient_email: str | None = None,
    email_filled: bool = False,
    all_emails_selected: bool = False,
    pressed_count: int = 0,
    clicked_keys: set[tuple[str, str, int]] | None = None,
) -> PlannedAction | Literal["confirmed"]:
    """Inspect one page and return either `"confirmed"` or the single next safe `PlannedAction`."""
    obs = observe_html(url, html)
    text = visible_text if visible_text is not None else obs.text
    combined_text = f"{title or obs.title}\n{text}".strip()

    # Check stop conditions first (password, captcha, payment, login wall).
    stop_reason = detect_stop_reason(html, combined_text, has_password=obs.has_password)
    if stop_reason is not None:
        return PlannedAction(kind="stop", status=STATUS_NEEDS_YOU, reason=stop_reason)

    # Check confirmation text (both on the first page and after presses).
    if is_confirmed_text(combined_text):
        return "confirmed"

    controls, meta_by_n = _enrich_controls(obs.controls, html)
    clicked = clicked_keys or set()

    # Check for sensitive input fields (code/OTP/card/phone) -> needs_you.
    email_fields: list[InteractiveControl] = []
    for c in controls:
        if c.kind != "input":
            continue
        m = meta_by_n.get(c.n, {})
        if m.get("disabled"):
            continue
        t = (c.type_attr or "").lower()
        lbl = f"{c.label} {c.name}".strip()
        if t in ("password", "file"):
            return PlannedAction(kind="stop", status=STATUS_NEEDS_YOU, reason="login_required")
        if _SENSITIVE_FIELD_RE.search(lbl):
            return PlannedAction(kind="stop", status=STATUS_NEEDS_YOU, reason="sensitive_field")
        if t == "email" or _EMAIL_FIELD_RE.search(lbl):
            email_fields.append(c)

    # 1. If there is an email field and we haven't filled it yet.
    if email_fields and not email_filled:
        if len(email_fields) > 1:
            return PlannedAction(kind="stop", status=STATUS_NEEDS_YOU, reason="ambiguous_controls")
        if not recipient_email:
            return PlannedAction(kind="stop", status=STATUS_NEEDS_YOU, reason="email_needed")
        return PlannedAction(kind="fill_email", control=email_fields[0], value=recipient_email)

    # 2. If there is an "all emails" / "unsubscribe from all" checkbox or radio, select it first.
    all_choices: list[InteractiveControl] = []
    for c in controls:
        if c.kind not in ("checkbox", "radio"):
            continue
        m = meta_by_n.get(c.n, {})
        if m.get("disabled") or m.get("checked"):
            continue
        key = (c.kind, c.label, c.occurrence)
        if key in clicked:
            continue
        lbl = f"{c.label} {c.name}".strip()
        if _ALL_EMAILS_RE.search(lbl) and not _is_forbidden(lbl):
            all_choices.append(c)
    if all_choices and not all_emails_selected:
        if len(all_choices) > 1:
            return PlannedAction(kind="stop", status=STATUS_NEEDS_YOU, reason="ambiguous_controls")
        return PlannedAction(kind="select_all", control=all_choices[0])

    # 3. Pick the highest-scoring safe button or link.
    allow_confirm = pressed_count > 0 or all_emails_selected or email_filled
    scored: list[tuple[int, InteractiveControl]] = []
    for c in controls:
        if c.kind not in ("button", "link"):
            continue
        key = (c.kind, c.label, c.occurrence)
        if key in clicked:
            continue
        sc = _button_score(c, allow_confirm=allow_confirm, allow_prefs=all_emails_selected)
        if sc > 0:
            scored.append((sc, c))
    if not scored:
        return PlannedAction(kind="stop", status=STATUS_NEEDS_YOU, reason="unclear_page")
    top = max(sc for sc, _ in scored)
    best = [c for sc, c in scored if sc == top]
    if len(best) > 1:
        return PlannedAction(kind="stop", status=STATUS_NEEDS_YOU, reason="ambiguous_controls")
    return PlannedAction(kind="press", control=best[0])


# ---------------------------------------------------------------------------
# Code-written replies (NEVER say "unsubscribed" without status == "confirmed")
# ---------------------------------------------------------------------------

_REASON_TEXT = {
    "en": {
        "login_required": "the page asked you to sign in or enter a password",
        "captcha": "the page showed a captcha",
        "payment_page": "the page asked for payment details",
        "sensitive_field": "the page asked for a code or personal detail",
        "email_needed": "the page asked for your email address and I'm not sure which address received the mail",
        "ambiguous_controls": "there were two similar buttons and I didn't guess",
        "unclear_page": "I couldn't find a clear unsubscribe button",
        "chrome_missing": "Google Chrome is not installed on this PC",
        "mailto_only": "this sender only gave an email address to leave the list",
        "no_link": "no unsubscribe link was found in their mail",
        "not_https": "the link is not https",
        "blocked_port": "the link uses an unusual port",
        "local_or_private_host": "the link points to a local address",
        "private_ip": "the link points to a private or local network address",
        "lookalike_host": "the link looks like an imitation website",
        "phishing_warning": "the link failed phishing checks",
        "dns_failed": "the site address could not be looked up",
        "invalid_url": "the link was invalid",
        "offline_mode": "Offline mode is on",
        "sandbox_disabled": "this is off in the public sandbox",
        "stopped": "you stopped it",
        "timeout": "the page took too long",
        "too_many_pages": "it went through too many pages",
        "too_many_presses": "it needed too many steps",
        "browser_error": "the browser hit an error",
        "course_sender": "this sender has sent course mail, so I won't hide or unsubscribe from them",
        "not_on_list": "that sender is not on the promo list any more",
        "skip_list_full": "the skip list is full (50 senders)",
    },
    "zh-HK": {
        "login_required": "呢個頁面要你登入或者輸入密碼",
        "captcha": "呢個頁面有驗證碼／人機驗證",
        "payment_page": "呢個頁面問你付款資料",
        "sensitive_field": "呢個頁面問你驗證碼或個人資料",
        "email_needed": "呢個頁面要你輸入電郵地址，但我唔肯定係邊個地址收到呢封信",
        "ambiguous_controls": "有兩個差唔多嘅掣，所以我冇亂撳",
        "unclear_page": "搵唔到清楚嘅取消訂閱掣",
        "chrome_missing": "呢部電腦未安裝 Google Chrome",
        "mailto_only": "寄件人只係提供咗電郵地址去退出名單",
        "no_link": "呢封信入面搵唔到取消訂閱連結",
        "not_https": "條連結唔係 https",
        "blocked_port": "條連結用咗唔尋常嘅連接埠",
        "local_or_private_host": "條連結指向本地地址",
        "private_ip": "條連結指向內部或本地網絡地址",
        "lookalike_host": "條連結似係冒認網站",
        "phishing_warning": "條連結未通過釣魚檢查",
        "dns_failed": "搵唔到呢個網站地址",
        "invalid_url": "條連結無效",
        "offline_mode": "而家開咗離線模式",
        "sandbox_disabled": "公開示範模式唔會開呢類網頁",
        "stopped": "你叫咗停",
        "timeout": "頁面等得太耐",
        "too_many_pages": "轉咗太多頁",
        "too_many_presses": "需要太多步驟",
        "browser_error": "瀏覽器出錯",
        "course_sender": "呢個寄件人曾經寄過課程電郵，所以我唔會隱藏或者退訂",
        "not_on_list": "呢個寄件人已經唔喺推廣寄件人清單入面",
        "skip_list_full": "隱藏清單已經滿咗（50 個寄件人）",
    },
}

_UNDO_NOTE = {
    "en": "Leaving a list cannot be undone here; the local hide rule can.",
    "zh-HK": "退出名單唔可以喺呢度還原；本地隱藏規則可以喺設定入面還原。",
}


def format_reply(result: UnsubscribeResult, *, lang: Literal["en", "zh-HK"] = "en") -> str:
    """Honest, code-written reply. Never says 'unsubscribed' unless status == 'confirmed'."""
    zh = lang == "zh-HK"
    reasons = _REASON_TEXT["zh-HK" if zh else "en"]
    why = reasons.get(result.reason, result.reason or ("出錯" if zh else "an error occurred"))
    host_part = f" ({result.host})" if result.host else ""
    note = _UNDO_NOTE["zh-HK" if zh else "en"]
    if result.reason in ("course_sender", "not_on_list", "skip_list_full"):
        return f"未做任何改動：{why}。" if zh else f"Nothing changed: {why}."
    if result.status == STATUS_CONFIRMED:
        if zh:
            return f"已隱藏 {result.sender} 嘅電郵，網站{host_part}確認咗你已取消訂閱。{note}"
        return f"Hidden locally and unsubscribed from {result.sender}: the page{host_part} confirmed it. {note}"
    if result.status == STATUS_PRESSED:
        if zh:
            return f"已隱藏 {result.sender} 嘅電郵。我撳咗網站{host_part}嘅退訂掣，但頁面冇確認你已經離開名單。{note}"
        return (f"Hidden locally. I pressed the button on {result.host or 'the page'} for {result.sender}, "
                f"but the page did not confirm that you were removed from the list. {note}")
    if result.status == STATUS_NEEDS_YOU:
        if result.reason == "mailto_only" and result.unsubscribe_mailto:
            if zh:
                return (f"已隱藏 {result.sender} 嘅電郵。要退出名單，請你自己用 Outlook 寄電郵俾 "
                        f"{result.unsubscribe_mailto}。{note}")
            return (f"Hidden locally. To leave the list, send an unsubscribe email to "
                    f"{result.unsubscribe_mailto} from Outlook. {note}")
        if zh:
            return f"已隱藏 {result.sender} 嘅電郵，但離開名單要你自己完成（{why}）。{note}"
        return f"Hidden locally, but leaving {result.sender}'s list needs you ({why}). {note}"
    if result.status == STATUS_UNSAFE:
        if zh:
            return f"已隱藏 {result.sender} 嘅電郵，但冇打開網站{host_part}，因為{why}。{note}"
        return f"Hidden locally. I did not open the page{host_part} for {result.sender} because {why}. {note}"
    if zh:
        return f"已隱藏 {result.sender} 嘅電郵，但未能完成退訂流程（{why}）。{note}"
    return f"Hidden locally, but I could not finish leaving {result.sender}'s list ({why}). {note}"


def format_batch_reply(results: list[UnsubscribeResult], *, lang: Literal["en", "zh-HK"] = "en") -> str:
    """One concise summary for 'unsubscribe from all promo mail'."""
    zh = lang == "zh-HK"
    if not results:
        return "最近 30 日冇未決定嘅推廣寄件人。" if zh else "No undecided promo senders in the last 30 days."
    counts = {STATUS_CONFIRMED: 0, STATUS_PRESSED: 0, STATUS_NEEDS_YOU: 0, STATUS_UNSAFE: 0, STATUS_FAILED: 0}
    lines: list[str] = []
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
        host_txt = f" ({r.host})" if r.host else ""
        if r.status == STATUS_CONFIRMED:
            lines.append(f"• {r.sender}{host_txt}: " + ("已確認取消訂閱" if zh else "confirmed unsubscribed"))
        elif r.status == STATUS_PRESSED:
            lines.append(f"• {r.sender}{host_txt}: " + ("已撳掣，但頁面冇確認" if zh else "button pressed, page did not confirm"))
        elif r.status == STATUS_NEEDS_YOU:
            why = _REASON_TEXT["zh-HK" if zh else "en"].get(r.reason, r.reason)
            lines.append(f"• {r.sender}{host_txt}: " + (f"要你自己處理（{why}）" if zh else f"needs you ({why})"))
        elif r.status == STATUS_UNSAFE:
            why = _REASON_TEXT["zh-HK" if zh else "en"].get(r.reason, r.reason)
            lines.append(f"• {r.sender}{host_txt}: " + (f"已拒絕打開（{why}）" if zh else f"blocked as unsafe ({why})"))
        else:
            why = _REASON_TEXT["zh-HK" if zh else "en"].get(r.reason, r.reason)
            lines.append(f"• {r.sender}{host_txt}: " + (f"未能完成（{why}）" if zh else f"failed ({why})"))
    if zh:
        head = (f"處理咗 {len(results)} 個推廣寄件人："
                f"{counts[STATUS_CONFIRMED]} 個確認取消訂閱、"
                f"{counts[STATUS_PRESSED]} 個已撳掣但未確認、"
                f"{counts[STATUS_NEEDS_YOU]} 個要你自己處理、"
                f"{counts[STATUS_UNSAFE]} 個唔安全已略過、"
                f"{counts[STATUS_FAILED]} 個失敗。")
    else:
        head = (f"Checked {len(results)} promo sender(s): "
                f"{counts[STATUS_CONFIRMED]} confirmed, "
                f"{counts[STATUS_PRESSED]} pressed (not confirmed), "
                f"{counts[STATUS_NEEDS_YOU]} needs you, "
                f"{counts[STATUS_UNSAFE]} unsafe, "
                f"{counts[STATUS_FAILED]} failed.")
    note = _UNDO_NOTE["zh-HK" if zh else "en"]
    return "\n".join([head, *lines, note])


# ---------------------------------------------------------------------------
# Isolated Playwright runner (temporary empty profile, NEVER Agent Chrome)
# ---------------------------------------------------------------------------


def _remove_profile(profile_dir: Path) -> None:
    for _ in range(3):
        if not profile_dir.exists():
            return
        shutil.rmtree(profile_dir, ignore_errors=True)
        if not profile_dir.exists():
            return
        time.sleep(0.1)


def _stopped() -> bool:
    token = OWNER_STOP.get()
    return token is not None and token.is_cancelled()


def _css_attr(val: str) -> str:
    return val.replace("\\", "\\\\").replace('"', '\\"')


def _locate_control(page: Any, c: InteractiveControl) -> Any:
    """Locate one control on the live page using Playwright's accessible role/label matchers."""
    if c.kind == "button":
        loc = page.get_by_role("button", name=c.label, exact=True)
        if loc.count() == 0:
            loc = page.get_by_role("button", name=c.label)
        return loc.nth(c.occurrence) if loc.count() > c.occurrence else loc.first
    if c.kind == "link":
        loc = page.get_by_role("link", name=c.label, exact=True)
        if loc.count() == 0:
            loc = page.get_by_role("link", name=c.label)
        return loc.nth(c.occurrence) if loc.count() > c.occurrence else loc.first
    if c.kind in ("checkbox", "radio"):
        role = c.kind
        loc = page.get_by_role(role, name=c.label, exact=True)
        if loc.count() == 0 and c.name:
            loc = page.locator(f'input[type="{role}"][name="{_css_attr(c.name)}"]')
        return loc.nth(c.occurrence) if loc.count() > c.occurrence else loc.first
    # Email input
    loc = page.locator('input[type="email"]:visible')
    if loc.count() == 0 and c.name:
        loc = page.locator(f'input[name="{_css_attr(c.name)}"]:visible')
    return loc.first


def _run_playwright_unsubscribe(
    *,
    url: str,
    sender: str,
    meta_json: str | None,
    recipient_email: str | None,
    chrome_path: Path,
    profile_dir: Path,
    resolver: RESOLVER_FN,
    deadline: float,
) -> UnsubscribeResult:
    """Run inside `BrowserWorker`'s dedicated thread with a temporary empty Chrome profile."""
    from playwright.sync_api import sync_playwright

    pw = None
    context = None
    blocked: dict[str, str | None] = {"host": None, "reason": None}
    last_host = _host_of(url)
    pages_seen = 0
    presses = 0
    email_filled = False
    all_emails_selected = False
    clicked: set[tuple[str, str, int]] = set()

    def remaining_ms(cap_s: float = STEP_TIMEOUT_S) -> int:
        left = min(cap_s, max(0.5, deadline - time.monotonic()))
        return int(left * 1000)

    def handle_route(route: Any) -> None:
        req = route.request
        r_url = req.url
        is_nav = bool(req.is_navigation_request()) or req.resource_type in ("document", "sub_frame")
        if is_nav:
            ok, h, reason = check_unsubscribe_url(r_url, sender=sender, meta_json=meta_json, resolver=resolver)
            if not ok:
                if blocked["reason"] is None:
                    blocked["host"] = h
                    blocked["reason"] = reason
                route.abort("blockedbyclient")
                return
        else:
            if not _check_subresource_url(r_url, resolver=resolver):
                route.abort("blockedbyclient")
                return
        route.continue_()

    try:
        pw = sync_playwright().start()
        context = pw.chromium.launch_persistent_context(
            str(profile_dir),
            executable_path=str(chrome_path),
            headless=True,
            accept_downloads=False,
            args=[
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-sync",
                "--disable-background-networking",
                "--disable-component-update",
            ],
        )
        context.on("page", lambda extra: extra.close())
        context.route("**/*", handle_route)
        page = context.pages[0] if context.pages else context.new_page()
        page.on("popup", lambda extra: extra.close())
        page.on("download", lambda dl: dl.cancel())

        def on_response(resp: Any) -> None:
            addr_fn = getattr(resp, "server_addr", None)
            if callable(addr_fn):
                try:
                    info = addr_fn()
                except Exception:  # noqa: BLE001
                    info = None
                ip_str = info.get("ipAddress") if isinstance(info, dict) else None
                if ip_str and live_scout._is_forbidden_ip(ip_str) and blocked["reason"] is None:
                    blocked["host"] = _host_of(getattr(resp, "url", "") or url) or last_host
                    blocked["reason"] = "private_address"
            if resp.status in (301, 302, 303, 307, 308):
                loc = (resp.headers or {}).get("location")
                if loc:
                    from urllib.parse import urljoin

                    target = urljoin(resp.url, loc)
                    ok, h, reason = check_unsubscribe_url(target, sender=sender, meta_json=meta_json, resolver=resolver)
                    if not ok and blocked["reason"] is None:
                        blocked["host"] = h
                        blocked["reason"] = reason

        page.on("response", on_response)

        if _stopped():
            return UnsubscribeResult(sender, STATUS_FAILED, host=last_host, reason="stopped", skip_saved=True)

        # Open the verified initial URL.
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=remaining_ms())
        except Exception:  # noqa: BLE001 - blocked redirect or navigation error handled below
            if blocked["reason"] is not None:
                return UnsubscribeResult(
                    sender, STATUS_UNSAFE, host=blocked["host"] or last_host, reason=blocked["reason"] or "phishing_warning",
                    pages=pages_seen, presses=presses, skip_saved=True, link_warning=True,
                )
            return UnsubscribeResult(
                sender, STATUS_FAILED, host=last_host, reason="browser_error",
                pages=pages_seen, presses=presses, skip_saved=True,
            )

        if blocked["reason"] is not None:
            return UnsubscribeResult(
                sender, STATUS_UNSAFE, host=blocked["host"] or last_host, reason=blocked["reason"] or "phishing_warning",
                pages=pages_seen, presses=presses, skip_saved=True, link_warning=True,
            )

        last_url = ""
        for _step in range(MAX_PAGES + MAX_PRESSES + 2):
            if _stopped():
                return UnsubscribeResult(sender, STATUS_FAILED, host=last_host, reason="stopped",
                                         pages=pages_seen, presses=presses, skip_saved=True)
            if time.monotonic() >= deadline:
                return UnsubscribeResult(sender, STATUS_FAILED, host=last_host, reason="timeout",
                                         pages=pages_seen, presses=presses, skip_saved=True)
            cur_url = page.url or url
            ok, h, reason = check_unsubscribe_url(cur_url, sender=sender, meta_json=meta_json, resolver=resolver)
            if not ok:
                return UnsubscribeResult(sender, STATUS_UNSAFE, host=h or last_host, reason=reason,
                                         pages=pages_seen, presses=presses, skip_saved=True, link_warning=True)
            last_host = h or last_host
            if cur_url != last_url:
                pages_seen += 1
                last_url = cur_url
                if pages_seen > MAX_PAGES:
                    return UnsubscribeResult(
                        sender, STATUS_PRESSED if presses > 0 else STATUS_FAILED,
                        host=last_host, reason="too_many_pages", pages=pages_seen - 1, presses=presses, skip_saved=True,
                    )

            html = page.content()
            title = page.title()
            visible_text = page.inner_text("body") if page.locator("body").count() else ""
            action = choose_action(
                cur_url,
                html,
                title=title,
                visible_text=visible_text,
                recipient_email=recipient_email,
                email_filled=email_filled,
                all_emails_selected=all_emails_selected,
                pressed_count=presses,
                clicked_keys=clicked,
            )
            if action == "confirmed":
                return UnsubscribeResult(
                    sender, STATUS_CONFIRMED, host=last_host, reason="confirmed",
                    pages=pages_seen, presses=presses, skip_saved=True,
                )
            if action.kind == "stop":
                status = STATUS_PRESSED if (presses > 0 and action.reason == "unclear_page") else action.status
                return UnsubscribeResult(
                    sender, status, host=last_host, reason=action.reason,
                    pages=pages_seen, presses=presses, skip_saved=True,
                    unsubscribe_url=url if status == STATUS_NEEDS_YOU else None,
                )

            assert action.control is not None
            if action.kind == "fill_email":
                _locate_control(page, action.control).fill(action.value, timeout=remaining_ms(5.0))
                email_filled = True
                continue

            if presses >= MAX_PRESSES:
                return UnsubscribeResult(
                    sender, STATUS_PRESSED, host=last_host, reason="too_many_presses",
                    pages=pages_seen, presses=presses, skip_saved=True,
                )

            clicked.add((action.control.kind, action.control.label, action.control.occurrence))
            loc = _locate_control(page, action.control)
            if action.kind == "select_all":
                loc.check(timeout=remaining_ms(5.0)) if action.control.kind == "checkbox" else loc.click(timeout=remaining_ms(5.0))
                all_emails_selected = True
                presses += 1
                continue

            # action.kind == "press"
            loc.click(timeout=remaining_ms(10.0))
            presses += 1
            time.sleep(SETTLE_S)
            if blocked["reason"] is not None:
                return UnsubscribeResult(
                    sender, STATUS_UNSAFE, host=blocked["host"] or last_host, reason=blocked["reason"] or "phishing_warning",
                    pages=pages_seen, presses=presses, skip_saved=True, link_warning=True,
                )

        return UnsubscribeResult(
            sender, STATUS_PRESSED if presses > 0 else STATUS_NEEDS_YOU,
            host=last_host, reason="too_many_presses" if presses > 0 else "unclear_page",
            pages=pages_seen, presses=presses, skip_saved=True,
        )
    finally:
        if context is not None:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass
        if pw is not None:
            try:
                pw.stop()
            except Exception:  # noqa: BLE001
                pass


def run_unsubscribe(
    *,
    url: str,
    sender: str,
    meta_json: str | None = None,
    recipient_email: str | None = None,
    settings: Any = None,
    allow_network: bool = True,
    resolver: RESOLVER_FN = live_scout._resolve_public_ip,
    browser_runner: Callable[..., UnsubscribeResult] | None = None,
    skip_saved: bool = True,
    timeout_s: float = TIMEOUT_S,
) -> UnsubscribeResult:
    """Validate and run one isolated unsubscribe session. Always deletes the temporary profile."""
    if not allow_network:
        return UnsubscribeResult(sender, STATUS_FAILED, host=None, reason="sandbox_disabled", skip_saved=skip_saved)
    if settings is not None and bool(getattr(settings, "offline_mode", False)):
        return UnsubscribeResult(sender, STATUS_FAILED, host=None, reason="offline_mode", skip_saved=skip_saved)
    if _stopped():
        return UnsubscribeResult(sender, STATUS_FAILED, host=None, reason="stopped", skip_saved=skip_saved)

    ok, host, reason = check_unsubscribe_url(url, sender=sender, meta_json=meta_json, resolver=resolver)
    if not ok:
        log.info("unsubscribe refused sender_len=%d host=%s reason=%s", len(sender), host or "", reason)
        return UnsubscribeResult(sender, STATUS_UNSAFE, host=host, reason=reason, skip_saved=skip_saved,
                                 link_warning=True)

    chrome_path: Path | None = None
    if browser_runner is None:
        configured = str(getattr(settings, "chrome_path", "") or "") if settings is not None else ""
        chrome_path = chrome_launcher.find_chrome(configured)
        if chrome_path is None:
            return UnsubscribeResult(sender, STATUS_NEEDS_YOU, host=host, reason="chrome_missing",
                                     skip_saved=skip_saved, unsubscribe_url=url)

    profile_dir = Path(tempfile.mkdtemp(prefix="secretary-unsub-"))
    deadline = time.monotonic() + float(timeout_s)
    try:
        if browser_runner is not None:
            return browser_runner(
                url=url,
                sender=sender,
                meta_json=meta_json,
                recipient_email=recipient_email,
                profile_dir=profile_dir,
                resolver=resolver,
                deadline=deadline,
            )
        worker = BrowserWorker()
        try:
            assert chrome_path is not None
            return worker.run(
                lambda: _run_playwright_unsubscribe(
                    url=url,
                    sender=sender,
                    meta_json=meta_json,
                    recipient_email=recipient_email,
                    chrome_path=chrome_path,
                    profile_dir=profile_dir,
                    resolver=resolver,
                    deadline=deadline,
                ),
                timeout_s=max(1.0, float(timeout_s) + 5.0),
            )
        except BrowserStuckError:
            return UnsubscribeResult(sender, STATUS_FAILED, host=host, reason="timeout", skip_saved=skip_saved)
        finally:
            worker.finish()
    except Exception as exc:  # noqa: BLE001 - type name only: never log URL or page text
        log.warning("unsubscribe error: %s", type(exc).__name__)
        return UnsubscribeResult(sender, STATUS_FAILED, host=host, reason="browser_error", skip_saved=skip_saved)
    finally:
        _remove_profile(profile_dir)
