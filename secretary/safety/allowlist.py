"""URL domain allowlist and SSRF IP-block rules for collectors and opportunity scout."""
from __future__ import annotations

import ipaddress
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
