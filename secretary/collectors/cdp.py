"""CDP browser connection helper and session expiry detection."""
from __future__ import annotations

import re
from contextlib import contextmanager
from typing import Generator, Iterable
from urllib.parse import urlparse

from playwright.sync_api import Browser, sync_playwright


class CDPConnectionError(Exception):
    """Raised when the agent Chrome window cannot be reached over CDP."""


class SessionExpired(PermissionError):
    """The site sent the agent Chrome to a login page: the owner must sign in again.

    `url` is the sign-in address the reader was sent to, when known (it fills a site's signin_hosts)."""

    def __init__(self, *args: object, url: str | None = None) -> None:
        super().__init__(*args)
        self.url = url


# PolyU defaults (kept for the seeded PolyU sites and the old tests); every site adds its own signin_hosts.
EXPIRED_HOSTS = {
    "login.microsoftonline.com",
    "adfs.polyu.edu.hk",
    "login.polyu.edu.hk",
}

# Well-known identity providers, for any university (docs/PORTAL_READER_SPEC.md section 7).
IDENTITY_HOSTS = (
    "login.microsoftonline.com",
    "login.microsoft.com",
    "login.live.com",
    "accounts.google.com",
    "*.okta.com",
    "*.oktapreview.com",
    "*.auth0.com",
)

# A host label (the part between dots) that names a sign-in service: adfs, sso, cas, idp, login, auth,
# alone or with a number / hyphenated part ("sso2", "login-ext", "web-login"). Whole labels, not
# substrings, so "lessons" (sso) or "author" (auth) never count.
_IDENTITY_LABEL_RE = re.compile(
    r"^(?:[a-z0-9]+-)?(?:adfs|sso|cas|idp|login|logon|signin|auth|authn|shibboleth|weblogin)(?:\d+|-[a-z0-9-]+)?$")

EXPIRED_PATHS = (
    "/webapps/login",
    "/login",
    "/adfs/ls",
)

EXPIRED_TITLES = (
    "sign in",
    "sign-in",
    "log in",
    "login",
    "polyu netid",
    "authentication",
    "登入",
    "登錄",
    "登录",
)

_INPUT_RE = re.compile(r"<input\b[^>]*>", re.IGNORECASE)
_TYPE_PASSWORD_RE = re.compile(r"""\btype\s*=\s*["']?password\b""", re.IGNORECASE)
_HIDDEN_ATTR_RE = re.compile(
    r"""\shidden(?=[\s=/>])|aria-hidden\s*=\s*["']?true|display\s*:\s*none|visibility\s*:\s*hidden""",
    re.IGNORECASE)
_H1_RE = re.compile(r"<h1\b[^>]*>([\s\S]*?)</h1>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")


def host_matches(host: str, pattern: str) -> bool:
    """Exact host, or a "*.example.edu" pattern (the domain itself and any subdomain)."""
    host = (host or "").lower().rstrip(".")
    pattern = (pattern or "").strip().lower().rstrip(".")
    if not host or not pattern:
        return False
    if pattern.startswith("*."):
        return host == pattern[2:] or host.endswith(pattern[1:])
    return host == pattern


def is_identity_host(host: str) -> bool:
    """True for a well-known identity provider host or a host with a sign-in label (adfs., sso., cas., ...)."""
    host = (host or "").lower().rstrip(".")
    if not host:
        return False
    if any(host_matches(host, p) for p in IDENTITY_HOSTS):
        return True
    return any(_IDENTITY_LABEL_RE.match(label) for label in host.split("."))


def has_visible_password_field(html: str) -> bool:
    """True when the HTML has an <input type=password> not marked hidden (best effort: no CSS is computed)."""
    for m in _INPUT_RE.finditer(html or ""):
        tag = m.group(0)
        if _TYPE_PASSWORD_RE.search(tag) and not _HIDDEN_ATTR_RE.search(tag):
            return True
    return False


def _main_heading(html: str) -> str:
    m = _H1_RE.search(html or "")
    return _TAG_RE.sub(" ", m.group(1)).strip().lower() if m else ""


def is_session_expired(url: str, title: str = "", body_text: str = "", *,
                       signin_hosts: Iterable[str] = (), site_hosts: Iterable[str] = (),
                       html: str | None = None) -> bool:
    """Return True if the page looks like a sign-in page (the owner must sign in again).

    Any of: the host is a PolyU default or one of the site's `signin_hosts`; the host is a well-known
    identity host or has a sign-in label (unless it is one of the site's own `site_hosts`); the path is a
    login path; the title or the page's main heading has sign-in words (EN / 繁 / 简); the HTML has a
    visible password field. It only reads the address and the text; it never types or clicks."""
    parsed = urlparse(url or "")
    host = (parsed.hostname or parsed.netloc or "").lower()
    path = parsed.path.lower()
    title_lower = (title or "").lower()
    own = {h.strip().lower() for h in site_hosts if h and h.strip()}

    if any(h in host for h in EXPIRED_HOSTS):
        return True
    if host and any(host_matches(host, h) for h in signin_hosts if h):
        return True
    if host and host not in own and is_identity_host(host):
        return True

    if any(path.startswith(p) for p in EXPIRED_PATHS):
        return True

    if any(phrase in title_lower for phrase in EXPIRED_TITLES):
        return True

    if html:
        heading = _main_heading(html)
        if heading and any(phrase in heading for phrase in EXPIRED_TITLES):
            return True
        if has_visible_password_field(html):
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


def _cdp_http_base(cdp_url: str) -> str | None:
    """Only the agent Chrome on this PC: http://127.0.0.1:<port> (or localhost)."""
    p = urlparse(cdp_url or "")
    if p.scheme not in ("http", "https") or (p.hostname or "") not in ("127.0.0.1", "localhost", "::1"):
        return None
    return f"http://127.0.0.1:{p.port or 9333}"


def open_tabs(cdp_url: str, *, transport=None) -> list[dict[str, str]]:  # noqa: ANN001
    """The pages open in the agent Chrome (address and title only). Read only: lists, never opens or clicks."""
    import httpx

    base = _cdp_http_base(cdp_url)
    if base is None:
        return []
    try:
        with httpx.Client(timeout=httpx.Timeout(2.0, connect=1.5), transport=transport) as h:
            data = h.get(f"{base}/json/list").json()
    except (httpx.HTTPError, ValueError):
        raise CDPConnectionError("agent Chrome not reachable") from None
    return [{"url": str(t.get("url") or ""), "title": str(t.get("title") or "")}
            for t in data if isinstance(t, dict) and t.get("type") == "page"]


def open_new_tab(cdp_url: str, url: str, *, transport=None) -> None:  # noqa: ANN001
    """Open one page in a new agent Chrome tab, for the owner to sign in there by hand. The caller checks the
    address is one of the owner's own sites; nothing is typed or clicked."""
    import httpx
    from urllib.parse import quote

    base = _cdp_http_base(cdp_url)
    if base is None or not url.startswith("https://"):
        raise CDPConnectionError("not an allowed address")
    try:
        with httpx.Client(timeout=httpx.Timeout(5.0, connect=1.5), transport=transport) as h:
            r = h.put(f"{base}/json/new?{quote(url, safe=':/?&=#%')}")
            if r.status_code == 405:  # older Chrome: GET
                r = h.get(f"{base}/json/new?{quote(url, safe=':/?&=#%')}")
            r.raise_for_status()
    except httpx.HTTPError:
        raise CDPConnectionError("agent Chrome not reachable") from None


def site_signin_states(sites: Iterable, tabs: list[dict[str, str]]) -> list[dict]:  # noqa: ANN001
    """For each enabled site: is an agent Chrome tab open on it, and does that tab look signed in?
    Judged from the address and title only (no page is read, nothing is clicked)."""
    out = []
    for s in sites:
        if not getattr(s, "enabled", True):
            continue
        own = [h for h in s.allowed_hosts if h]
        state, where = "not_open", None
        for t in reversed(tabs):
            host = (urlparse(t["url"]).hostname or "").lower()
            if host and any(host_matches(host, h) for h in own):
                expired = is_session_expired(t["url"], t["title"], signin_hosts=s.signin_hosts, site_hosts=own)
                state, where = ("signed_out" if expired else "signed_in"), host
                break
            if host and any(host_matches(host, h) for h in s.signin_hosts if h):
                state, where = "signing_in", host
        out.append({"name": s.name, "kind": s.kind, "state": state, "host": where,
                    "last_status": s.last_status, "last_run": s.last_run})
    return out
