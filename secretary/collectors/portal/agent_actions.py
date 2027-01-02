"""Tiered, observation-bound browser action engine for generic website control.

Instead of hardcoding one scraper per university page (GPA, credits, timeslots, announcements...),
this module gives the agent a general set of safe, numbered interactive controls extracted from ANY
page — links, tabs, menu items, pagination buttons, read-only dropdown filters (<select>), search
inputs, and tables — while enforcing the repository's 4-tier permission model and NVIDIA NOCA's
five out-of-model controls:

- T0 (automatic): observe, scroll, extract_table, back, non-danger links/tabs/menus, read-only
  filter dropdowns, and search/filter inputs.
- T2 (exact-call approval card): general buttons or form inputs that may mutate state. The engine
  pauses and emits an exact ApprovalRequest bound to the live URL and snapshot_hash.
- T2 always (never automatic, even if other words look safe): submit, confirm, register, enrol,
  accept, decline, swap, add / add to cart, join, book, apply, upload, send, save. The owner approves the
  exact call; nothing in this group runs by itself.
- T3 (hard-blocked, no executor): password/OTP/auth/payment fields, login/SSO, delete, drop,
  withdraw, final submit / confirm registration, checkout, pay, place or confirm an order.

Pure module: no Playwright import, no network, no LLM calls.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from html import unescape
from html.parser import HTMLParser
from typing import Any, Iterable, Literal
from urllib.parse import urldefrag, urljoin, urlsplit


from secretary.collectors.portal.capture import capture_html
from secretary.collectors.portal.links import danger_hit
from secretary.safety.untrusted import detect_injection, strip_hidden_content

ControlKind = Literal["link", "tab", "menuitem", "treeitem", "button", "select", "input", "checkbox", "radio"]
ActionKind = Literal["click", "select", "search"]
Tier = Literal["T0", "T2", "T3"]

MAX_CONTROLS = 100
MAX_LABEL_CHARS = 80
MAX_VALUE_CHARS = 200
MAX_OPTIONS = 60

_T3_INPUT_TYPES = {"password", "file", "hidden"}
_T3_FIELD_RE = re.compile(
    r"\b(password|passwd|passcode|otp|2fa|mfa|pin|cvv|cvc|card\s*number|credit\s*card|bank\s*account|"
    r"hkid|passport|secret|token|ssn)\b|密碼|密码|驗證碼|验证码|信用卡|銀行|银行|身份證|身份证",
    re.I,
)
_AUTH_WORD_RE = re.compile(r"\b(?:sign\s*in|log\s*in|login|signin|sign\s*out|signout|log\s*out|logout)\b|登入|登录|登出",
                           re.IGNORECASE)
_T3_ACTION_RE = re.compile(
    r"\b(sign\s*in|log\s*in|login|signin|sign\s*out|signout|log\s*out|logout|delete|remove|drop|"
    r"withdraw|unenrol|unenroll|final\s*submit|confirm\s*(?:registration|submission|order|payment)|"
    r"pay|payment|checkout|transfer|purchase|submit\s*(?:application|form|order|assignment)|"
    r"report\s+(?:this\s+message\s+as\s+)?(?:phishing|spam|junk|abuse)|mark\s+as\s+(?:spam|junk|phishing)|"
    r"block\s+sender|unsubscribe)\b|"
    r"登入|登录|登出|刪除|删除|退選|退选|付款|繳費|缴费|轉賬|转账|確認提交|确认提交|註銷|注销|"
    r"舉報|檢舉|垃圾郵件|封鎖寄件人|取消訂閱",
    re.I,
)
# Buttons that place or pay for an order: T3 on web pages and in apps the owner added. Kept apart from _T3_ACTION_RE, which
# also reads goals and file names. Short words count only as the whole label, so "Order history", "Sort order", "Buy milk" on
# a shopping list and "購買紀錄" stay what they were.
_PRICE = r"(?:(?:hk|us|nt)?\$|[£€¥]|(?:hkd|usd|rmb|cny)\b)\s*\d"
_ORDER_END = r"(?:[\W\d_]|hkd|usd|rmb|cny|(?:hk|us|nt)(?=\$)|元|件|button|掣|按鈕|按钮)*$"
_ORDER_ZH = (r"(?:購買|购买|訂購|订购|搶購|抢购|買入|买入|買單|买单|埋單|埋单|落單|落单|下單|下单|結帳|結賬|结账|结帐|支付|轉帳|转帐|"
             r"過數|过数|增值|充值|捐款)")
_ORDER_RE = re.compile(
    r"\b(?:buy|order|donate)\s*(?:it\s+|this\s+)?now\b(?!\s+(?:being|available|open|shipped|ready)\b)|"
    r"\b(?<!how to )(?:place|complete|finali[sz]e|finish|submit|send|confirm)\s+(?:(?:my|your|the|this|an?)\s+)?"
    r"(?:order|purchase|bid|bet)\b(?!\s+(?:history|status|details?|list|forms?|numbers?)\b)|"
    r"\b(?:buy|order|subscribe|upgrade|donate|rent|renew|top\s*up|unlock)(?:\s+(?:it|this|now))?\W*(?:(?:for|at)\s+)?" + _PRICE + r"|"
    r"\b(?:buy|order|subscribe|upgrade|donate|rent|renew|unlock)\b.{1,30}\bfor\s+" + _PRICE + r"|"
    r"\bbuy\s+(?:it\s+|this\s+)?with\b|"
    r"^\W*(?:the\s+)?(?:buy(?:\s+(?:it|this))?|pre-?order|top\s*up|add\s+funds|"
    r"(?:(?:proceed|go|continue)\s+to\s+|(?:secure|express|guest)\s+)?check[\s-]?out)(?:\s+now)?" + _ORDER_END + r"|"
    r"(?:立即|立刻|馬上|马上|即時|即时|即刻|直接|確認|确认|一鍵|一键)" + _ORDER_ZH + r"(?!紀錄|記錄|记录|時間|时间|詳情|详情)|"
    r"(?<!已)(?:提交|送出|確認|确认|完成)(?:訂單|订单)(?!紀錄|記錄|记录|詳情|详情|狀態|状态|編號|编号)|"
    r"^\W*(?:我要|去|前往|繼續|继续|即)?" + _ORDER_ZH + _ORDER_END)
# The same in a name from the page's code ("woocommerce_checkout_place_order", "btnBuyNow") and in a link's own path.
_ORDER_NAME_RE = re.compile(r"\b(?:buy|order|donate)\s?now\b|\b(?:place|complete|submit|confirm|finali[sz]e)\s?order\b")
_ORDER_PATH_RE = re.compile(r"/(?:buy-?now|(?:place|complete|submit|confirm)-?order)(?=$|[/?#.])", re.I)
ORDER_REASON = "Placing or paying for an order is yours to do."
# Never automatic, whatever kind of control or other words it has: these change something on the site
# (sign up, add a course, accept an offer, send a form). They pause for an exact-call owner approval (T2).
BOOK_ACTION_PAT = (
    r"(?:(?:^|[:|–—•·]|\s[-/]\s)\s*(?:please\s+)?book\b"
    r"(?!\s+(?:is|was|are|were|has|have|due|loan|loans|return|returns|list|lists|club|"
    r"chapter|chapters|title|titles|review|reviews|store|shop|fair|shelf|catalogue|catalog)\b)"
    r"|\b(?:to|quick|instant)\s+book\b|\b(?:pre|re)-?book\b)"
)
_T2_FORCE_RE = re.compile(
    r"\b(submit|confirm|register|enrol|enroll|accept|decline|swap|apply(?!\s+filters?\b)|add|join|reserve|"
    r"upload|send|save)\b|"
    + BOOK_ACTION_PAT
    + r"|提交|確認|确认|註冊|注册|報名|报名|選課|选课|加入|預約|预约|申請|申请|上載|上传",
    re.I,
)
_T0_BUTTON_RE = re.compile(
    r"\b(next|prev|previous|more|load\s*more|show\s*more|expand|collapse|view|details?|open|search|"
    r"find|filter|sort|refresh|reset\s*filter|page\s*\d+|go|apply\s*filters?|close|dismiss|back|all|"
    r"academic|semesters?|terms?|gpa|grades?|credits?|timetables?|schedules?|courses?|timeslots?|"
    r"announcements?|notices?|deadlines?|calendars?|dashboard|home|menu|modules?|assignments?|"
    r"activity\s*stream|organi[sz]ations?|tools|syllabus|content)\b|"
    r"下一頁|下一页|上一頁|上一页|展開|展开|收起|搜尋|搜索|查詢|查询|篩選|筛选|查看|詳情|详情|"
    r"返回|全部|學期|学期|成績|成绩|學分|学分|時間表|时间表|課程|课程|公告|通告",
    re.I,
)
_T0_INPUT_RE = re.compile(
    r"\b(search|query|keyword|filter|course|subject|code|term|semester|year|dept|department|find|q)\b|"
    r"搜尋|搜索|查詢|查询|關鍵字|关键字|篩選|筛选|科目|課程|课程|學期|学期",
    re.I,
)
_WS = re.compile(r"[ \t\r\f\v\xa0]+")


def _fold(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text or "").casefold().split())


def _clean(text: str) -> str:
    return _WS.sub(" ", unescape(text or "")).strip()


def places_an_order(label: str, name: str = "", url: str = "", *, title: bool = False) -> bool:
    """Does this button place or pay for an order? `title`: the label is the title of a page, so only its first words count."""
    found = _ORDER_RE.search(_fold(label))
    if found and not (title and found.start()):
        return True
    words = _fold(re.sub(r"[\W_]+|(?<=[a-z])(?=[A-Z])", " ", name or ""))
    return _ORDER_NAME_RE.search(words) is not None or _ORDER_PATH_RE.search((url or "").replace("_", "-")) is not None


@dataclass(frozen=True)
class InteractiveControl:
    """One visible, numbered interactive control extracted from a page."""

    n: int
    kind: ControlKind
    label: str
    url: str | None = None
    tag: str = ""
    type_attr: str = ""
    name: str = ""
    value: str = ""
    options: tuple[str, ...] = ()
    in_form: bool = False
    frame_url: str = ""
    tier: Tier = "T0"
    block_reason: str = ""
    # Which copy of this (kind, label) it is on its page or frame, counted from 0 in page order, so two
    # "View" buttons are told apart when the browser finds them again.
    occurrence: int = 0
    source: str = "html"  # "html" | "aria" | "point"
    near: str = ""  # the table row or heading it belongs to; shown only when labels repeat ("Read more")


@dataclass
class PageObservation:
    """Fresh, snapshot-hashed view of a web page for observation-bound actions."""

    url: str
    title: str = ""
    text: str = ""
    tables: list[list[list[str]]] = field(default_factory=list)
    controls: list[InteractiveControl] = field(default_factory=list)
    has_password: bool = False
    autofilled_signin: bool = False
    hidden_attack: bool = False
    snapshot_hash: str = ""

    def __post_init__(self) -> None:
        if not self.snapshot_hash:
            self.snapshot_hash = compute_observation_hash(self.url, self.controls, self.text)


def compute_observation_hash(url: str, controls: Iterable[InteractiveControl], text: str = "") -> str:
    """Deterministic hash binding an action to the exact page URL, controls, and top content."""
    parts = [url or "", (text or "")[:500]]
    for c in controls:
        parts.append(f"{c.n}|{c.kind}|{c.label}|{c.url or ''}|{c.tier}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def compute_stable_signature(url: str, controls: Iterable[InteractiveControl]) -> str:
    """What must not change for an approved step to still be safe on a single-page app that redraws: the page
    address without its # part, and every control in order (kind, label, tier, link path). Text that ticks (a
    clock, a counter) and session tokens in link queries are left out; a re-sorted list or a new button is not."""
    parts = [(url or "").split("#", 1)[0]]
    for c in controls:
        link = (c.url or "").split("#", 1)[0].split("?", 1)[0]
        parts.append(f"{c.kind}|{c.label}|{c.tier}|{link}|{c.frame_url or ''}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


# A calendar's own view buttons, matched as the whole label ("Today", "Week view"): they only change what is shown.
_VIEW_BUTTON_RE = re.compile(
    r"\s*(?:today|day|(?:work\s*)?week|month|year|agenda|list|grid|board|timeline)(?:\s+view)?\s*"
    r"|\s*(?:今天|今日|日|週|周|星期|月|年|議程|议程|清單|列表)(?:視圖|视图|檢視)?\s*", re.I)


# "Show opening hours" outside a form only unfolds text, like "View ..." and "Show more", which are already T0. The thing shown
# must be information: "Show interest" may tell someone something, so it still needs a card.
_SHOW_BUTTON_RE = re.compile(
    r"\s*show\s+(?:\w+\s+){0,3}(?:hours|times?|address(?:es)?|map|answers?|info|information|results?|list|table|prices?|fees?|contacts?|text)\s*"
    r"|\s*(?:\u986f\u793a|\u663e\u793a).{0,8}(?:\u6642\u9593|\u65f6\u95f4|\u5730\u5740|\u5730\u5716|\u5730\u56fe|\u8cc7\u6599|\u8d44\u6599|\u7d50\u679c|\u7ed3\u679c|\u6536\u8cbb|\u6536\u8d39)\s*", re.I)


# Pages that only show something. A link to one is named after its text ("Reminder: register for the talk by Friday").
_READING_PATH_RE = re.compile(
    r"/(?:announcements?|discussion_topics|news|notices?|events?|articles?|messages?|calendar_events)/[^?#]*\d[^?#]*$", re.I)


def _is_title_of_a_page(kind: str, label: str, url: str | None, in_form: bool) -> bool:
    """A plain link to one announcement or event whose long label is that page's title, not the name of a step.
    A label that starts with the action word is still treated as the step."""
    if kind != "link" or in_form or not url or len(label.split()) < 5 or urlsplit(url).query:
        return False
    return _READING_PATH_RE.search(url) is not None and _T2_FORCE_RE.match(label.strip()) is None


def classify_control(
    *,
    kind: ControlKind,
    label: str,
    url: str | None = None,
    type_attr: str = "",
    name: str = "",
    in_form: bool = False,
    extra_danger: Iterable[str] = (),
) -> tuple[Tier, str]:
    """Classify one control into T0 (auto-safe), T2 (needs approval), or T3 (hard-blocked)."""
    combined = f"{label} {name} {url or ''}".strip()
    t = (type_attr or "").lower()

    if kind == "input" and t in _T3_INPUT_TYPES:
        return "T3", f"sensitive input type ({t})"
    if kind in ("input", "select") and _T3_FIELD_RE.search(f"{label} {name}"):
        return "T3", "sensitive credential or identity field"
    if _T3_ACTION_RE.search(combined):
        if _AUTH_WORD_RE.search(combined):
            return "T3", "authentication action (sign-in or sign-out is yours to do)"
        return "T3", "This cannot be undone."
    if label and detect_injection(label):
        return "T3", "label reads like an instruction to an AI"
    title = _is_title_of_a_page(kind, label, url, in_form)
    if kind not in ("input", "select") and places_an_order(label, name, url or "", title=title):
        return "T3", ORDER_REASON
    if kind not in ("input", "select") and not title and any(_T2_FORCE_RE.search(p) for p in (label, name) if p):
        return "T2", "changes something on the site (submit/register/add), so it needs your approval"

    if kind in ("link", "tab", "menuitem", "treeitem"):
        if danger_hit("" if title else label, (url or "").replace("/", " "), extra=extra_danger):
            return "T2", "risky link label (requires approval)"
        return "T0", ""

    if kind == "select":
        if danger_hit(label, extra=extra_danger):
            return "T2", "dropdown requires approval"
        return "T0", ""

    if kind == "input":
        if t == "search" or _T0_INPUT_RE.search(f"{label} {name}"):
            return "T0", ""
        return "T2", "form text input requires approval"

    if kind == "button":
        if t in ("submit", "reset") and not _T0_BUTTON_RE.search(label):
            return "T2", "submit button requires approval"
        if _VIEW_BUTTON_RE.fullmatch(label) and not in_form and not danger_hit(label, extra=extra_danger):
            return "T0", ""
        label_for_danger = (
            re.sub(r"\bapply\s+filters?\b", "filter", label, flags=re.I)
            if not any("apply" in w.casefold() for w in extra_danger)
            else label
        )
        if _T0_BUTTON_RE.search(label) and not danger_hit(label_for_danger, extra=extra_danger):
            return "T0", ""
        if _SHOW_BUTTON_RE.fullmatch(label) and not in_form and not danger_hit(label, extra=extra_danger):
            return "T0", ""
        return "T2", "general button click requires approval"

    return "T2", "interactive control requires approval"


_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})


class _ControlParser(HTMLParser):
    def __init__(self, base_url: str, frame_url: str, extra_danger: tuple[str, ...]) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base_url
        self.frame_url = frame_url
        self.extra_danger = extra_danger
        self.controls: list[InteractiveControl] = []
        self._skip: list[str] = []
        self._hidden: list[str] = []
        self._form = 0
        self._heading = ""  # text of the last heading, and of the table row being read
        self._heading_buf: list[str] | None = None
        self._row: list[str] | None = None
        self._label_buf: list[str] | None = None
        self._stack: list[dict[str, Any]] = []
        self._select: dict[str, Any] | None = None
        self._in_option = False
        self._option_buf: list[str] = []

    def _resolve(self, href: str) -> str | None:
        h = (href or "").strip()
        if not h or h.startswith("#") or h.lower().startswith(("javascript:", "mailto:", "tel:", "data:", "file:")):
            return None
        try:
            return urldefrag(urljoin(self.base, h))[0]
        except ValueError:
            return None

    def _add(self, *, kind: ControlKind, label: str, url: str | None = None, tag: str = "",
             type_attr: str = "", name: str = "", value: str = "", options: tuple[str, ...] = ()) -> None:
        if len(self.controls) >= MAX_CONTROLS:
            return
        clean_label = _clean(label)[:MAX_LABEL_CHARS]
        if not clean_label and kind not in ("input", "select"):
            return
        if not clean_label:
            clean_label = _clean(name or type_attr or kind)[:MAX_LABEL_CHARS]
        tier, reason = classify_control(
            kind=kind, label=clean_label, url=url, type_attr=type_attr,
            name=name, in_form=self._form > 0, extra_danger=self.extra_danger,
        )
        label_near = ""
        if kind in ("input", "select", "checkbox", "radio") and self._label_buf is not None:
            cand = _clean(" ".join(self._label_buf)).replace(clean_label, "").strip(" :：")
            if cand and _fold(cand) != _fold(clean_label):
                label_near = cand
        row_near = _clean(" ".join(self._row or [])).replace(clean_label, "").strip()
        near = (label_near or row_near or self._heading)[:60]
        self.controls.append(InteractiveControl(
            n=len(self.controls) + 1,
            kind=kind,
            label=clean_label,
            url=url,
            tag=tag,
            type_attr=type_attr,
            name=name[:60],
            value=value[:MAX_VALUE_CHARS],
            options=options[:MAX_OPTIONS],
            in_form=self._form > 0,
            frame_url=self.frame_url,
            tier=tier,
            block_reason=reason,
            near=near,
        ))

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        t = tag.lower()
        a = {k.lower(): (v or "") for k, v in attrs}
        void = t in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
                     "track", "wbr", "frame"}
        if self._hidden or self._skip:
            if not void:
                (self._hidden if self._hidden else self._skip).append(t)
            return
        if "hidden" in a or a.get("aria-hidden", "").lower() == "true":
            if not void:
                self._hidden.append(t)
            return
        if t in {"script", "style", "noscript", "template", "svg"}:
            if not void:
                self._skip.append(t)
            return
        if t in _HEADINGS:
            self._heading_buf = []
        elif t == "tr":
            self._row = []
        if t == "label":
            self._label_buf = []
            return
        if t == "form":
            self._form += 1
            return
        if t == "select":
            self._select = {
                "label": a.get("aria-label") or a.get("title") or a.get("name") or a.get("id") or "dropdown",
                "name": a.get("name") or "",
                "options": [],
            }
            return
        if t == "option" and self._select is not None:
            self._in_option = True
            self._option_buf = []
            return
        if t == "input":
            itype = (a.get("type") or "text").lower()
            if itype == "hidden":
                return
            kind: ControlKind = "checkbox" if itype == "checkbox" else "radio" if itype == "radio" else (
                "button" if itype in ("button", "submit", "reset") else "input"
            )
            label = (a.get("aria-label") or a.get("placeholder") or a.get("title")
                     or (a.get("value") if kind == "button" else "") or a.get("name") or itype)
            self._add(kind=kind, label=label, tag="input", type_attr=itype,
                      name=a.get("name") or "", value=a.get("value") or "")
            return
        role = (a.get("role") or "").lower()
        if t == "a" and (a.get("href") or role in ("link", "tab", "menuitem", "treeitem", "button")):
            k: ControlKind = role if role in ("tab", "menuitem", "treeitem", "button") else "link"  # type: ignore[assignment]
            self._stack.append({"tag": t, "kind": k, "url": self._resolve(a.get("href") or ""),
                                "aria": a.get("aria-label") or a.get("title") or "", "type": "",
                                "name": a.get("name") or "", "buf": []})
        elif t == "button" or role in ("button", "tab", "menuitem", "treeitem", "link"):
            k = "button" if t == "button" else role  # type: ignore[assignment]
            self._stack.append({"tag": t, "kind": k, "url": None,
                                "aria": a.get("aria-label") or a.get("title") or "",
                                "type": (a.get("type") or "").lower(),
                                "name": a.get("name") or "", "buf": []})

    def handle_data(self, data: str) -> None:
        if self._hidden or self._skip:
            return
        if self._in_option:
            self._option_buf.append(data)
        for frame in self._stack:
            frame["buf"].append(data)
        if self._heading_buf is not None:
            self._heading_buf.append(data)
        if self._row is not None:
            self._row.append(data)
        if self._label_buf is not None and not self._in_option and self._select is None:
            self._label_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._hidden:
            if t == self._hidden[-1]:
                self._hidden.pop()
            return
        if self._skip:
            if t == self._skip[-1]:
                self._skip.pop()
            return
        if t in _HEADINGS and self._heading_buf is not None:
            self._heading, self._heading_buf = _clean(" ".join(self._heading_buf)), None
        elif t in ("tr", "table"):
            self._row = None
        if t == "label":
            self._label_buf = None
            return
        if t == "form" and self._form > 0:
            self._form -= 1
            return
        if t == "option" and self._in_option and self._select is not None:
            opt = _clean("".join(self._option_buf))
            if opt and len(self._select["options"]) < MAX_OPTIONS:
                self._select["options"].append(opt[:80])
            self._in_option = False
            self._option_buf = []
            return
        if t == "select" and self._select is not None:
            sel = self._select
            self._select = None
            self._add(kind="select", label=sel["label"], tag="select", name=sel["name"],
                      options=tuple(sel["options"]))
            return
        if self._stack and self._stack[-1]["tag"] == t:
            item = self._stack.pop()
            label = " ".join(item["buf"]) or item["aria"]
            self._add(kind=item["kind"], label=label, url=item["url"], tag=t,
                      type_attr=item["type"], name=item["name"])


def extract_controls(
    html: str,
    base_url: str,
    *,
    frame_url: str = "",
    extra_danger: Iterable[str] = (),
) -> list[InteractiveControl]:
    """Extract numbered, tier-classified interactive controls from raw HTML (hidden DOM stripped)."""
    cleaned, _fragments, _hits = strip_hidden_content(html or "")
    parser = _ControlParser(base_url, frame_url, tuple(extra_danger))
    parser.feed(cleaned)
    return with_occurrences(parser.controls)


def _locate_kind(kind: str) -> str:
    """Controls the browser finds the same way share one count (an input button is a 'button')."""
    return kind


def with_occurrences(controls: Iterable[InteractiveControl]) -> list[InteractiveControl]:
    """Number repeated (frame, kind, label) controls 0, 1, 2 ... in page order."""
    seen: dict[tuple[str, str, str], int] = {}
    out: list[InteractiveControl] = []
    for c in controls:
        key = (c.frame_url, _locate_kind(c.kind), _fold(c.label))
        k = seen.get(key, 0)
        seen[key] = k + 1
        out.append(replace(c, occurrence=k) if c.occurrence != k else c)
    return out


def renumber(controls: Iterable[InteractiveControl]) -> list[InteractiveControl]:
    """Give a merged list (page + frames + accessibility tree) the numbers 1..N again."""
    return [replace(c, n=i) for i, c in enumerate(controls, 1)][:MAX_CONTROLS]


# ---- accessibility tree (Playwright aria_snapshot): widgets that page.content() cannot show, such as
# controls inside shadow DOM, and labelled charts / images whose only text is their accessible name.

_ARIA_LINE = re.compile(r'^(?P<indent>\s*)-\s+(?P<role>[a-z]+)(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?(?P<rest>.*)$')
_ARIA_CONTROL_ROLES: dict[str, ControlKind] = {
    "link": "link", "button": "button", "tab": "tab", "menuitem": "menuitem", "treeitem": "treeitem",
    "checkbox": "checkbox", "radio": "radio", "combobox": "select", "listbox": "select",
    "textbox": "input", "searchbox": "input",
}
_ARIA_TEXT_ROLES = {"img", "figure", "heading", "cell", "status", "alert", "progressbar", "meter", "math"}


def parse_aria_snapshot(snapshot: str) -> tuple[list[tuple[str, str]], list[str]]:
    """(role, name) of each control and the names of text-like nodes in a Playwright aria snapshot."""
    controls: list[tuple[str, str]] = []
    texts: list[str] = []
    for line in (snapshot or "").splitlines()[:4000]:
        m = _ARIA_LINE.match(line)
        if not m:
            continue
        role = m.group("role")
        name = (m.group("name") or "").replace('\\"', '"').strip()
        if not name:
            rest = (m.group("rest") or "").strip()
            if rest.startswith(":"):
                name = rest[1:].strip().strip('"')
        if not name:
            continue
        if role in _ARIA_CONTROL_ROLES:
            controls.append((role, name[:MAX_LABEL_CHARS]))
        elif role in _ARIA_TEXT_ROLES:
            texts.append(name[:300])
    return controls, texts


def aria_controls(
    snapshot: str,
    *,
    known: Iterable[InteractiveControl],
    frame_url: str = "",
    extra_danger: Iterable[str] = (),
) -> tuple[list[InteractiveControl], list[str]]:
    """Controls the accessibility tree shows that the HTML did not (same tier rules), plus its text names."""
    pairs, texts = parse_aria_snapshot(snapshot)
    known_list = list(known)
    near_counts = Counter(
        (_locate_kind(c.kind), _fold(c.near))
        for c in known_list
        if c.kind in ("input", "select", "checkbox", "radio") and c.near
    )
    have = {(_locate_kind(c.kind), _fold(c.label)) for c in known_list}
    for c in known_list:
        lk = _locate_kind(c.kind)
        if c.name:
            have.add((lk, _fold(c.name)))
        if c.kind in ("input", "select", "checkbox", "radio") and c.near and near_counts[(lk, _fold(c.near))] == 1:
            have.add((lk, _fold(c.near)))
    out: list[InteractiveControl] = []
    hidden_text = " ".join(texts)
    for role, name in pairs:
        kind = _ARIA_CONTROL_ROLES[role]
        if (kind, _fold(name)) in have:
            continue
        have.add((kind, _fold(name)))
        tier, reason = classify_control(kind=kind, label=name, type_attr="search" if role == "searchbox" else "",
                                        extra_danger=extra_danger)
        out.append(InteractiveControl(n=0, kind=kind, label=_clean(name)[:MAX_LABEL_CHARS], tag=role,
                                      type_attr="search" if role == "searchbox" else "", frame_url=frame_url,
                                      tier=tier, block_reason=reason, source="aria"))
    if detect_injection(hidden_text):
        texts = []  # an accessible name that talks to an AI is dropped, not read
    return out, texts


def control_from_point(info: dict[str, Any] | None, *, extra_danger: Iterable[str] = ()) -> InteractiveControl | None:
    """The real element under a vision click, as the browser reports it (document.elementFromPoint and its
    nearest clickable ancestor). Its tier comes from its own text and attributes, never the model's label."""
    if not isinstance(info, dict) or not info.get("tag"):
        return None
    tag = str(info.get("tag") or "").lower()
    role = str(info.get("role") or "").lower()
    itype = str(info.get("type") or "").lower()
    label = _clean(str(info.get("label") or ""))[:MAX_LABEL_CHARS]
    if tag == "iframe":
        return InteractiveControl(n=0, kind="button", label=label or "embedded frame", tag=tag, tier="T2",
                                  block_reason="the point is inside an embedded frame", source="point")
    if tag == "input" and itype in ("checkbox", "radio"):
        kind: ControlKind = itype  # type: ignore[assignment]
    elif tag == "input" and itype in ("button", "submit", "reset", "image"):
        kind = "button"
    elif tag in ("input", "textarea") or role in ("textbox", "searchbox"):
        kind = "input"
    elif tag == "select" or role in ("combobox", "listbox"):
        kind = "select"
    elif tag == "a" or role == "link":
        kind = "link"
    elif role in ("tab", "menuitem", "treeitem"):
        kind = role  # type: ignore[assignment]
    else:
        kind = "button"
    href = str(info.get("href") or "") or None
    tier, reason = classify_control(kind=kind, label=label, url=href, type_attr=itype,
                                    name=str(info.get("name") or ""), extra_danger=extra_danger)
    if not label and kind != "input":
        tier, reason = "T2", "nothing readable under that point"
    return InteractiveControl(n=0, kind=kind, label=label or kind, url=href, tag=tag, type_attr=itype,
                              name=str(info.get("name") or "")[:60], in_form=bool(info.get("in_form")),
                              tier=tier, block_reason=reason, source="point")


def observe_html(url: str, html: str, *, extra_danger: Iterable[str] = ()) -> PageObservation:
    """Build a complete PageObservation (text, tables, controls, snapshot_hash) from raw HTML."""
    cap = capture_html(html, url)
    controls = extract_controls(html, url, extra_danger=extra_danger)
    has_pw = cap.has_password or any(c.kind == "input" and c.type_attr == "password" for c in controls)
    return PageObservation(
        url=url,
        title=cap.title,
        text=cap.text,
        tables=cap.tables,
        controls=controls,
        has_password=has_pw,
        hidden_attack=cap.hidden_attack,
    )


MAX_FRAMES = 6
FRAME_TEXT_CHARS = 4_000


def observe_parts(
    url: str,
    html: str,
    *,
    frames: Iterable[tuple[str, str]] = (),
    aria: str | None = None,
    extra_danger: Iterable[str] = (),
) -> PageObservation:
    """One observation from the main page, its same-site frames and the accessibility tree.

    Frames come as (frame_url, html); the caller passes only frames on the site's allowed hosts. The
    accessibility snapshot adds controls the HTML does not show (shadow DOM widgets) and the names of
    labelled charts and images. Every control keeps its frame and its copy number so it is found again."""
    base = observe_html(url, html, extra_danger=extra_danger)
    controls = list(base.controls)
    texts = [base.text]
    tables = list(base.tables)
    has_pw = base.has_password
    hidden = base.hidden_attack
    for frame_url, frame_html in list(frames)[:MAX_FRAMES]:
        cap = capture_html(frame_html, frame_url)
        controls.extend(extract_controls(frame_html, frame_url, frame_url=frame_url, extra_danger=extra_danger))
        if cap.text:
            texts.append(cap.text[:FRAME_TEXT_CHARS])
        tables.extend(cap.tables)
        has_pw = has_pw or cap.has_password
        hidden = hidden or cap.hidden_attack
    if aria:
        extra, names = aria_controls(aria, known=controls, extra_danger=extra_danger)
        controls.extend(extra)
        new_names = [n for n in names if _fold(n) not in _fold(" ".join(texts))]
        if new_names:
            texts.append("\n".join(new_names[:60]))
    has_pw = has_pw or any(c.kind == "input" and c.type_attr == "password" for c in controls)
    return PageObservation(
        url=url,
        title=base.title,
        text="\n\n".join(t for t in texts if t),
        tables=tables,
        controls=renumber(with_occurrences(controls)),
        has_password=has_pw,
        hidden_attack=hidden,
    )


def render_controls(controls: Iterable[InteractiveControl]) -> str:
    """Compact numbered rendering shown to the local LLM inside the untrusted block."""
    lines: list[str] = []
    controls = list(controls)
    copies = Counter((c.kind, _fold(c.label)) for c in controls)
    for c in controls:
        tag = f"[{c.n}] ({c.kind}, {c.tier}) {c.label}"
        if getattr(c, "near", "") and (
            copies[(c.kind, _fold(c.label))] > 1
            or (c.kind in ("input", "select") and _fold(c.near) not in _fold(c.label))
        ):
            tag += f' (at "{c.near}")'
        if c.options:
            tag += f"  options={list(c.options[:8])}"
        lines.append(tag)
    return "\n".join(lines)


class WriteNeedsApproval(RuntimeError):
    """A T0 action tried to send a non-GET request (a form post). The browser guard aborted it, so the
    step has to come back to the owner as an exact-call approval instead of running on its own."""


@dataclass(frozen=True)
class ApprovalRequest:
    """Exact-call approval payload for a T2 browser action (NVIDIA Control #4)."""

    url: str
    snapshot_hash: str
    action_kind: ActionKind
    control_n: int
    control_kind: ControlKind
    control_label: str
    value: str = ""
    reason: str = ""
    # A vision step: the 0..1000 point that was approved (the element there is checked again first).
    point: tuple[int, int] | None = None
    occurrence: int = 0
    frame_url: str = ""
    # compute_stable_signature of the page when the card was made: a redraw that keeps it is not a change
    stable_sig: str = ""


@dataclass(frozen=True)
class ActionOutcome:
    status: Literal["ok", "blocked", "stale", "error"]
    tier: Tier = "T0"
    message: str = ""


# ---------------------------------------------------------------- resuming a PolyU sign-in that needs no password

SSO_REASON = ("signs you in with the PolyU session already open in Agent Chrome; no password or code is typed, so "
              "it needs your approval")
_SSO_LABEL_RE = re.compile(
    r"^\s*(?:log\s*-?\s*in|login|sign\s*-?\s*in|signin|continue(?:\s+to\s+(?:log|sign)\s*-?\s*in)?|"
    r"single\s+sign[\s-]*on|sso|(?:polyu\s+)?(?:net\s*id\s+)?(?:login|log\s*in|sign\s*in))\s*[>›»]?\s*$|"
    r"^\s*(?:登入|登錄|登录)\s*$", re.IGNORECASE)


def _polyu(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    return host == "polyu.edu.hk" or host.endswith(".polyu.edu.hk")


def is_polyu_identity_host(host: str) -> bool:
    """A PolyU sign-in host (adfs.polyu.edu.hk and the like), where a saved session signs the owner in."""
    from secretary.collectors.cdp import is_identity_host

    return _polyu(host) and (is_identity_host(host) or (host or "").lower().split(".")[0] in ("adfs", "sso", "login",
                                                                                                "idp", "auth"))


def is_polyu_sso_hop(host: str) -> bool:
    """A host PolyU's sign-in resume may pass through: any polyu.edu.hk host, or one of PolyU's own sign-in hosts
    (Microsoft's login page included). Used only inside an approved resume; nothing is ever typed there."""
    from secretary.collectors.cdp import EXPIRED_HOSTS

    host = (host or "").lower().rstrip(".")
    return _polyu(host) or host in EXPIRED_HOSTS


def is_signin_page_host(host: str) -> bool:
    """A host whose page asks for a sign-in (PolyU's own or a known identity provider)."""
    from secretary.collectors.cdp import EXPIRED_HOSTS, is_identity_host

    host = (host or "").lower().rstrip(".")
    return is_polyu_identity_host(host) or host in EXPIRED_HOSTS or is_identity_host(host)


_SIGNIN_URL_RE = re.compile(r"(?:/|^)(?:login|signin|sign-in|sso|adfs|auth|saml|oauth|cas|idp)\b", re.I)
_SIGNIN_PAGE_RE = re.compile(r"\b(?:sign\s*in|log\s*in|login|single\s+sign-?on|sso|netid|authenticat\w*)\b", re.I)


def _sso_resume_page_ok(obs: PageObservation) -> bool:
    """True on a PolyU sign-in page with no password/code/T3 input, OR on any sign-in page whose username and
    password are already autofilled in Agent Chrome (with no OTP/code/other T3 input). Password boxes stay T3."""
    from urllib.parse import urlsplit

    host = (urlsplit(obs.url or "").hostname or "").lower()
    if obs.autofilled_signin:
        # The password input itself stays T3 (never typed into); any OTHER T3 input (OTP/2FA/PIN/HKID) blocks resume.
        if any(c.kind in ("input", "select") and c.tier == "T3" and c.type_attr != "password" for c in obs.controls):
            return False
        return True
    if obs.has_password or not _polyu(host):
        return False
    if any(c.kind in ("input", "select") and c.tier == "T3" for c in obs.controls):
        return False  # a code, PIN or identity box: this is a real sign-in form
    path = urlsplit(obs.url or "").path or ""
    return bool(
        _SIGNIN_URL_RE.search(path)
        or _SIGNIN_PAGE_RE.search(obs.title or "")
        or _SIGNIN_PAGE_RE.search((obs.text or "")[:800])
        or any(_SIGNIN_PAGE_RE.search(c.label or "") for c in obs.controls)
    )


def allow_sso_resume_control(ctrl: InteractiveControl, obs: PageObservation, *, auto: bool = False) -> InteractiveControl:
    """Downgrade one plain Login / Sign in / Continue button or link from T3 to T2 (or T0 when `auto`)
    if `_sso_resume_page_ok(obs)` holds. Password inputs and sign-out stay T3."""
    from urllib.parse import urlsplit

    if not _sso_resume_page_ok(obs):
        return ctrl
    target = (urlsplit(ctrl.url).hostname or "").lower() if ctrl.url else ""
    target_ok = obs.autofilled_signin or (not ctrl.url) or _polyu(target)
    if (ctrl.tier in ("T2", "T3") and ctrl.kind in ("button", "link") and _SSO_LABEL_RE.match(ctrl.label or "")
            and target_ok):
        return replace(ctrl, tier="T0" if auto else "T2", block_reason=SSO_REASON)
    return ctrl


def allow_sso_resume(obs: PageObservation, *, auto: bool = False) -> PageObservation:
    """Allow clicking a school Login / Sign in / Continue button when either (a) the PolyU page has no password/code
    box (existing session resume), or (b) the school sign-in page already has username and password autofilled in
    Agent Chrome (no OTP/code box). Password inputs themselves always stay T3 (never typed into). Sign-out stays T3."""
    if not _sso_resume_page_ok(obs):
        return obs
    changed = False
    out = []
    for c in obs.controls:
        nc = allow_sso_resume_control(c, obs, auto=auto)
        if nc is not c:
            changed = True
        out.append(nc)
    if not changed:
        return obs
    return PageObservation(url=obs.url, title=obs.title, text=obs.text, tables=obs.tables, controls=out,
                           has_password=obs.has_password, autofilled_signin=obs.autofilled_signin,
                           hidden_attack=obs.hidden_attack)
