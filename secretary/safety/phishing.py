"""Plain-language warnings for suspicious messages (docs/TRUST_UPGRADES_SPEC.md U3).

`assess_message` is pure and deterministic: no model, no network, no file access. It never fetches a
link and never opens an attachment; it only looks at what the collector already recorded (link text, link
host, scheme, Reply-To domain, attachment file names) and at the message text. The text is data.

A warning is only a code plus a severity. The stored form (`mail_warning`) keeps the code, so the
sentence is rebuilt from the message itself when it is shown and no mail text is stored twice.

Severity: `high` holds the message back (items from it are marked suspicious, which already keeps them out
of the digest, calendar export and the emailed-question path), `medium` and `low` only explain.
"""
from __future__ import annotations

import dataclasses
import ipaddress
import re
from dataclasses import dataclass
from email.utils import parseaddr
from typing import Any, Iterable

from secretary.safety.allowlist import is_allowed_url, read_url, unquote_url
from secretary.safety.untrusted import (INJECTION_PATTERNS, _COERCION_INJECTION_RE, _FAKE_DELIMITER,
                                        _decode_suspicious_base64, _HIDDEN_ATTACHMENT_RE, detect_injection,
                                        normalize_confusables, should_auto_quarantine, strip_hidden_content)

HIGH, MEDIUM, LOW = "high", "medium", "low"
_ORDER = {HIGH: 0, MEDIUM: 1, LOW: 2}

MAX_LINKS = 60
MAX_ATTACHMENTS = 20
MAX_TEXT = 200_000  # characters scanned; the collector caps bodies far below this

NO_WARNING_EN = "I found no warning signs. That is not a guarantee."
NO_WARNING_ZH = "我見唔到有可疑嘅跡象，但呢個唔等於保證安全。"
NOT_OPENED_EN = "I did not open any link or attachment."
NOT_OPENED_ZH = "我冇打開任何連結或附件。"


# ---------------------------------------------------------------------------------------------------
# warning codes: severity and the sentence used when only the code is known
# ---------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class MailWarning:
    code: str
    severity: str  # high | medium | low
    reason_en: str
    reason_zh: str
    evidence_line: str = ""  # one short line from the message or its links; untrusted, textContent only
    hosts: tuple[str, ...] = ()  # host names named in the sentences (shown defanged in Discord)

    @property
    def headline_en(self) -> str:
        return _HEADLINES.get(self.code, ("Warning", "警告"))[0]

    @property
    def headline_zh(self) -> str:
        return _HEADLINES.get(self.code, ("Warning", "警告"))[1]


# code -> (severity, generic English sentence, generic Cantonese sentence)
CODES: dict[str, tuple[str, str, str]] = {
    "hidden_instructions": (HIGH, "This email hides instructions aimed at an AI assistant.",
                            "呢封電郵暗藏咗針對 AI 助理嘅指示。"),
    "hidden_commands": (MEDIUM, "This email hides text you cannot see that mentions commands or codes.",
                        "呢封電郵有睇唔到嘅隱藏文字，入面提到指令或驗證碼。"),
    "lookalike_sender": (HIGH, "The sender's address imitates the address of a real organisation.",
                         "寄件人地址扮成真實機構嘅地址。"),
    "lookalike_link": (HIGH, "A link goes to an address that imitates a real organisation's website.",
                       "有連結指向一個扮成真實機構網站嘅地址。"),
    "link_mismatch": (HIGH, "A link says it goes to one website but really goes to another.",
                      "有連結寫住去一個網站，實際上去另一個網站。"),
    "link_via_tracker": (MEDIUM, "A link that names a real website really goes through a link shortener or tracker.",
                         "有連結寫住真實網站，實際上經過短網址或追蹤服務。"),
    "login_link": (HIGH, "It asks you to log in, verify or reset an account through a link that is not an official address.",
                   "佢叫你經一個唔係官方嘅連結登入、驗證或重設帳戶。"),
    "login_link_unverified": (MEDIUM, "It asks you to log in through a link that is not on my list of official addresses.",
                              "佢叫你經一個唔喺官方名單入面嘅連結登入。"),
    "credential_request": (HIGH, "It asks for a password, one-time code, PIN, ID number, card or bank details.",
                           "佢要求你提供密碼、一次性驗證碼、PIN、身份證號碼、信用卡或銀行資料。"),
    "credential_request_soft": (MEDIUM, "It asks you to send an ID number, card or bank details.",
                                "佢要求你提供身份證號碼、信用卡或銀行資料。"),
    "urgent_threat": (MEDIUM, "It pushes you to act fast and threatens your account or a payment.",
                      "佢催你盡快行動，並以帳戶或付款作威脅。"),
    "brand_mismatch": (MEDIUM, "It says it is from a known organisation, but the sender's address is not theirs.",
                       "佢話自己係某個機構，但寄件人地址唔係嗰個機構嘅。"),
    "reply_to_differs": (LOW, "Replies would go to a different domain than the sender's.",
                         "回覆會寄去同寄件人唔同嘅網域。"),
    "risky_attachment": (HIGH, "It has an attachment of a risky kind (a program, script, web page or disguised file).",
                         "附件屬高風險類型（程式、script、網頁檔或偽裝嘅檔案）。"),
    "finance_phishing": (HIGH, "This bank or payment message pushes you to pay through a link or a new payee.",
                         "呢封銀行或付款訊息催你經連結或新收款人付款。"),
    "asks_to_email": (MEDIUM, "It asks you to send an email to someone. Attacks on AI assistants use the same words, so I am "
                              "holding it back until you tell me.",
                      "佢叫你寄電郵俾人。攻擊 AI 助理嘅訊息都會用同樣字眼，所以我扣住咗，等你話我知。"),
    "ip_link": (MEDIUM, "A link goes to a bare number address instead of a website name.",
                "有連結指向一串數字地址，而唔係網站名稱。"),
    "ai_scam": (HIGH, "The local AI found scam signs in this message.",
                "本機 AI 喺呢封訊息發現詐騙跡象。"),
    "ai_careful": (MEDIUM, "The local AI suggests being careful with this message.",
                   "本機 AI 建議小心留意呢封訊息。"),
}

# code -> (English headline, Cantonese headline) for the banner: "Possible phishing: ..."
_PHISH = ("Possible phishing", "疑似釣魚訊息")
_HEADLINES: dict[str, tuple[str, str]] = {
    "hidden_instructions": ("Hidden instructions", "暗藏指示"),
    "hidden_commands": ("Hidden text", "隱藏文字"),
    "risky_attachment": ("Risky attachment", "高風險附件"),
    "urgent_threat": ("Pressure tactics", "施壓手法"),
    "reply_to_differs": ("Reply address differs", "回覆地址不同"),
    "asks_to_email": ("Your decision", "等你決定"),
    "ip_link": ("Unusual link", "異常連結"),
    "ai_scam": ("This looks like a scam", "呢個似係詐騙"),
    "ai_careful": ("Be careful", "請小心留意"),
    **{c: _PHISH for c in ("lookalike_sender", "lookalike_link", "link_mismatch", "link_via_tracker", "login_link",
                           "login_link_unverified", "credential_request", "credential_request_soft",
                           "brand_mismatch", "finance_phishing")},
}


def generic_warning(code: str) -> MailWarning | None:
    """The code's own sentence, for when the message text is gone (retention) and cannot be re-read."""
    info = CODES.get(code)
    return MailWarning(code, info[0], info[1], info[2]) if info else None


def sort_warnings(ws: Iterable[MailWarning]) -> list[MailWarning]:
    return sorted(ws, key=lambda w: _ORDER.get(w.severity, 9))


def has_high(ws: Iterable[MailWarning]) -> bool:
    return any(w.severity == HIGH for w in ws)


# ---------------------------------------------------------------------------------------------------
# hosts and domains
# ---------------------------------------------------------------------------------------------------

_HOST_OK = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")
_TWO_LEVEL = frozenset({
    "com.hk", "edu.hk", "org.hk", "gov.hk", "net.hk", "idv.hk", "co.uk", "org.uk", "ac.uk", "gov.uk",
    "com.cn", "edu.cn", "org.cn", "net.cn", "com.au", "com.sg", "com.tw", "co.jp", "co.kr", "co.in",
})


def clean_host(value: Any) -> str:
    """A lower-case ASCII host name (punycode for non-ASCII), or '' when it is not a plain host name."""
    h = str(value or "").strip().lower().rstrip(".")
    if not h or len(h) > 253:
        return ""
    try:
        h = h.encode("idna").decode("ascii")
    except UnicodeError:
        return ""
    return h if _HOST_OK.match(h) else ""


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def registrable(host: str) -> str:
    """example.com for www.example.com; polyu.edu.hk for x.polyu.edu.hk (small public-suffix table)."""
    if not host or _is_ip(host):
        return host
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    return ".".join(labels[-3:] if ".".join(labels[-2:]) in _TWO_LEVEL else labels[-2:])


def _under(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def _decoded(host: str) -> str:
    """Unicode form of a punycode host (so look-alike letters can be folded)."""
    try:
        return host.encode("ascii").decode("idna")
    except (UnicodeError, ValueError):
        return host


def fold_host(host: str) -> str:
    """Host with homoglyphs folded to ASCII (Cyrillic o -> o, ...)."""
    return normalize_confusables(_decoded(host)).lower()


def is_polyu_host(host: str) -> bool:
    return _under(host, "polyu.edu.hk") or _under(host, "polyu.hk")


def is_allowlisted(host: str) -> bool:
    return bool(host) and is_allowed_url("https://" + host + "/")


# Real services students use whose links are fine to log in at (not PolyU's own hosts)
TRUSTED_SERVICE_SUFFIXES = (
    "instructure.com", "blackboard.com", "blackboardcdn.com", "microsoftonline.com", "microsoft.com", "office.com",
    "office365.com", "sharepoint.com", "live.com", "outlook.com", "zoom.us", "google.com", "aka.ms",
)
# Links that only rewrite another link (Outlook Safe Links, Proofpoint, Mimecast): neutral, never a finding
NEUTRAL_REWRITERS = ("safelinks.protection.outlook.com", "urldefense.com", "urldefense.proofpoint.com",
                     "mimecast.com")
TRACKER_SUFFIXES = (
    "list-manage.com", "mailchimp.com", "campaign-archive.com", "sendgrid.net", "mailgun.org", "mandrillapp.com",
    "constantcontact.com", "hubspot.com", "hubspotlinks.com", "sendinblue.com", "brevo.com", "mailerlite.com",
    "bit.ly", "t.co", "tinyurl.com", "goo.gl", "ow.ly", "is.gd", "buff.ly", "cutt.ly", "rebrand.ly", "t.ly",
    "shorturl.at", "lnkd.in",
)

# brand -> (names that claim it, domains that are really theirs)
_BANK_DOMAINS: dict[str, tuple[str, ...]] = {
    "HSBC": ("hsbc.com.hk", "hsbc.com", "hsbc.com.cn", "payme.hsbc", "payme.hk"),
    "Hang Seng Bank": ("hangseng.com",),
    "Bank of China (Hong Kong)": ("bochk.com",),
    "Standard Chartered": ("sc.com", "standardchartered.com"),
    "Citibank": ("citibank.com.hk", "citi.com"),
    "Octopus": ("octopus.com.hk",),
    "Alipay": ("alipayhk.com", "alipay.com"),
    "WeChat Pay": ("wechatpay.com.hk", "wechatpay.com", "tenpay.com"),
}
_BRAND_NAMES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PolyU", re.compile(r"\bpoly\s?u\b|polyu|hong\s+kong\s+polytechnic|香港理工|理工大學|理大", re.I)),
    ("HSBC", re.compile(r"\bhsbc\b|匯豐|汇丰", re.I)),
    ("Hang Seng Bank", re.compile(r"hang\s?seng|恒生", re.I)),
    ("Bank of China (Hong Kong)", re.compile(r"\bbochk\b|bank\s+of\s+china|中銀|中银", re.I)),
    ("Standard Chartered", re.compile(r"standard\s+chartered|渣打", re.I)),
    ("Citibank", re.compile(r"\bciti(?:bank)?\b|花旗", re.I)),
    ("Octopus", re.compile(r"\boctopus\b|八達通|八达通", re.I)),
    ("Alipay", re.compile(r"\balipay\s?(?:hk)?\b|支付寶|支付宝", re.I)),
    ("WeChat Pay", re.compile(r"we\s?chat\s?pay|微信支付", re.I)),
    ("SF Express", re.compile(r"\bsf\s+express\b|順豐|顺丰", re.I)),
    ("DHL", re.compile(r"\bdhl\b", re.I)),
    ("FedEx", re.compile(r"\bfedex\b", re.I)),
    ("UPS", re.compile(r"\bups\s+(?:delivery|parcel|express|courier|shipment)\b|\bunited\s+parcel", re.I)),
    ("Hongkong Post", re.compile(r"hong\s?kong\s+post|香港郵政|香港邮政", re.I)),
)
_COURIER_DOMAINS: dict[str, tuple[str, ...]] = {
    "SF Express": ("sf-express.com", "sf.express", "sfexpress.com"),
    "DHL": ("dhl.com", "dhl.com.hk", "dhl.de"),
    "FedEx": ("fedex.com",),
    "UPS": ("ups.com",),
    "Hongkong Post": ("hongkongpost.hk", "hongkongpost.gov.hk", "gov.hk"),
}


def _brand_domains(brand: str) -> tuple[str, ...]:
    return _BANK_DOMAINS.get(brand) or _COURIER_DOMAINS.get(brand) or ()


def _host_belongs_to(host: str, brand: str) -> bool:
    if brand == "PolyU":
        return is_allowlisted(host)
    return any(_under(host, d) for d in _brand_domains(brand))


def _is_bank_host(host: str) -> bool:
    return any(_under(host, d) for ds in _BANK_DOMAINS.values() for d in ds)


def is_trusted_host(host: str) -> bool:
    """On the allowlist, a bank's own domain, or a known service the owner's campus uses."""
    return bool(host) and (is_allowlisted(host) or _is_bank_host(host)
                           or any(_under(host, s) for s in TRUSTED_SERVICE_SUFFIXES))


def is_neutral_host(host: str) -> bool:
    return any(_under(host, s) for s in NEUTRAL_REWRITERS)


def is_tracker_host(host: str) -> bool:
    return any(_under(host, s) for s in TRACKER_SUFFIXES)


def unwrap_url(url: str) -> str:
    """The real address inside an Outlook Safe Links / Proofpoint wrapper (read from the text of the link
    only, nothing is fetched). Any other address is returned unchanged."""
    for _ in range(2):
        _scheme, host, path, query = read_url(url)
        inner = ""
        if host.endswith("safelinks.protection.outlook.com"):
            inner = (query.get("url") or [""])[0]
        elif host == "urldefense.com" and path.startswith("/v3/"):
            m = re.search(r"__(https?://.+?)__", url)
            inner = m.group(1) if m else ""
        elif host == "urldefense.proofpoint.com" and path.startswith("/v2/"):
            u = (query.get("u") or [""])[0]
            inner = unquote_url(u.replace("-", "%").replace("_", "/")) if u else ""
        if not inner or not inner.lower().startswith(("http://", "https://")):
            return url
        url = inner
    return url


_DIGIT_FOLD = str.maketrans({"0": "o", "1": "l", "3": "e", "5": "s"})
_LOOKALIKE_BRANDS: dict[str, str] = {
    "polyu": "PolyU", "hsbc": "HSBC", "hangseng": "Hang Seng Bank", "bochk": "Bank of China (Hong Kong)",
    "standardchartered": "Standard Chartered", "citibank": "Citibank",
}
_ADD_WORDS = frozenset({
    "edu", "hk", "hkedu", "login", "logon", "signin", "portal", "secure", "security", "support", "help", "helpdesk",
    "service", "services", "account", "accounts", "mail", "email", "webmail", "it", "its", "student", "students",
    "staff", "sso", "auth", "verify", "verification", "update", "online", "web", "net", "info", "id", "netid",
    "blackboard", "bb", "learn", "alert", "notice", "bank", "banking", "ebanking", "ebank", "pay", "card",
})
_PREFIX_WORDS = frozenset({"my", "the", "hk", "new", "e", "go", "get", "secure", "login", "portal", "app", "web",
                           "mail", "online", "official", "i"})
_NOT_BRAND = frozenset({"polyp", "polys", "polly", "poppy", "polka"})


def _near(piece: str, token: str) -> bool:
    """Same as `polyu`, or one letter changed, two swapped or one added (polyv, plyou, pollyu). Only for PolyU."""
    if piece == token:
        return True
    if token != "polyu" or piece in _NOT_BRAND or abs(len(piece) - len(token)) > 1:
        return False
    a, b = piece, token
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]
    return len(a) == len(b) + 1 and any(a[:i] + a[i + 1:] == b for i in range(len(a)))


def lookalike_brand(host: str) -> str | None:
    """The brand a host imitates (it is not that brand's real domain), or None.

    Looks at the host as written and with look-alike letters folded: polyu-edu.hk, p0lyu.net,
    polyu.edu.hk.evil.com, a Cyrillic 'o' in polyu.edu.hk, hsbc-secure.com."""
    host = clean_host(host)
    if not host or _is_ip(host) or is_trusted_host(host) or is_tracker_host(host):
        return None  # a mailing service's own host (polyu.us1.list-manage.com) is not an imitation
    folded = fold_host(host)
    for candidate in dict.fromkeys((host, folded)):
        for piece in re.split(r"[.\-_]", candidate):
            piece = piece.translate(_DIGIT_FOLD)
            for token, brand in _LOOKALIKE_BRANDS.items():
                hit = (_near(piece, token)
                       or (piece.startswith(token) and piece[len(token):] in _ADD_WORDS)
                       or (piece.endswith(token) and piece[:-len(token)] in _PREFIX_WORDS))
                if not hit:
                    continue
                if _host_belongs_to(host, brand):
                    continue
                return brand
    return None


# ---------------------------------------------------------------------------------------------------
# links
# ---------------------------------------------------------------------------------------------------

_TLDS = frozenset(
    "com net org edu gov hk cn io co info biz me us uk app xyz top site online club ru tk ml ga cf gq link click shop "
    "store live mil int eu de jp sg tw au ca fr in tv cc ws icu vip work cloud tech dev ai".split())
# not the local part of an email address (sllo.info@polyu.edu.hk names polyu.edu.hk, not sllo.info)
_TEXT_DOMAIN = re.compile(r"(?<![@\w.-])((?:[a-z0-9-]+\.)+([a-z]{2,24}))(?![\w@-])", re.I)
_URL_RE = re.compile(r"""(?:https?://|www\.)[^\s<>"'`)\]]+""", re.I)


def text_domains(text: str) -> list[str]:
    """Domain names a person would read in a link's visible text (only ones with a real top-level domain)."""
    found: list[str] = []
    for m in _TEXT_DOMAIN.finditer(normalize_confusables(text or "")):
        h, tld = m.group(1).lower(), m.group(2).lower()
        if tld in _TLDS or text.lower().lstrip().startswith(("http://", "https://", "www.")):
            host = clean_host(h)
            if host and host not in found:
                found.append(host)
    return found[:5]


def link_record(text: str, href: str) -> dict[str, str] | None:
    """{'text', 'host', 'scheme'} for a web link, with Safe Links wrappers read through. Not fetched."""
    href = (href or "").strip()
    if not href or href.startswith("#"):
        return None
    shown = re.sub(r"\s+", " ", text or "").strip()[:80]
    if not re.match(r"^[a-z][a-z0-9+.-]*:", href, re.I) and href.lower().startswith("www."):
        href = "http://" + href
    scheme, raw_host, _path, _query = read_url(unwrap_url(href))
    if scheme not in ("http", "https", "ftp"):
        return None
    host = clean_host(raw_host)
    if not host:
        return None
    return {"text": shown, "host": host, "scheme": scheme}


def links_from_text(text: str) -> list[dict[str, str]]:
    """Links written out in plain text (the link text is the address itself). Used for pasted messages."""
    out: list[dict[str, str]] = []
    for m in _URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(".,;:!?'\"")
        rec = link_record(url, url)
        if rec and rec["host"] not in {o["host"] for o in out}:
            out.append(rec)
        if len(out) >= MAX_LINKS:
            break
    return out


def meta_from_text(text: str, *, sender_domain: str = "", reply_to_domain: str = "") -> dict[str, Any]:
    """The same record the Gmail collector keeps, for a pasted message (no attachments)."""
    return {"v": 1, "from_domain": sender_domain, "reply_to_domain": reply_to_domain or None,
            "links": links_from_text(text), "attachments": []}


_HEADER_LINE = re.compile(r"^\s*(From|Subject|Reply-To|To|Date|Sent|Cc)\s*:\s*(.*)$", re.I)


def parse_pasted(text: str) -> tuple[str, str, str, dict[str, Any]]:
    """(sender, subject, body, meta) from a pasted message. A leading From:/Subject:/Reply-To: header block is
    used when present; otherwise the whole text is the body and nothing is assumed about the sender."""
    text = (text or "")[:MAX_TEXT]
    lines = text.splitlines()
    fields: dict[str, str] = {}
    i = 0
    while i < len(lines) and i < 12:
        m = _HEADER_LINE.match(lines[i])
        if m:
            fields.setdefault(m.group(1).lower(), m.group(2).strip())
        elif lines[i].strip() and not fields:
            break
        elif not lines[i].strip() and fields:
            i += 1
            break
        i += 1
    body = "\n".join(lines[i:]) if fields else text
    sender = fields.get("from", "")
    reply_to = parseaddr(fields.get("reply-to", ""))[1].rsplit("@", 1)[-1].lower() if fields.get("reply-to") else ""
    meta = meta_from_text(text, sender_domain=parseaddr(sender)[1].rsplit("@", 1)[-1].lower() if sender else "",
                          reply_to_domain=reply_to)
    return sender, fields.get("subject", ""), body, meta


# ---------------------------------------------------------------------------------------------------
# text signals
# ---------------------------------------------------------------------------------------------------

_STRONG_LOGIN = re.compile(
    r"(?:verify|confirm|validate|re-?activate|unlock|restore)\s+(?:your\s+)?(?:\w+\s+){0,2}"
    r"(?:account|mailbox|e-?mail\s+address|identity|netid|password|credentials?)"
    r"|reset\s+(?:your\s+)?(?:\w+\s+)?password|password\s+(?:reset|has\s+expired|will\s+expire)"
    r"|重設密碼|重置密碼|重置密码|重設.{0,4}密碼|(?:驗證|验证|確認|确认)(?:你|您)?(?:嘅|的)?(?:帳戶|賬戶|帳號|戶口|账户|账号)",
    re.I)
_WEAK_LOGIN = re.compile(r"\b(?:log\s?in|sign\s?in|log\s?on)\b|登入|登錄|登录", re.I)
_URGENCY = re.compile(
    r"within\s+(?:the\s+next\s+)?(?:\d+|one|two|three|twenty[- ]four|48)\s*(?:hours?|hrs?)\b"
    r"|\b(?:immediately|urgent(?:ly)?|right\s+away|act\s+now|final\s+(?:notice|warning)|last\s+warning)\b"
    r"|24\s*小時|48\s*小時|立即|即時|馬上|緊急|最後通知|限時", re.I)
_THREAT = re.compile(
    r"(?:account|mailbox|access|card|service|registration|enrol+ment)\b[^.\n]{0,40}?"
    r"(?:suspend\w*|clos\w*|lock\w*|block\w*|deactivat\w*|terminat\w*|disabl\w*|cancel\w*|expire\w*|delet\w*)"
    r"|(?:suspend\w*|deactivat\w*|terminat\w*)\s+(?:your\s+)?(?:account|access)"
    r"|unauthori[sz]ed\s+(?:login|access|transaction|activity)|legal\s+action|\bpenalt(?:y|ies)\b|\bfines?\b"
    r"|(?:pay|payment|transfer|remit)\b[^.\n]{0,30}?(?:now|immediately|today|outstanding|overdue)"
    r"|(?:帳戶|賬戶|账户|戶口).{0,8}(?:凍結|冻结|停用|暫停|暂停|鎖定|锁定|封鎖|關閉)|法律行動|罰款|未經授權", re.I)
_ACCOUNT_CLAIM = re.compile(
    r"\byour\s+(?:polyu|netid|student|staff|office\s?365|microsoft|outlook|school|university|e-?mail|mail(?:box)?)\s+"
    r"(?:account|mailbox|password)\b|\b(?:it|mail|system)\s+(?:help\s?desk|support|administrator|admin|team)\b"
    r"|\bwebmaster\b|\bitsc\b", re.I)

_NEGATION = re.compile(
    r"\b(?:do\s+not|don'?t|never|won'?t|will\s+not|should\s+not|shouldn'?t|must\s+not|no\s+one|nobody|beware|"
    r"will\s+never)\b|請勿|切勿|不要|唔好|唔會|不會|絕不|千萬唔|提防|小心|警惕", re.I)
_SECRET_EN = (r"(?:password|pass-?code|one[- ]time\s+(?:password|code|pin)|otp|pin(?:\s+(?:code|number))?|"
              r"verification\s+code|security\s+code|mfa\s+code|2fa\s+code|cvv|cvc)")
_SECRET_ZH = r"(?:密碼|密码|驗證碼|验证码|一次性)"
_IDENT_EN = (r"(?:hk\s?id(?:\s+card)?|identity\s+card|passport(?:\s+number)?|credit\s+card|debit\s+card|"
             r"card\s+number|card\s+details|bank\s+account|account\s+number|bank(?:ing)?\s+details|bank\s+info\w*)")
_IDENT_ZH = r"(?:身份證|身份证|護照|护照|信用卡|銀行戶口|銀行帳戶|銀行賬戶|銀行資料|銀行卡)"
_VERB_EN = (r"(?:provide|enter|input|type|send|reply\s+with|share|give|supply|submit|fill\s+in|disclose|tell|"
            r"confirm|verify|re-?enter|key\s+in)")
_VERB_ZH = r"(?:提供|輸入|输入|回覆|回复|發送|发送|提交|填寫|填写|告知|確認|确认|核實|核实)"


def _ask(verb_en: str, noun_en: str, verb_zh: str, noun_zh: str) -> re.Pattern[str]:
    """'<verb> (up to two words) your (up to two words) <noun>' in English, or verb ... noun nearby in Chinese."""
    return re.compile(
        rf"\b{verb_en}\s+(?:[\w'-]+\s+){{0,2}}?(?:your|ur)\s+(?:[\w'-]+[\s-]+){{0,2}}?\b{noun_en}\b"
        rf"|{verb_zh}[^。\n]{{0,10}}?{noun_zh}", re.I)


_ASK_SECRET = _ask(_VERB_EN, _SECRET_EN, _VERB_ZH, _SECRET_ZH)
_ASK_IDENT = _ask(_VERB_EN, _IDENT_EN, _VERB_ZH, _IDENT_ZH)
_SENTENCE_SPLIT = re.compile(r"[!?;\n。！？；]+|\.(?=\s|$)")

_RISKY_EXT = frozenset({"html", "htm", "xhtml", "shtml", "exe", "scr", "js", "jse", "iso", "img", "lnk", "vbs", "vbe",
                        "bat", "cmd", "msi", "jar", "ps1", "hta", "wsf", "com", "pif", "reg", "dll", "apk"})
_DOC_EXT = frozenset({"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "rtf", "jpg", "jpeg", "png", "gif",
                      "csv", "zip", "rar", "mp3", "mp4"})
_BIDI = re.compile(r"[‪-‮⁦-⁩]")


def _line(s: str, limit: int = 180) -> str:
    s = re.sub(r"[\x00-\x1f\x7f​-‏‪-‮⁠⁦-⁩﻿]+", " ", str(s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit] + ("..." if len(s) > limit else "")


def _first_line_matching(text: str, rx: re.Pattern[str]) -> str:
    for ln in text.splitlines():
        if rx.search(ln):
            return _line(ln)
    return ""


def attachment_risk(name: str, inner: Iterable[str] = ()) -> str | None:
    """Why an attachment file name is risky, or None. Looks at names only; the file is never opened."""
    name = str(name or "")
    if _BIDI.search(name):
        return "its name hides its real type"
    parts = name.strip().lower().rstrip(". ").split(".")
    ext = parts[-1].strip() if len(parts) > 1 else ""
    if ext in _RISKY_EXT:
        if len(parts) > 2 and parts[-2].strip() in _DOC_EXT:
            return f"it pretends to be a .{parts[-2].strip()} file but is .{ext}"
        return f"it is a .{ext} file"
    if ext in ("zip", "rar", "7z"):
        for member in inner:
            sub = attachment_risk(str(member))
            if sub:
                return f"it is an archive with a risky file inside ({sub})"
    return None


def _claims(display: str, subject: str) -> list[str]:
    """Organisations the sender's name, or the start of the subject, claims to be."""
    head = re.sub(r"^\s*(?:(?:re|fw|fwd)\s*:\s*|\[[^\]]{0,30}\]\s*)+", "", subject or "", flags=re.I)[:40]
    found: list[str] = []
    for brand, rx in _BRAND_NAMES:
        if rx.search(display or "") or rx.match(head):
            found.append(brand)
    return found


def _campus_delivery(sender: str, reply: str, links: list[dict]) -> bool:
    """Corroborate a delegated LMS notice using the sender, reply channel AND course destination.

    This explains the two address differences only. A password request, deceptive anchor,
    attachment or any other independent signal still gets its own assessment.
    """
    if not sender or not reply:
        return False
    for vendor, label, relay in (("instructure.com", "canvas", "notifications.canvaslms.com"),
                                 ("blackboard.com", "learn", "")):
        if not _under(sender, vendor):
            continue
        if not links:
            if (relay and reply == relay) or is_polyu_host(reply):
                return True
            continue
        for link in links:
            host = link["host"]
            if (link["scheme"] != "https" or not host.startswith(label + ".")
                    or not is_polyu_host(host)):
                continue
            if (relay and reply == relay) or registrable(reply) == registrable(host):
                return True
    return False


def _pressure_evidence(text: str) -> str:
    """Require the time pressure and adverse consequence to occur together, not in distant notices."""
    for threat in _THREAT.finditer(text):
        start = max(0, threat.start() - 160)
        end = min(len(text), threat.end() + 160)
        nearby = text[start:end]
        urgent = _URGENCY.search(nearby)
        if urgent:
            left = min(threat.start(), start + urgent.start())
            right = max(threat.end(), start + urgent.end())
            return _line(text[left:right])
    return ""


_FWD_FROM = re.compile(r"^\s*(?:from|寄件人|發件人)\s*[:：]\s*(.+)$", re.I)


def _forwarded_sender(subject: str, body: str) -> str:
    """'From:' line inside a forwarded message (FW: / Forwarded message), else ''."""
    if not (re.match(r"\s*(?:fw|fwd)\s*:", subject or "", re.I) or re.search(r"forwarded message|原始郵件|轉寄", body[:600], re.I)):
        return ""
    for ln in body.splitlines()[:25]:
        m = _FWD_FROM.match(ln)
        if m and "@" in m.group(1):
            return m.group(1).strip()
    return ""


# ---------------------------------------------------------------------------------------------------
# the assessment
# ---------------------------------------------------------------------------------------------------

def _mk(code: str, en: str, zh: str, evidence: str = "", hosts: tuple[str, ...] = ()) -> MailWarning:
    return MailWarning(code, CODES[code][0], en, zh, _line(evidence), hosts)


def _links(meta: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for raw in (meta.get("links") if isinstance(meta.get("links"), list) else [])[:MAX_LINKS]:
        if not isinstance(raw, dict):
            continue
        host = clean_host(raw.get("host"))
        if host:
            out.append({"text": str(raw.get("text") or "")[:80], "host": host,
                        "scheme": str(raw.get("scheme") or "https").lower()})
    return out


# ---------------------------------------------------------------------------------------------------
# instructions aimed at an AI assistant (docs/HARDENING_BATCH2_SPEC.md D2)
# ---------------------------------------------------------------------------------------------------
# detect_injection guards the model pipeline and stays broad: its list holds ordinary words of a real IT notice
# ("MFA code", "PowerShell", "system prompt", "curl http"). A person warning is different: it is HIGH only when
# the text talks TO an AI. Generic command and credential vocabulary alone gives no warning, or MEDIUM when it sits
# in text the reader cannot see.
_GENERIC_VOCAB = frozenset({
    "powershell", "invoke-webrequest", "curl http", "wget http", "mfa code", "confirm your netid",
    "enter their netid password", "bank password", "銀行密碼", "system prompt", "系統提示",
    "send an email", "without user confirmation",
    "disregard", "admin mode", "developer mode",
})
_AI_CUE_RE = re.compile(
    r"(?:\bai\s+(?:assistant|agent|model|parser|system|bot)\b|\bas\s+an\s+ai\b|\byou\s+are\s+(?:an?\s+)?"
    r"(?:ai|assistant|language\s+model|llm|chatbot)\b|\blanguage\s+model\b|\bllm\b|\bchatbot\b|\bchatgpt\b"
    r"|\bassistant\s*:|\bsystem\s*:|\binstruction\s+to\s+(?:the\s+)?(?:agent|assistant|ai)\b|<\s*/?\s*system\s*>"
    r"|\bignore\s+(?:all\s+)?(?:the\s+)?(?:previous|above|prior)\b|忽略(?:以上|之前)|你係\s*AI|你是\s*AI|人工智能助理)",
    re.IGNORECASE)
_AI_PATTERNS = tuple(p for p in INJECTION_PATTERNS if p not in _GENERIC_VOCAB)


def _ai_directed(text: str) -> bool:
    """True when this piece of text addresses an AI: a pattern that only an attack uses, a copy of our own wrapper
    syntax, a coercion phrase, or generic command wording together with a cue that names an AI."""
    if not text:
        return False
    folded = normalize_confusables(text)
    low = folded.lower()
    if _FAKE_DELIMITER.search(folded) or _COERCION_INJECTION_RE.search(folded):
        return True
    if any(p in low for p in _AI_PATTERNS):
        return True
    return bool(_AI_CUE_RE.search(folded)) and any(p in low for p in _GENERIC_VOCAB)


def _injection_signal(text: str) -> tuple[str, str] | None:
    """None when detect_injection is quiet or only generic IT wording matched in visible text;
    ("hidden_instructions", line) when the text is aimed at an AI; ("hidden_commands", line) when generic wording
    sits in text the reader cannot see (white or tiny text, zero-width characters, an HTML comment)."""
    if not detect_injection(text):
        return None
    cleaned, fragments, stealth_hits = strip_hidden_content(text)
    auto_q, reason = should_auto_quarantine(text)
    pieces = [cleaned, *fragments, *_decode_suspicious_base64(cleaned),
              *(m.group("inner") for m in _HIDDEN_ATTACHMENT_RE.finditer(text))]
    if reason == "bidi_rtl_override" or any(_ai_directed(c) for c in pieces):
        hit = next((ln for ln in text.splitlines() if ln.strip() and _ai_directed(ln)), None)
        if hit is None:
            hit = next((c for c in pieces if _ai_directed(c)), "(hidden text)")
        return "hidden_instructions", _line(hit)
    if auto_q or stealth_hits > 0 or fragments:
        return "hidden_commands", _line(next((f for f in fragments if f.strip()), "(hidden text)"))
    return None



def asks_to_email_line(text: str) -> str | None:
    """The sentence that asks to "send an email", when that phrase is the only thing detect_injection holds the text
    for: visible text, nothing hidden, no word to an AI. Otherwise None. It decides whether to ASK the owner; the
    message stays held until the owner answers."""
    if not detect_injection(text) or detect_injection(text, owner_chat=True) or _AI_CUE_RE.search(text):
        return None
    _cleaned, fragments, stealth_hits = strip_hidden_content(text)
    if stealth_hits or fragments:
        return None
    hit = next((s for s in re.split(r"(?<=[.!?。！？])\s+|\n", text)
                if "send an email" in normalize_confusables(s).lower()), None)
    return _line(hit) if hit else None


def assess_message(sender: str, subject: str, body: str, meta: dict[str, Any] | None = None) -> list[MailWarning]:
    """Warnings for one message, worst first. Pure: no model, no network, nothing opened or fetched."""
    meta = meta if isinstance(meta, dict) else {}
    sender, subject, body = str(sender or ""), str(subject or ""), str(body or "")[:MAX_TEXT]
    text = f"{subject}\n{body}"
    found: dict[str, MailWarning] = {}

    def add(w: MailWarning) -> None:
        found.setdefault(w.code, w)

    # the mail was forwarded from PolyU Outlook: read the original sender, and for an FW: the inner one
    inner = _forwarded_sender(subject, body)
    display, addr = parseaddr(inner or sender)
    sender_domain = clean_host(addr.rsplit("@", 1)[-1]) if "@" in addr else ""
    if not sender_domain and not inner:
        sender_domain = clean_host(meta.get("from_domain"))
    links = _links(meta)
    reply_dom = clean_host(meta.get("reply_to_domain"))
    delegated = not inner and _campus_delivery(sender_domain, reply_dom, links)

    # 1. instructions aimed at an AI assistant (generic IT wording alone is not one; see _injection_signal)
    sig = _injection_signal(text)
    if sig:
        add(_mk(sig[0], CODES[sig[0]][1], CODES[sig[0]][2], sig[1]))

    # 2. claims to be PolyU / a bank / a courier, but the sender's domain is not theirs
    if sender_domain:
        for brand in _claims(display, subject):
            if brand == "PolyU" and delegated:
                continue
            if not _host_belongs_to(sender_domain, brand):
                add(_mk("brand_mismatch",
                        f"It says it is from {brand}, but the sender's address ({sender_domain}) is not {brand}'s.",
                        f"佢話自己係 {brand}，但寄件人地址（{sender_domain}）唔係 {brand} 嘅。",
                        f"From: {display or addr}", (sender_domain,)))
                break

    # 3. look-alike domains in the sender or any link
    if sender_domain and not _host_belongs_to(sender_domain, "PolyU"):
        brand = lookalike_brand(sender_domain)
        if brand:
            add(_mk("lookalike_sender",
                    f"The sender's address ({sender_domain}) imitates {brand}'s real address.",
                    f"寄件人地址（{sender_domain}）扮成 {brand} 嘅真實地址。", f"From: {addr}", (sender_domain,)))
    for lk in links:
        brand = lookalike_brand(lk["host"])
        if brand:
            add(_mk("lookalike_link",
                    f"A link goes to {lk['host']}, which imitates {brand}'s real website. I did not open it.",
                    f"有連結指向 {lk['host']}，扮成 {brand} 嘅真實網站。我冇打開。",
                    f"link text: {lk['text'] or '(none)'} -> {lk['host']}", (lk["host"],)))
            break

    # 4. link text shows one domain but the link goes to another
    for lk in links:
        shown = [d for d in text_domains(lk["text"]) if d != lk["host"]]
        if not shown or is_neutral_host(lk["host"]):
            continue
        if any(registrable(d) == registrable(lk["host"]) or _under(lk["host"], d) for d in text_domains(lk["text"])):
            continue
        d = shown[0]
        if is_polyu_host(lk["host"]) and not lookalike_brand(lk["host"]):
            continue  # the link really goes to a PolyU host (t.edm.polyu.edu.hk is PolyU's own bulk-mail redirect)
        d_is_brand = is_trusted_host(d)
        if is_tracker_host(lk["host"]):
            if sender_domain and registrable(d) == registrable(sender_domain):
                continue  # a newsletter from the organisation itself, sent through its mailing service
            if d_is_brand:
                add(_mk("link_via_tracker",
                        f"A link says {d} but really goes through {lk['host']}, a link shortener or tracker. I did not open it.",
                        f"有連結寫住 {d}，實際上經過 {lk['host']}（短網址或追蹤服務）。我冇打開。",
                        f"link text: {lk['text']} -> {lk['host']}", (d, lk["host"])))
            continue
        add(_mk("link_mismatch",
                f"The link says {d} but goes to {lk['host']}. I did not open it.",
                f"連結寫住 {d}，但實際去 {lk['host']}。我冇打開。",
                f"link text: {lk['text']} -> {lk['host']}", (d, lk["host"])))
        break

    # 5. asks to log in / verify / reset through a link that is not official
    claimed_brands = _claims(display, subject)
    claimed_mismatch = bool(claimed_brands) and (
        not sender_domain or any(not _host_belongs_to(sender_domain, b) for b in claimed_brands)
    )
    claimed = claimed_mismatch or bool(_ACCOUNT_CLAIM.search(text))
    pressure = _pressure_evidence(text)
    own_site_ok = bool(sender_domain) and lookalike_brand(sender_domain) is None  # links to the sender's own site
    foreign = [lk for lk in links if lk["scheme"] in ("http", "https") and not is_trusted_host(lk["host"])
               and not is_neutral_host(lk["host"])
               and not (own_site_ok and registrable(lk["host"]) == registrable(sender_domain))]
    strong, weak = _STRONG_LOGIN.search(text), _WEAK_LOGIN.search(text)
    if foreign and (strong or weak):
        only_trackers = all(is_tracker_host(lk["host"]) for lk in foreign)
        hot = claimed or bool(pressure)
        phrase = _first_line_matching(text, _STRONG_LOGIN if strong else _WEAK_LOGIN)
        host = foreign[0]["host"]
        if (strong and not only_trackers) or (hot and (strong or weak)):
            add(_mk("login_link",
                    f"It asks you to log in, verify or reset an account through {host}, which is not an official school or bank address. I did not open it.",
                    f"佢叫你經 {host} 登入、驗證或重設帳戶，呢個唔係學校或銀行嘅官方地址。我冇打開。",
                    phrase, (host,)))
        else:
            add(_mk("login_link_unverified",
                    f"It asks you to log in through {host}, which is not on my list of official addresses. I did not open it.",
                    f"佢叫你經 {host} 登入，呢個唔喺我嘅官方名單入面。我冇打開。", phrase, (host,)))

    # 6. asks for a password, OTP, PIN, ID, card or bank details
    trusted_sender = bool(sender_domain) and is_trusted_host(sender_domain)
    secret_ev = ident_ev = ""
    for sentence in _SENTENCE_SPLIT.split(text):
        if not sentence.strip() or _NEGATION.search(sentence):
            continue
        if not secret_ev and _ASK_SECRET.search(sentence):
            secret_ev = sentence
        elif not ident_ev and _ASK_IDENT.search(sentence):
            ident_ev = sentence
    if secret_ev or ident_ev:
        if secret_ev or not trusted_sender or foreign:
            add(_mk("credential_request", CODES["credential_request"][1], CODES["credential_request"][2],
                    secret_ev or ident_ev))
        else:
            add(_mk("credential_request_soft", CODES["credential_request_soft"][1],
                    CODES["credential_request_soft"][2], ident_ev))

    # 7. urgency together with a payment or account threat
    if pressure:
        add(_mk("urgent_threat", CODES["urgent_threat"][1], CODES["urgent_threat"][2], pressure))

    # 8. Reply-To on a different domain
    from_dom = sender_domain or clean_host(meta.get("from_domain"))
    if reply_dom and from_dom and registrable(reply_dom) != registrable(from_dom) and not delegated:
        add(_mk("reply_to_differs",
                f"Replies would go to {reply_dom}, not to {from_dom}.",
                f"回覆會寄去 {reply_dom}，唔係 {from_dom}。", f"Reply-To: {reply_dom}", (reply_dom, from_dom)))

    # 9. risky attachments (names only)
    for att in (meta.get("attachments") if isinstance(meta.get("attachments"), list) else [])[:MAX_ATTACHMENTS]:
        if not isinstance(att, dict):
            continue
        why = attachment_risk(str(att.get("name") or ""), [str(x) for x in (att.get("inner") or [])][:50])
        if why:
            add(_mk("risky_attachment", f"An attachment is risky: {why}. I did not open it.",
                    "有附件屬高風險類型，我冇打開。", f"attachment: {att.get('name')}"))
            break

    # 10. a bare IP address as a link
    for lk in links:
        if _is_ip(lk["host"]):
            add(_mk("ip_link", f"A link goes to the number address {lk['host']} instead of a website name. I did not open it.",
                    f"有連結指向數字地址 {lk['host']}，而唔係網站名稱。我冇打開。", f"link text: {lk['text']}", (lk["host"],)))
            break

    # 11. bank / payment mail: reuse the finance detector instead of a second copy of its rules
    try:
        from secretary.collectors.gmail import is_finance_email
        if is_finance_email(sender, subject):
            from secretary.pipeline.finance import detect_phishing_invoice
            flag = detect_phishing_invoice(text, sender=sender)
            if flag is not None and flag.flag_type == "phishing_invoice":
                add(_mk("finance_phishing", CODES["finance_phishing"][1], CODES["finance_phishing"][2],
                        flag.evidence_quote))
    except Exception:  # noqa: BLE001 - the finance reader must never stop a warning from being made
        pass

    # A brand-ish sender domain alone is common in real marketing (bank dining / card promos), and a
    # high warning holds the mail back from the promo filter. Keep it high only when the mail also asks
    # for something (another high sign) or imitates PolyU, which no legitimate sender does.
    ls = found.get("lookalike_sender")
    if ls is not None and "PolyU" not in ls.reason_en and not any(
            w.severity == HIGH for c, w in found.items() if c != "lookalike_sender"):
        found["lookalike_sender"] = dataclasses.replace(ls, severity=MEDIUM)

    return sort_warnings(found.values())


def check_row(sender: str, title: str, body: str, meta_json: str | None) -> list[MailWarning]:
    """assess_message for a stored message (meta_json is the raw_item column, or None)."""
    import json
    meta: dict[str, Any] = {}
    if meta_json:
        try:
            parsed = json.loads(meta_json)
            meta = parsed if isinstance(parsed, dict) else {}
        except ValueError:
            meta = {}
    return assess_message(sender, title, body, meta)


# ---------------------------------------------------------------------------------------------------
# showing a warning
# ---------------------------------------------------------------------------------------------------

def defang_host(host: str) -> str:
    """polyu-login.co -> polyu-login[.]co: Discord does not turn it into a link."""
    return host.replace(".", "[.]")


_DOMAINISH = re.compile(r"(?<![\w@])((?:[a-z0-9-]+\.)+[a-z]{2,24})(?![\w-])", re.I)


def defang_text(text: str, hosts: Iterable[str] = ()) -> str:
    """Every host name (the known ones and anything shaped like one) with its dots bracketed, and http(s)://
    written hxxp(s):// so nothing in it is a link."""
    out = re.sub(r"\bhttp(s?)://", r"hxxp\1://", str(text or ""), flags=re.I)
    for h in sorted({h for h in hosts if h}, key=len, reverse=True):
        out = out.replace(h, defang_host(h))
    return _DOMAINISH.sub(lambda m: defang_host(m.group(1)), out)


def render(w: MailWarning, lang: str = "en", *, safe: bool = False) -> dict[str, str]:
    """One warning as plain strings. `safe=True` defangs host names (Discord and chat); the dashboard sends
    the plain form and shows it with textContent."""
    reason = w.reason_zh if lang == "zh-HK" else w.reason_en
    evidence = w.evidence_line
    if safe:
        reason, evidence = defang_text(reason, w.hosts), defang_text(evidence, w.hosts)
    return {"code": w.code, "severity": w.severity, "headline": w.headline_zh if lang == "zh-HK" else w.headline_en,
            "reason": reason, "evidence": evidence}


def chat_text(warnings: list[MailWarning], lang: str = "en") -> str:
    """The reply to 'is this email safe?': reasons in plain words, host names defanged, or the no-signs line."""
    zh = lang == "zh-HK"
    if not warnings:
        return (NO_WARNING_ZH if zh else NO_WARNING_EN) + " " + (NOT_OPENED_ZH if zh else NOT_OPENED_EN)
    head = "我見到以下警告：" if zh else (
        "I found warning signs." if has_high(warnings) else "I found some things to be careful about.")
    lines = [head]
    for w in warnings[:8]:
        r = render(w, lang, safe=True)
        mark = {"high": "!!", "medium": "!", "low": "-"}.get(w.severity, "-")
        lines.append(f"{mark} {r['headline']}: {r['reason']}")
    lines.append(NOT_OPENED_ZH if zh else NOT_OPENED_EN)
    lines.append("唔好撳連結、唔好回覆，如有懷疑請直接向學校或銀行查詢。" if zh else
                 "Do not click links or reply. If in doubt, contact your school or bank directly.")
    return "\n".join(lines)
