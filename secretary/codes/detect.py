"""Pure deterministic verification code detection and redaction (no network, no LLM).

Rules:
- Requires a verification-code keyword (English, Traditional Chinese, Simplified Chinese) close to the code.
- Accepts 4-8 digits, digits split by one space or hyphen (`123 456`, `123-456`), and short mixed codes
  (`G-123456`, `ABC-123`) containing at least one digit.
- Rejects years, dates, times, currency amounts, phone numbers, order/invoice/tracking/student numbers,
  and university course codes (e.g. `ABCT2326`).
- Picks the candidate closest to a code keyword; if two distinct candidates tie, returns None.
- Extracts stated expiry (e.g. "valid for 5 minutes", "10分鐘內有效").
- `hide_codes(subject, body)` replaces detected codes with `[code hidden]` and leaves everything else intact.
"""
from __future__ import annotations

import html as html_mod
import re
from dataclasses import dataclass, field

REDACTED = "[code hidden]"

# Maximum character distance between a code keyword and a candidate code
MAX_KEYWORD_DISTANCE = 220

# Split-digit HTML tags like <span>1</span><span>2</span>
_SPLIT_DIGIT_HTML_RE = re.compile(
    r"(?<=\d)(?:</?(?:span|b|i|u|em|strong|font|td|div|o:p)(?:\s[^<>]*)?>)+(?=\d)",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"<[a-zA-Z!/][^>]*>")
_STYLE_SCRIPT_RE = re.compile(r"<(style|script)\b[\s\S]*?</\1>", re.IGNORECASE)

# Code keywords: English, Traditional Chinese, Simplified Chinese
_CODE_KEYWORD_RE = re.compile(
    r"(?:"
    r"\b(?:verification|security|login|log[\s-]?in|sign[\s-]?in|confirmation|authentication|auth|"
    r"two[\s-]?factor|2fa|single[\s-]?use|one[\s-]?time)\s+(?:code|passcode|password|pin)\b"
    r"|\b(?:one[\s-]?time\s+password|one[\s-]?time\s+passcode|one[\s-]?time\s+code)\b"
    r"|\b(?:otp|passcode)\b"
    r"|驗證碼|验证码|一次性密碼|一次性密码|認證碼|认证码|確認碼|确认码|動態密碼|动态密码"
    r"|安全碼|安全码|登入碼|登錄碼|登录码|校驗碼|校验码"
    r")",
    re.IGNORECASE,
)

# Candidate patterns:
# 1. Hyphenated mixed code: e.g. G-123456, ABC-123, HK-482910 (must contain at least one digit)
_MIXED_HYPHEN_RE = re.compile(r"(?<![A-Za-z0-9\-/])([A-Z]{1,4}-[A-Z0-9]{3,8})(?![A-Za-z0-9\-/])")
# 2. Split digits with one space or hyphen: e.g. 123 456, 123-456, 1234 5678
_SPLIT_DIGITS_RE = re.compile(r"(?<![\dA-Za-z\-/])(\d{2,4}[ \-]\d{2,4})(?![\dA-Za-z\-/])")
# 3. Plain 4-8 digits
_PLAIN_DIGITS_RE = re.compile(r"(?<![\dA-Za-z\-/+])(\d{4,8})(?![\dA-Za-z\-/+])")

# Prefixes that indicate an invoice/order/tracking/course/currency/phone code, never a verification code
_BAD_MIXED_PREFIXES = frozenset({
    "INV", "ORD", "PO", "REF", "TXN", "TRX", "PKG", "TRK", "UPS", "DHL", "SF", "FED",
    "ID", "NO", "TEL", "FAX", "EXT", "HKD", "USD", "RMB", "CNY", "EUR", "GBP", "MOP",
    "RM", "ROOM", "STU", "CASE", "TKT", "BKG", "APP", "DOC", "REQ", "JOB", "BILL",
    "COMP", "ABCT", "AMA", "EIE", "CBS", "ENGL", "AF", "MM", "LGT", "ISE", "ME", "EE",
    "CE", "AP", "APSS", "SD", "SHTM", "SO", "SN", "RS", "ITC", "BRE", "LSGI", "FH",
    "FB", "FENG", "FS", "FAST", "FHSS", "CSCI", "MATH", "STAT", "PHYS", "CHEM", "BIOL",
    "ECON", "FINA", "ACCT", "MGMT", "MKTG", "LAWS", "MED", "NURS", "ENGG", "COMP",
    "HKU", "CUHK", "UST", "CITY", "HKBU", "LU", "EDU", "POLY",
})

# Non-code context right BEFORE a candidate (within ~35 chars)
_BEFORE_REJECT_RE = re.compile(
    r"(?:"
    r"\b(?:order|invoice|tracking|shipment|parcel|receipt|ref|reference|booking|reservation|"
    r"ticket|case|student|account|member|membership|application|policy|claim|contract|"
    r"customer|client|employee|staff|batch|serial|model|part|item|sku|room|building|flat|floor|"
    r"unit|suite|tel|telephone|phone|mobile|cell|fax|hotline|whatsapp|call|dial|ext|extension|"
    r"copyright|year|total|amount|price|fee|cost|balance|paid|pay|subtotal|tax|tuition|hkd|usd|rmb|cny|eur|gbp|mop)"
    r"\s*(?:no\.?|num\.?|number|id|#|:|-|：)?\s*$"
    r"|(?:HK\$|US\$|NT\$|S\$|A\$|C\$|[$£€¥￥])\s*$"
    r"|(?:©|\(c\))\s*$"
    r"|\+\d{1,3}[\s\-]*$"
    r"|\(\d{2,4}\)\s*$"
    r"|#\s*$"
    r"|(?:訂單|订单|發票|发票|單號|单号|運單|运单|快遞|快递|學號|学号|學生編號|学生编号|"
    r"參考編號|参考编号|申請編號|申请编号|帳單|账单|賬單|账单|收據|收据|編號|编号|"
    r"電話|电话|致電|致电|熱線|热线|傳真|传真|手機|手机|聯絡|联系|金額|金额|總額|总额|費用|费用|學費|学费)"
    r"\s*(?:號碼|号码|編號|编号|為|为|是|:|：|#)?\s*$"
    r")",
    re.IGNORECASE,
)

# Non-code context right AFTER a candidate (within ~20 chars)
_AFTER_REJECT_RE = re.compile(
    r"^\s*(?:"
    r"(?:dollars?|cents?|hkd|usd|rmb|cny|eur|gbp|mop|yuan|元|港幣|港币|人民幣|人民币|美元|蚊)\b"
    r"|(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|months?|years?|%|kb|mb|gb|tb|px|pt|em|rem|cm|mm|kg|km)\b"
    r"|(?:年|月|日|號|号|秒|分鐘|分钟|小時|小时|天|週|周|個月|个月)"
    r"|(?:am|pm)\b"
    r"|,\d{3}\b"
    r")",
    re.IGNORECASE,
)

# URLs and email addresses to mask out before scanning for candidates
_URL_OR_EMAIL_RE = re.compile(
    r"https?://\S+|www\.\S+|[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}",
    re.IGNORECASE,
)
# Dates like "25 Dec 2026", "Dec 25, 2026", "December 2026", "2026-12-25", "25/12/2026"
_MONTH_NAMES = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DATE_SPAN_RE = re.compile(
    rf"(?:\b\d{{1,2}}\s+{_MONTH_NAMES}\s+\d{{4}}\b"
    rf"|\b{_MONTH_NAMES}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b"
    rf"|\b{_MONTH_NAMES}\s+\d{{4}}\b"
    rf"|\b\d{{4}}[/\-.]\d{{1,2}}[/\-.]\d{{1,2}}\b"
    rf"|\b\d{{1,2}}[/\-.]\d{{1,2}}[/\-.]\d{{2,4}}\b"
    rf"|\b\d{{1,2}}:\d{{2}}(?::\d{{2}})?\b)",
    re.IGNORECASE,
)
# Phone spans like "+852 2766 5111", "(852) 2766-5111", "852-2766-5111"
_PHONE_SPAN_RE = re.compile(
    r"(?:\+\d{1,3}[\s\-]?\d{2,4}[\s\-]?\d{3,4}(?:[\s\-]?\d{3,4})?"
    r"|\(\d{2,4}\)[\s\-]?\d{3,4}[\s\-]?\d{3,4}"
    r"|\b\d{3,4}[\-\s]\d{3,4}[\-\s]\d{3,4}\b)"
)
# CSS hex colors like #123456 or &#12345;
_HEX_OR_ENTITY_RE = re.compile(r"&#x?[0-9A-Fa-f]+;|#[0-9A-Fa-f]{6}\b")

# Course codes like ABCT2326, COMP1011, AMA1110, EIE3105A
_COURSE_CODE_RE = re.compile(r"^[A-Z]{2,4}\d{3,4}[A-Z]?$")

# Expiry extraction patterns (English, Traditional Chinese, Simplified Chinese)
_EXPIRY_EN_RE = re.compile(
    r"(?:valid|expires?|expiring|good|active|use\s+(?:it|this\s+code)?\s+within|within)\s+"
    r"(?:for\s+|in\s+)?"
    r"(\d{1,4})\s*"
    r"(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b",
    re.IGNORECASE,
)
_EXPIRY_ZH_RE = re.compile(
    r"(?:(\d{1,4})\s*(秒鐘|秒钟|秒|分鐘|分钟|分|小時|小时|時|时)\s*(?:內|内|後|后)?\s*(?:有效|失效|過期|过期|輸入|输入|使用)"
    r"|(?:有效(?:期|時間|时间)?|過期|过期|失效)(?:為|为|是|:|：)?\s*(\d{1,4})\s*(秒鐘|秒钟|秒|分鐘|分钟|分|小時|小时|時|时))"
)


@dataclass(frozen=True)
class FoundCode:
    """A verification code extracted from an email. `repr()` hides the code value."""

    code: str = field(repr=False)
    expires_in_seconds: int | None = None

    def __repr__(self) -> str:
        return f"FoundCode(code='***', expires_in_seconds={self.expires_in_seconds!r})"


def _strip_html(text: str) -> str:
    """Turn HTML mail bodies into plain text while joining split-digit tags."""
    if "<" not in text or not _HTML_TAG_RE.search(text):
        return text
    cleaned = _STYLE_SCRIPT_RE.sub(" ", text)
    cleaned = _SPLIT_DIGIT_HTML_RE.sub("", cleaned)
    cleaned = re.sub(r"<br\s*/?>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"</(?:p|div|tr|li|h\d|td)>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html_mod.unescape(cleaned)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in cleaned.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _mask_spans(text: str) -> str:
    """Replace URLs, email addresses, date/time spans, phone numbers, and hex entities with spaces
    of the exact same length so character indices stay aligned."""
    buf = list(text)
    for pattern in (_URL_OR_EMAIL_RE, _DATE_SPAN_RE, _PHONE_SPAN_RE, _HEX_OR_ENTITY_RE):
        for m in pattern.finditer(text):
            for i in range(m.start(), m.end()):
                buf[i] = " "
    return "".join(buf)


def _parse_expiry_seconds(text: str) -> int | None:
    """Extract stated code validity duration in seconds, if present and reasonable (30s..24h)."""
    m = _EXPIRY_EN_RE.search(text)
    if m:
        qty = int(m.group(1))
        unit = m.group(2).lower()
        mult = 1 if unit.startswith("s") else 60 if unit.startswith("m") else 3600
        secs = qty * mult
        if 30 <= secs <= 86400:
            return secs
    m_zh = _EXPIRY_ZH_RE.search(text)
    if m_zh:
        qty_s = m_zh.group(1) or m_zh.group(3)
        unit = m_zh.group(2) or m_zh.group(4) or ""
        if qty_s:
            qty = int(qty_s)
            if "秒" in unit:
                mult = 1
            elif "分" in unit:
                mult = 60
            else:
                mult = 3600
            secs = qty * mult
            if 30 <= secs <= 86400:
                return secs
    return None


def _is_likely_year(val: str, before: str, after: str) -> bool:
    if not (val.isdigit() and len(val) == 4):
        return False
    n = int(val)
    if not (1990 <= n <= 2099):
        return False
    # Only accept a 4-digit year-range number if it immediately follows a code label like "code: 2026"
    if re.search(r"(?:code|otp|passcode|pin|碼|码)\s*(?:is|為|为|是|:|：)\s*$", before, re.IGNORECASE):
        return False
    return True


def _is_likely_split_date(val: str) -> bool:
    parts = re.split(r"[ \-]", val)
    if len(parts) != 2:
        return False
    a, b = parts
    # e.g. 2026-12 or 12-2026
    if (len(a) == 4 and 1990 <= int(a) <= 2099 and 1 <= int(b) <= 12) or (
        len(b) == 4 and 1990 <= int(b) <= 2099 and 1 <= int(a) <= 12
    ):
        return True
    return False


def _collect_candidates(masked: str, raw_text: str) -> list[tuple[int, int, str]]:
    """Return list of (start, end, code_str) for all valid code candidates."""
    seen_spans: list[tuple[int, int]] = []
    candidates: list[tuple[int, int, str]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= rs or s >= re_) for rs, re_ in seen_spans)

    def _context_ok(s: int, e: int, val: str) -> bool:
        before = raw_text[max(0, s - 40) : s]
        after = raw_text[e : min(len(raw_text), e + 24)]
        if _BEFORE_REJECT_RE.search(before):
            return False
        if _AFTER_REJECT_RE.search(after):
            return False
        # Reject comma-grouped numbers like 1,234 or decimals like 1234.56
        if s > 0 and raw_text[s - 1] in ",.":
            return False
        if e < len(raw_text) and raw_text[e] == "." and e + 1 < len(raw_text) and raw_text[e + 1].isdigit():
            return False
        if _is_likely_year(val, before, after):
            return False
        return True

    # 1. Hyphenated mixed codes (G-123456, ABC-123)
    for m in _MIXED_HYPHEN_RE.finditer(masked):
        val = m.group(1)
        s, e = m.start(1), m.end(1)
        prefix, rest = val.split("-", 1)
        if prefix in _BAD_MIXED_PREFIXES:
            seen_spans.append((s, e))
            continue
        if not any(ch.isdigit() for ch in rest):
            continue
        if not _overlaps(s, e):
            seen_spans.append((s, e))
            if _context_ok(s, e, val):
                candidates.append((s, e, val))

    # 2. Split digits (123 456, 123-456)
    for m in _SPLIT_DIGITS_RE.finditer(masked):
        val = m.group(1)
        s, e = m.start(1), m.end(1)
        digits = re.sub(r"\D", "", val)
        if not (4 <= len(digits) <= 8):
            continue
        if _is_likely_split_date(val):
            seen_spans.append((s, e))
            continue
        if not _overlaps(s, e):
            seen_spans.append((s, e))
            if _context_ok(s, e, val):
                candidates.append((s, e, val))

    # 3. Plain 4-8 digits
    for m in _PLAIN_DIGITS_RE.finditer(masked):
        val = m.group(1)
        s, e = m.start(1), m.end(1)
        if not _overlaps(s, e) and _context_ok(s, e, val):
            seen_spans.append((s, e))
            candidates.append((s, e, val))

    return candidates


def _min_distance(c_start: int, c_end: int, kw_spans: list[tuple[int, int]]) -> int:
    best = 10**9
    for ks, ke in kw_spans:
        if c_start >= ke:
            d = c_start - ke
        elif ks >= c_end:
            d = ks - c_end
        else:
            d = 0
        if d < best:
            best = d
    return best


def find_code(sender: str, subject: str, body: str) -> FoundCode | None:
    """Extract a single verification code from an email, or None if absent or ambiguous."""
    _ = sender  # kept in signature for caller symmetry and future sender hints
    clean_subj = _strip_html(subject or "").strip()
    clean_body = _strip_html(body or "").strip()
    combined = f"{clean_subj}\n{clean_body}".strip()
    if not combined:
        return None

    kw_spans = [(m.start(), m.end()) for m in _CODE_KEYWORD_RE.finditer(combined)]
    if not kw_spans:
        return None

    masked = _mask_spans(combined)
    candidates = _collect_candidates(masked, combined)
    if not candidates:
        return None

    # Best (minimum) distance per distinct candidate code value
    best_by_code: dict[str, int] = {}
    for s, e, val in candidates:
        dist = _min_distance(s, e, kw_spans)
        if dist > MAX_KEYWORD_DISTANCE:
            continue
        prev = best_by_code.get(val)
        if prev is None or dist < prev:
            best_by_code[val] = dist

    if not best_by_code:
        return None

    ranked = sorted(best_by_code.items(), key=lambda kv: kv[1])
    if len(ranked) >= 2 and ranked[0][1] == ranked[1][1]:
        # Two distinct candidates are equally close to a code keyword: refuse to guess.
        return None

    best_code = ranked[0][0]
    expiry = _parse_expiry_seconds(combined)
    return FoundCode(code=best_code, expires_in_seconds=expiry)


def hide_codes(subject: str, body: str) -> tuple[str, str]:
    """Replace any detected verification code in `subject` and `body` with `[code hidden]`.

    Leaves all other text (including deadlines, course codes, links) untouched.
    """
    found = find_code("", subject, body)
    if found is None:
        return subject, body
    code = found.code
    # Build a pattern matching the code as a whole token (handling spaces/hyphens verbatim)
    pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(code) + r"(?![A-Za-z0-9])")
    new_subject = pat.sub(REDACTED, subject) if subject else subject
    new_body = pat.sub(REDACTED, body) if body else body
    return new_subject, new_body
