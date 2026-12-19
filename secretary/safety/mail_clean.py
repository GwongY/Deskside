"""Mail cleaning report (docs/LOYAL_UPGRADES_SPEC.md A4).

HTML mail is already turned into plain text before the model reads it (`collectors/gmail._clean_html_text`), and
hidden text, comments and inline images are stripped (`safety/untrusted.strip_hidden_content`). This module adds the
part people can see: it removes active and tracking content from the HTML first, and COUNTS what it removed, so
item detail and Home can say "Cleaned before the model read it: 3 trackers, 1 script".

Pure and offline: regexes and `html.parser` only. Nothing is fetched, rendered or followed, ever. The report holds
counts and host names of trackers only, never content.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlsplit

# Hosts that only serve open/click tracking (matched on the host name, never on the whole URL text).
# A pixel from any host also counts when it is tiny or hidden.
TRACKER_DOMAINS = (
    "list-manage.com", "mailchimp.com", "mcusercontent.com", "sendgrid.net", "mandrillapp.com", "mailgun.org",
    "hubspotemail.net", "hubspotlinks.com", "hs-analytics.net", "pardot.com", "mktoresp.com", "exct.net",
    "exacttarget.com", "constantcontact.com", "createsend.com", "cmail19.com", "cmail20.com", "mailjet.com",
    "sparkpostmail.com", "doubleclick.net", "google-analytics.com", "emltrk.com", "t.co", "lnks.gd",
    "qualtrics-tracking.com",
)
TRACKER_LABELS = ("click", "clicks", "trk", "track", "tracking", "pixel", "emltrk", "links", "lnk")
_TRACK_PARAMS = ("url", "u", "redirect", "redirect_url", "target", "dest", "destination", "r", "link", "q")

_BLOCK_TAGS = ("script", "style", "iframe", "object", "embed", "form", "noscript", "svg", "video", "audio")
_BLOCK_RE = {t: re.compile(rf"<{t}\b[\s\S]*?</{t}\s*>|<{t}\b[^>]*/?>", re.IGNORECASE) for t in _BLOCK_TAGS}
_IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_SRC_RE = re.compile(r"""\bsrc\s*=\s*(["']?)([^"'\s>]+)\1""", re.IGNORECASE)
_EVENT_ATTR_RE = re.compile(r"""\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_JS_HREF_RE = re.compile(r"""\bhref\s*=\s*(["']?)\s*(?:javascript|vbscript|data):[^"'>]*\1""", re.IGNORECASE)
_SIZE_RE = re.compile(r"""\b(width|height)\s*=\s*["']?\s*(\d+)""", re.IGNORECASE)
_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?\b|"
                              r"(?:width|height)\s*:\s*[01]px", re.IGNORECASE)
_STYLE_ATTR_RE = re.compile(r"""\bstyle\s*=\s*(["'])(.*?)\1""", re.IGNORECASE | re.DOTALL)
MAX_TRACKER_HOSTS = 5


@dataclass
class CleaningReport:
    remote_images: int = 0      # <img src="http..."> removed (never loaded)
    tracking_pixels: int = 0    # of those, tiny / hidden images or images from a known tracker host
    scripts: int = 0            # <script> blocks
    active_content: int = 0     # iframe, object, embed, form, svg, audio, video, noscript blocks
    event_handlers: int = 0     # onload= / onclick= ... attributes
    script_links: int = 0       # javascript:, vbscript:, data: links
    tracking_links: int = 0     # links that go through a known tracker or redirect host
    tracker_hosts: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return (self.remote_images + self.scripts + self.active_content + self.event_handlers
                + self.script_links + self.tracking_links)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["total"] = self.total
        return d


def _host(url: str) -> str:
    try:
        return (urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return ""


def is_tracker_url(url: str) -> bool:
    host = _host(url if "://" in (url or "") else "https://" + (url or "").lstrip("/"))
    if not host:
        return False
    if any(host == d or host.endswith("." + d) for d in TRACKER_DOMAINS):
        return True
    return host.split(".", 1)[0] in TRACKER_LABELS


def unwrap_tracking_link(url: str) -> str:
    """For display only: the address a redirect link names in its query (?url=, ?u=, ...). Never followed.
    Returns the input when no target is named or the target is not http(s)."""
    try:
        query = parse_qs(urlsplit(url).query)
    except ValueError:
        return url
    for key in _TRACK_PARAMS:
        for value in query.get(key, []):
            target = unquote(value).strip()
            if target.lower().startswith(("http://", "https://")):
                return target
    return url


def _note_tracker(report: CleaningReport, url: str) -> None:
    host = _host(url)
    if host and host not in report.tracker_hosts and len(report.tracker_hosts) < MAX_TRACKER_HOSTS:
        report.tracker_hosts.append(host)


def _is_pixel(tag: str) -> bool:
    sizes = [int(v) for _k, v in _SIZE_RE.findall(tag)]
    if sizes and min(sizes) <= 2:
        return True
    style = " ".join(m[1] for m in _STYLE_ATTR_RE.findall(tag))
    return bool(_HIDDEN_STYLE_RE.search(style))


class _LinkCounter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


def clean_html(html: str) -> tuple[str, CleaningReport]:
    """Remove active and tracking content from mail HTML. Returns (safer HTML, counts of what was removed).
    The caller still strips the remaining tags; links stay in place (they are listed for phishing checks)."""
    report = CleaningReport()
    out = html or ""

    report.scripts = len(_BLOCK_RE["script"].findall(out))
    for tag in _BLOCK_TAGS:
        found = _BLOCK_RE[tag].findall(out)
        if tag not in ("script", "style"):
            report.active_content += len(found)
        out = _BLOCK_RE[tag].sub(" ", out)

    def _img(m: re.Match[str]) -> str:
        tag = m.group(0)
        src_m = _SRC_RE.search(tag)
        src = src_m.group(2) if src_m else ""
        if src.lower().startswith(("http://", "https://", "//")):
            report.remote_images += 1
            if _is_pixel(tag) or is_tracker_url(src):
                report.tracking_pixels += 1
                _note_tracker(report, src if not src.startswith("//") else "https:" + src)
        return " "

    out = _IMG_RE.sub(_img, out)
    out, report.event_handlers = _EVENT_ATTR_RE.subn("", out)
    out, report.script_links = _JS_HREF_RE.subn("", out)

    counter = _LinkCounter()
    try:
        counter.feed(out)
        counter.close()
    except Exception:  # noqa: BLE001 - broken HTML: keep what was counted
        pass
    for href in counter.hrefs:
        if is_tracker_url(href) or unwrap_tracking_link(href) != href:
            report.tracking_links += 1
            _note_tracker(report, href)
    return out, report


def summary_line(report: dict | CleaningReport | None) -> str | None:
    """"Cleaned before the model read it: 3 trackers, 1 script." or None when nothing was removed."""
    if report is None:
        return None
    d = report.as_dict() if isinstance(report, CleaningReport) else dict(report)
    parts: list[str] = []

    def add(n: int, one: str, many: str) -> None:
        if n:
            parts.append(f"{n} {one if n == 1 else many}")

    trackers = int(d.get("tracking_pixels", 0)) + int(d.get("tracking_links", 0))
    add(trackers, "tracker", "trackers")
    add(int(d.get("remote_images", 0)) - int(d.get("tracking_pixels", 0)), "remote image", "remote images")
    add(int(d.get("scripts", 0)) + int(d.get("script_links", 0)) + int(d.get("event_handlers", 0)),
        "script", "scripts")
    add(int(d.get("active_content", 0)), "embedded frame or form", "embedded frames or forms")
    add(int(d.get("hidden_instructions", 0)), "hidden instruction", "hidden instructions")
    if not parts:
        return None
    return "Cleaned before the model read it: " + ", ".join(parts) + "."
