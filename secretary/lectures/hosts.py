"""Recording host checks: known hosts, student's own sites, one-time approval, look-alike refusal.

Works for any school: no school domains are hardcoded here. The student's own sites come from the
`site` table at runtime. Pure link text checks only — nothing is fetched here.
"""
from __future__ import annotations

import ipaddress
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Literal
from urllib.parse import urlsplit

from secretary.safety.allowlist import is_blocked_ip, is_site_url_allowed, normalize_host
from secretary.safety.phishing import clean_host, fold_host, lookalike_brand
from secretary.store import repo

APPROVED_HOSTS_SETTING = "lecture_approved_hosts"

# Known recording hosts (generic across schools).
DEFAULT_RECORDING_HOSTS: tuple[str, ...] = (
    # Panopto
    "panopto.com",
    "*.panopto.com",
    "*.panopto.eu",
    "*.panopto.com.au",
    "*.panopto.co.uk",
    # Zoom
    "zoom.us",
    "*.zoom.us",
    "zoomgov.com",
    "*.zoomgov.com",
    # Microsoft Stream / SharePoint
    "sharepoint.com",
    "*.sharepoint.com",
    "microsoftstream.com",
    "*.microsoftstream.com",
)

# Brand token -> real domain suffixes belonging to that recording service.
_RECORDING_BRANDS: dict[str, tuple[str, ...]] = {
    "panopto": ("panopto.com", "panopto.eu", "panopto.com.au", "panopto.co.uk"),
    "zoom": ("zoom.us", "zoomgov.com"),
    "microsoftstream": ("microsoftstream.com",),
    "sharepoint": ("sharepoint.com",),
}
_DIGIT_FOLD = str.maketrans({"0": "o", "1": "l", "3": "e", "5": "s"})
_EXTRA_LOOKALIKE_WORDS = frozenset({
    "video", "videos", "recording", "recordings", "rec", "lecture", "lectures", "class",
    "media", "stream", "watch", "play", "player", "view", "viewer", "cloud", "edu", "hk",
    "login", "logon", "signin", "portal", "secure", "security", "auth", "sso", "verify",
    "app", "web", "my", "go", "get", "online", "official", "cdn", "share", "download",
    "meeting", "meetings", "webinar",
})
_LABEL_SPLIT_RE = re.compile(r"[.\-_]")
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal")

LinkVerdict = Literal["allowed", "ask", "refused"]


@dataclass(frozen=True)
class LinkDecision:
    verdict: LinkVerdict
    host: str
    reason: str
    brand: str | None = None


def _under(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def _belongs_to_recording_brand(host: str, brand: str) -> bool:
    return any(_under(host, d) for d in _RECORDING_BRANDS.get(brand, ()))


def _is_near_token(piece: str, token: str) -> bool:
    """Exact match or single-char substitution/transposition/addition for longer brand tokens."""
    if piece == token:
        return True
    if len(token) < 4 or abs(len(piece) - len(token)) > 1:
        return False
    # Avoid flagging common unrelated short English words against "zoom"
    if token == "zoom" and piece in ("room", "rooms", "boom", "loom", "doom", "zone", "zoon"):
        return False
    if len(piece) == len(token):
        diff = [i for i in range(len(piece)) if piece[i] != token[i]]
        if len(diff) == 1:
            return True
        return (
            len(diff) == 2
            and diff[1] == diff[0] + 1
            and piece[diff[0]] == token[diff[1]]
            and piece[diff[1]] == token[diff[0]]
        )
    if len(piece) == len(token) + 1:
        return any(piece[:i] + piece[i + 1:] == token for i in range(len(piece)))
    return False


def lookalike_recording_host(host: str) -> str | None:
    """Return the recording brand a host imitates (when not genuinely under it), or None."""
    cleaned = clean_host(host)
    if not cleaned:
        return None
    # Check existing school/bank look-alike detector first
    existing_brand = lookalike_brand(cleaned)
    if existing_brand:
        return existing_brand

    folded = fold_host(cleaned)
    # If the host itself is legitimately one of the recording services, never flag it
    for brand in _RECORDING_BRANDS:
        if _belongs_to_recording_brand(cleaned, brand) and cleaned == folded:
            return None

    for candidate in dict.fromkeys((cleaned, folded)):
        # Catch subdomain spoofing like panopto.com.evil.example or zoom.us.evil.example
        for brand, domains in _RECORDING_BRANDS.items():
            for dom in domains:
                if dom in candidate and not _belongs_to_recording_brand(cleaned, brand):
                    return brand
        for raw_piece in _LABEL_SPLIT_RE.split(candidate):
            piece = raw_piece.translate(_DIGIT_FOLD)
            if not piece:
                continue
            for brand in _RECORDING_BRANDS:
                if _belongs_to_recording_brand(cleaned, brand) and cleaned == folded:
                    continue
                if _is_near_token(piece, brand):
                    return brand
                if piece.startswith(brand) and piece[len(brand):] in _EXTRA_LOOKALIKE_WORDS:
                    return brand
                if piece.endswith(brand) and piece[:-len(brand)] in _EXTRA_LOOKALIKE_WORDS:
                    return brand
    return None


def _is_unsafe_ip_or_local(host: str) -> bool:
    if host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return True
    try:
        ipaddress.ip_address(host.strip("[]"))
        # Refuse ALL IP literals (public or private) for recording links
        return True
    except ValueError:
        pass
    # Double-check blocked IP helper in case of unusual format
    if any(ch.isdigit() for ch in host) and not is_blocked_ip(host):
        return True
    return False


def check_recording_link(
    url: str,
    *,
    site_hosts: Iterable[str] = (),
    approved_hosts: Iterable[str] = (),
) -> LinkDecision:
    """Classify a recording link as `allowed`, `ask` (one-time card), or `refused`."""
    raw = (url or "").strip()
    if not raw:
        return LinkDecision("refused", "", "empty_url")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return LinkDecision("refused", "", "invalid_url")

    scheme = (parts.scheme or "").lower()
    if scheme != "https":
        return LinkDecision("refused", (parts.hostname or "").lower(), "https_required")
    if parts.username or parts.password:
        return LinkDecision("refused", (parts.hostname or "").lower(), "userinfo_not_allowed")
    if port not in (None, 443):
        return LinkDecision("refused", (parts.hostname or "").lower(), "odd_port_not_allowed")

    host = clean_host(parts.hostname or "")
    if not host or normalize_host(host) is None:
        return LinkDecision("refused", host, "invalid_host")
    if _is_unsafe_ip_or_local(host):
        return LinkDecision("refused", host, "ip_or_local_not_allowed")

    # Homoglyph/punycode or brand imitation check BEFORE checking any allowlist
    imitated = lookalike_recording_host(host)
    if imitated:
        return LinkDecision("refused", host, "lookalike_host", brand=imitated)

    # Check allowed lists: known recording hosts, student's own site hosts, and previously approved hosts
    if is_site_url_allowed(raw, DEFAULT_RECORDING_HOSTS):
        return LinkDecision("allowed", host, "known_recording_host")
    if site_hosts and is_site_url_allowed(raw, site_hosts):
        return LinkDecision("allowed", host, "student_site")
    if approved_hosts and is_site_url_allowed(raw, approved_hosts):
        return LinkDecision("allowed", host, "owner_approved_host")

    return LinkDecision("ask", host, "unknown_host")


def student_site_hosts(conn: sqlite3.Connection) -> tuple[str, ...]:
    """Allowed host patterns from the student's enabled `site` rows (no school hardcoded)."""
    hosts: list[str] = []
    rows = conn.execute("SELECT start_url, allowed_hosts FROM site WHERE enabled = 1 ORDER BY id").fetchall()
    for row in rows:
        start_host = normalize_host(urlsplit(row["start_url"] or "").hostname or "")
        if start_host:
            hosts.append(start_host)
        try:
            extra = json.loads(row["allowed_hosts"] or "[]")
        except (TypeError, ValueError):
            extra = []
        if isinstance(extra, list):
            for item in extra:
                nh = normalize_host(str(item))
                if nh:
                    hosts.append(nh)
    return tuple(dict.fromkeys(hosts))


def load_approved_hosts(conn: sqlite3.Connection) -> tuple[str, ...]:
    """Hosts the student approved once for lecture recordings."""
    raw = repo.get_setting(conn, APPROVED_HOSTS_SETTING)
    if not raw:
        return ()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return ()
    if not isinstance(data, list):
        return ()
    out = [nh for nh in (normalize_host(str(x)) for x in data) if nh]
    return tuple(dict.fromkeys(out))


def url_host_and_path(url: str) -> tuple[str, str]:
    """Return lowercased `(host, path)` for a URL string without fetching anything."""
    raw = (url or "").strip()
    if not raw:
        return "", ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return "", ""
    return clean_host(parts.hostname or ""), parts.path or "/"


def is_known_recording_host(url: str) -> bool:
    """True only for safe https links on a built-in known recording host (not unknown or look-alike)."""
    decision = check_recording_link(url, site_hosts=(), approved_hosts=())
    return decision.verdict == "allowed" and decision.reason == "known_recording_host"


def approve_recording_host(conn: sqlite3.Connection, host: str, *, now: datetime) -> str:
    """Save a student-approved recording host after re-checking it is safe and not a look-alike."""
    decision = check_recording_link(f"https://{(host or '').strip()}/")
    if decision.verdict == "refused":
        raise ValueError(f"Refused recording host ({decision.reason}).")
    current = list(load_approved_hosts(conn))
    if decision.host not in current:
        current.append(decision.host)
        repo.set_setting(conn, APPROVED_HOSTS_SETTING, json.dumps(current))
        repo.audit(conn, "owner", "lecture_host_approved", {"host": decision.host}, now=now)
    return decision.host
