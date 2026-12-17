"""URL domain allowlist and SSRF IP-block rules for collectors and opportunity scout."""
from __future__ import annotations

import ipaddress
import re
from typing import Iterable
from urllib.parse import parse_qs, unquote, urlparse, urlsplit, urlunsplit

_IPV4_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_IPV6_ULA = ipaddress.ip_network("fc00::/7")
_IPV6_LINK_LOCAL = ipaddress.ip_network("fe80::/10")
_IPV6_MULTICAST = ipaddress.ip_network("ff00::/8")


def is_blocked_ip(ip_str: str) -> bool:
    """Block private, loopback, link-local, multicast, reserved, unspecified, and CGNAT IPs (IPv4 & IPv6)."""
    try:
        ip = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _IPV4_CGNAT:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and (
        ip in _IPV6_ULA or ip in _IPV6_LINK_LOCAL or ip in _IPV6_MULTICAST
    ):
        return True
    return False

ALLOWED_PATTERNS = (
    # PolyU domains
    "*.polyu.edu.hk",
    "polyu.edu.hk",
    "*.polyu.hk",
    "polyu.hk",
    # Microsoft & Identity
    "login.microsoftonline.com",
    "adfs.polyu.edu.hk",
    # Official Student Opportunity & Partner Domains
    "*.cyberport.hk",
    "cyberport.hk",
    "*.hkstp.org",
    "hkstp.org",
    "*.gov.hk",
    "gov.hk",
    "*.ieee.org",
    "ieee.org",
)


def normalize_url(url: str | None) -> str:
    """Canonical form for comparing links: lower-case scheme/host, no default port, no #fragment.

    Used to bind the exact link into a signed T2 approval and re-check it before fetching."""
    if not url:
        return ""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    try:
        port = parts.port
    except ValueError:  # malformed port: compare the raw text, never fetch
        return url.strip()
    netloc = host if port is None or (scheme, port) in (("http", 80), ("https", 443)) else f"{host}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def is_allowed_url(url: str, allowlist: tuple[str, ...] = ALLOWED_PATTERNS) -> bool:
    """Return True if the URL's hostname matches one of the allowed patterns."""
    try:
        parsed = urlparse(url)
        hostname = (parsed.hostname or "").lower()
        if not hostname:
            return False

        for pattern in allowlist:
            if pattern.startswith("*."):
                suffix = pattern[1:]  # e.g. .polyu.edu.hk
                if hostname.endswith(suffix) or hostname == pattern[2:]:
                    return True
            elif hostname == pattern.lower():
                return True

        return False
    except Exception:
        return False


# ---------- per-site hosts (docs/PORTAL_READER_SPEC.md section 3) ----------

_HOST_RE = re.compile(r"^(?:\*\.)?(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}$")


def normalize_host(text: str) -> str | None:
    """A host name or "*.domain" pattern, lower-case; None when it is not a valid public host name.
    IP addresses, localhost, single labels, ports and paths are refused (the SSRF guard for site hosts)."""
    host = (text or "").strip().lower().rstrip(".")
    if not host or not _HOST_RE.match(host):
        return None
    bare = host[2:] if host.startswith("*.") else host
    if bare == "localhost" or bare.endswith((".localhost", ".local", ".internal")):
        return None
    return host


def run_allowlist(site_hosts: Iterable[str] = ()) -> tuple[str, ...]:
    """The allowed set for a collection run: the fixed list (PolyU, identity, opportunity scout) plus the
    allowed_hosts of every enabled site profile. Invalid hosts are dropped."""
    extra = [h for h in (normalize_host(x) for x in site_hosts) if h]
    return ALLOWED_PATTERNS + tuple(h for h in dict.fromkeys(extra) if h not in ALLOWED_PATTERNS)


def is_site_url_allowed(url: str, allowed_hosts: Iterable[str]) -> bool:
    """True only for an https URL on one of a site's own allowed hosts (exact host or "*.domain").
    IP-literal hosts are refused whatever the list says (SSRF block); so are user:pass@ and odd ports."""
    try:
        parts = urlsplit((url or "").strip())
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return False
    if parts.scheme.lower() != "https" or not host or parts.username or parts.password:
        return False
    if port not in (None, 443):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    for pattern in allowed_hosts or ():
        p = normalize_host(pattern)
        if p is None:
            continue
        if p.startswith("*."):
            if host == p[2:] or host.endswith(p[1:]):
                return True
        elif host == p:
            return True
    return False


def read_url(url: str) -> tuple[str, str, str, dict[str, list[str]]]:
    """(scheme, host, path, query parameters) read out of the text of a link. Nothing is fetched.

    A malformed link reads as ('', '', '', {}). Used by safety/phishing.py so that module needs no urllib."""
    try:
        parts = urlsplit(url.strip())
        return parts.scheme.lower(), (parts.hostname or "").lower(), parts.path, parse_qs(parts.query)
    except ValueError:
        return "", "", "", {}


def unquote_url(text: str) -> str:
    return unquote(text)
