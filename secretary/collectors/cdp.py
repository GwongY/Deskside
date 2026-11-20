"""CDP browser connection helper and session expiry detection."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Generator
from urllib.parse import urlparse

from playwright.sync_api import Browser, sync_playwright


class CDPConnectionError(Exception):
    """Raised when the agent Chrome window cannot be reached over CDP."""


class SessionExpired(PermissionError):
    """The site sent the agent Chrome to a login page: the owner must sign in again."""


EXPIRED_HOSTS = {
    "login.microsoftonline.com",
    "adfs.polyu.edu.hk",
    "login.polyu.edu.hk",
}

EXPIRED_PATHS = (
    "/webapps/login",
    "/login",
    "/adfs/ls",
)

EXPIRED_TITLES = (
    "sign in",
    "login",
    "polyu netid",
    "authentication",
)


def is_session_expired(url: str, title: str = "", body_text: str = "") -> bool:
    """Return True if the URL or title indicates a session expired / login redirect."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path.lower()
    title_lower = title.lower()

    if any(h in host for h in EXPIRED_HOSTS):
        return True

    if any(path.startswith(p) for p in EXPIRED_PATHS):
        return True

    if any(phrase in title_lower for phrase in EXPIRED_TITLES):
        return True

    return False


@contextmanager
def connect_cdp(cdp_url: str = "http://127.0.0.1:9333") -> Generator[Browser, None, None]:
    """Connect to a running Chrome profile over CDP."""
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.connect_over_cdp(cdp_url)
            except Exception as e:
                raise CDPConnectionError(f"Could not connect to Chrome on {cdp_url}: {e}") from e
            try:
                yield browser
            finally:
                browser.close()
    except CDPConnectionError:
        raise
    except Exception as e:
        raise CDPConnectionError(f"Playwright error connecting to {cdp_url}: {e}") from e
