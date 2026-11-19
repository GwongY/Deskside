"""URL domain allowlist for collectors and opportunity scout."""
from __future__ import annotations

from urllib.parse import urlparse
import fnmatch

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
