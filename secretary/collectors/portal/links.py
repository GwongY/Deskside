"""The safe link list (docs/PORTAL_READER_SPEC.md section 5.2). Pure code: no browser, no model.

A RawLink from capture.py becomes a numbered Candidate only when ALL of these hold, checked here:
- it is an <a href> with an https URL, or an element with role link / tab / menuitem / treeitem (a menu item
  with no href is clicked by its visible text and role, never by a selector the page could steer);
- it is not inside a <form>, is not a button and has no type=submit / reset / image;
- its URL (when it has one) is https on one of the site's allowed hosts (safety/allowlist.is_site_url_allowed:
  no IP literal, no user:pass@, no odd port), so an outside host such as evil.example is never listed;
- its text, title, aria-label and URL match none of the danger words (sign out, delete, submit, pay,
  settings, ...; DANGER_WORDS can be extended in config, never shrunk);
- its text does not look like an instruction to an AI (safety/untrusted.detect_injection);
- it was not visited this run, and it is not a duplicate.
Links to files (PDF, DOCX, XLSX, ICS) on allowed hosts go to a separate list: they are read as files.

What the model sees is only `[n] <visible text, max 80 chars>  (<path>)` (render_link_list), inside the
untrusted wrapper. Text from the site never becomes an instruction, and the model can only answer numbers.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import urldefrag, urlsplit

from secretary.collectors.portal.capture import LINK_ROLES, RawLink
from secretary.safety.allowlist import is_site_url_allowed
from secretary.safety.untrusted import detect_injection

MAX_CANDIDATES = 60
MAX_TEXT_SHOWN = 80
FILE_EXTS = (".pdf", ".docx", ".xlsx", ".ics")

# The fixed danger list (spec section 5.2) plus a few more of the same kind. Whole words / phrases, matched
# case-insensitively on the folded text; URLs are matched by their path and query words.
DANGER_WORDS: tuple[str, ...] = (
    "sign out", "signout", "sign off", "log out", "logout", "log off", "logoff", "delete", "remove", "drop",
    "withdraw", "submit", "enrol", "enroll", "unenrol", "unenroll", "register", "pay", "payment", "payments",
    "checkout", "apply", "accept", "confirm", "change password", "password", "settings", "preferences",
    "upload", "cancel",
    "登出", "刪除", "删除", "提交", "退選", "退选", "付款", "確認", "确认", "註銷", "注销", "設定", "设置", "上載",
)
_BAD_TYPES = {"submit", "reset", "image", "button", "file", "password"}
_JS_BAD = re.compile(r"submit|\.post\b|post\(|form|location\s*=|window\.open|http", re.I)
_ZH = re.compile(r"[㐀-鿿]")


@dataclass(frozen=True)
class Candidate:
    """One numbered safe link. `url` None = a menu item / tab clicked by its role and visible text."""

    n: int
    text: str
    url: str | None
    path: str
    role: str = "link"
    frame_url: str = ""
    title: str = ""
    aria_label: str = ""


@dataclass
class SafeLinks:
    candidates: list[Candidate] = field(default_factory=list)
    files: list[str] = field(default_factory=list)  # file URLs on allowed hosts
    refused: Counter = field(default_factory=Counter)  # reason -> count (no link text kept)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").casefold()


def _danger_re(words: Iterable[str]) -> re.Pattern[str]:
    parts = []
    for w in dict.fromkeys(_fold(x).strip() for x in words):
        if not w:
            continue
        if _ZH.search(w):
            parts.append(re.escape(w))
        else:
            parts.append(r"(?<![a-z0-9])" + r"[\s_\-]*".join(re.escape(p) for p in w.split()) + r"(?![a-z0-9])")
    return re.compile("|".join(parts) or r"(?!x)x")


_DEFAULT_RE = _danger_re(DANGER_WORDS)


def danger_pattern(extra: Iterable[str] = ()) -> re.Pattern[str]:
    """The fixed list plus extra words from config (never fewer than the fixed list)."""
    extra = tuple(w for w in extra if w and w.strip())
    return _danger_re((*DANGER_WORDS, *extra)) if extra else _DEFAULT_RE


def _url_words(url: str | None) -> str:
    if not url:
        return ""
    parts = urlsplit(url)
    return re.sub(r"[/?&=.+%:;,]+", " ", f"{parts.path} {parts.query}")


def danger_hit(*texts: str | None, extra: Iterable[str] = ()) -> bool:
    rx = danger_pattern(extra)
    return any(rx.search(_fold(t or "")) for t in texts)


def normalize_visit(url: str) -> str:
    """The key a visited page is remembered by: no fragment, lower-case scheme and host."""
    u = urldefrag(url or "")[0]
    p = urlsplit(u)
    return f"{p.scheme.lower()}://{(p.hostname or '').lower()}{p.path or '/'}" + (f"?{p.query}" if p.query else "")


def is_file_url(url: str | None) -> bool:
    return bool(url) and urlsplit(url).path.lower().endswith(FILE_EXTS)


def refuse_reason(link: RawLink, *, allowed_hosts: Iterable[str], extra_danger: Iterable[str] = ()) -> str | None:
    """Why this link can never be opened, or None when it passes every rule. Checked again at click time."""
    role = (link.role or "").lower()
    if link.tag in ("button", "input") or role == "button" or role not in LINK_ROLES:
        return "not_a_link"
    if link.in_form:
        return "in_form"
    if (link.type_attr or "").lower() in _BAD_TYPES:
        return "submit_type"
    raw = (link.raw_href or "").strip().lower()
    if raw.startswith(("mailto:", "tel:", "data:", "file:", "ftp:", "vbscript:")):
        return "not_get"
    if raw.startswith("javascript:") and _JS_BAD.search(raw):
        return "script_link"
    if link.href is not None and not is_site_url_allowed(link.href, allowed_hosts):
        return "outside_host"
    if raw.startswith("http:"):
        return "outside_host"
    if danger_hit(link.text, link.title, link.aria_label, _url_words(link.href), extra=extra_danger):
        return "danger_word"
    label = " ".join(x for x in (link.text, link.title, link.aria_label) if x)
    if not label.strip():
        return "no_text"
    if detect_injection(label):
        return "injection_text"
    return None


def safe_links(links: Iterable[RawLink], *, allowed_hosts: Iterable[str], visited: Iterable[str] = (),
               extra_danger: Iterable[str] = (), limit: int = MAX_CANDIDATES) -> SafeLinks:
    """The numbered safe list (1..n) for one page, plus file links. Refusals are counted by reason only."""
    allowed = tuple(allowed_hosts)
    seen_visits = {normalize_visit(v) for v in visited}
    out = SafeLinks()
    seen: set[tuple] = set()
    for link in links:
        reason = refuse_reason(link, allowed_hosts=allowed, extra_danger=extra_danger)
        if reason:
            out.refused[reason] += 1
            continue
        if link.href is not None:
            if is_file_url(link.href):
                if link.href not in out.files:
                    out.files.append(link.href)
                continue
            key: tuple = ("url", normalize_visit(link.href))
            if key[1] in seen_visits:
                out.refused["visited"] += 1
                continue
        else:
            key = ("role", link.frame_url, link.role, _fold(link.text))
        if key in seen:
            continue
        seen.add(key)
        if len(out.candidates) >= limit:
            out.refused["over_limit"] += 1
            continue
        text = (link.text or link.aria_label or link.title)[:MAX_TEXT_SHOWN]
        path = urlsplit(link.href).path[:80] if link.href else f"({link.role})"
        out.candidates.append(Candidate(n=len(out.candidates) + 1, text=text, url=link.href, path=path or "/",
                                        role=link.role, frame_url=link.frame_url, title=link.title[:80],
                                        aria_label=link.aria_label[:80]))
    return out


def candidate_refusal(c: Candidate, *, allowed_hosts: Iterable[str], extra_danger: Iterable[str] = ()) -> str | None:
    """The same rules at click time, on the candidate itself (ReadOnlyPage.click_link)."""
    link = RawLink(href=c.url, text=c.text, title=c.title, aria_label=c.aria_label, role=c.role,
                   tag="a" if c.url else "span", frame_url=c.frame_url, raw_href=c.url or "")
    return refuse_reason(link, allowed_hosts=allowed_hosts, extra_danger=extra_danger)


def render_link_list(candidates: Iterable[Candidate]) -> str:
    """What the model sees: number, visible text and path only. Never attributes, never full HTML."""
    lines = []
    for c in candidates:
        text = " ".join((c.text or "").split())[:MAX_TEXT_SHOWN]
        lines.append(f"[{c.n}] {text}  ({c.path})")
    return "\n".join(lines)


def danger_words_from(raw: str | None) -> tuple[str, ...]:
    """The owner's extra danger words (PORTAL_DANGER_WORDS, comma or line separated). They only add to the list."""
    return tuple(w.strip() for w in (raw or "").replace("\n", ",").split(",") if w.strip())[:100]


def url_path(url: str | None) -> str:
    """Path and query of a URL, for showing the owner where a step went (never the host's secrets)."""
    p = urlsplit(url or "")
    return (p.path or "/") + (f"?{p.query}" if p.query else "")


_FILE_LINK_RE = re.compile(r"\.(?:pdf|docx?|xlsx?|pptx?|zip|rar|7z|csv|ics|exe|msi|dmg|pkg|mp[34]|png|jpe?g)$", re.I)


def openable_links(obs: Any, opened: Iterable[str]) -> list[tuple[str, str]]:
    """(name, address) of the plain links on an observed page that only open another page of the same website and
    were not opened before, each address once. For the agent loop's fast picker."""
    def address(url: str) -> str:
        return url.split("#", 1)[0].rstrip("/")

    here = urlsplit(obs.url)
    seen = {address(obs.url), *opened}
    labels = Counter(str(c.label or "").casefold() for c in obs.controls if c.kind == "link")
    out: list[tuple[str, str]] = []
    for c in obs.controls:
        if c.kind != "link" or c.tier != "T0" or not c.url:
            continue
        to = urlsplit(c.url)
        name = " ".join(str(c.label or "").split())[:80]
        if (to.scheme != "https" or to.netloc != here.netloc or address(c.url) in seen or not name
                or len(c.url) > 500 or _FILE_LINK_RE.search(to.path)):
            continue
        seen.add(address(c.url))
        near = " ".join(str(c.near or "").split())[:60] if labels[str(c.label or "").casefold()] > 1 else ""
        out.append((f"{name} ({near})" if near else name, c.url))
    return out
