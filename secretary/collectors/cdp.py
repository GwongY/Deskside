"""CDP browser connection helper and session expiry detection."""
from __future__ import annotations

import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Generator, Iterable
from urllib.parse import urlparse

from playwright.sync_api import Browser, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError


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


def _close_stuck_blank_tabs(cdp_url: str, *, transport=None) -> int:  # noqa: ANN001
    """Close zombie tabs stuck at title 'about:blank' with an http(s) URL so CDP attaches cleanly."""
    import httpx
    from urllib.parse import quote

    base = _cdp_http_base(cdp_url)
    if base is None:
        return 0
    try:
        with httpx.Client(timeout=httpx.Timeout(2.0, connect=1.5), transport=transport) as h:
            data = h.get(f"{base}/json/list").json()
            if not isinstance(data, list):
                return 0
            closed = 0
            for t in data:
                if not isinstance(t, dict):
                    continue
                url = str(t.get("url") or "")
                if (t.get("type") == "page" and t.get("title") == "about:blank"
                        and url.startswith(("http://", "https://"))):
                    tid = str(t.get("id") or "")
                    if not tid:
                        continue
                    try:
                        r = h.get(f"{base}/json/close/{quote(tid, safe='')}")
                        if r.status_code < 400:
                            closed += 1
                    except httpx.HTTPError:
                        continue
            return closed
    except (httpx.HTTPError, ValueError):
        return 0


TAB_ANSWER_MS = 1_500  # how long an open tab gets to show it is alive before it is left alone

# Playwright's title(), content() and evaluate() have no time limit, so one tab that stopped answering would hold its
# caller forever. Whoever runs browser calls with a limit puts a callback here; it receives a function that ends the
# driver process of the connection being made, which makes every call in flight fail at once (browser_worker.py).
DRIVER_STARTED: ContextVar[Callable[[Callable[[], None]], None] | None] = ContextVar("driver_started", default=None)
# The backstop for every other caller: a connection older than this is ended, whatever it is doing.
_CONNECTION_LIMIT_S: ContextVar[float | None] = ContextVar("connection_limit_s", default=600.0)


@contextmanager
def connection_limit(seconds: float | None) -> Generator[None, None, None]:
    """Another limit for the connections made inside (None: no limit, for a window the owner is working in)."""
    token = _CONNECTION_LIMIT_S.set(seconds)
    try:
        yield
    finally:
        _CONNECTION_LIMIT_S.reset(token)


def _driver_stopper(manager) -> Callable[[], None]:  # noqa: ANN001
    def stop() -> None:
        try:
            manager._client._transport._proc.kill()  # noqa: SLF001 - Playwright offers no way to end a stuck call
        except Exception:  # noqa: BLE001 - already gone, or another Playwright version
            pass
    return stop


def quiet_tab(context):  # noqa: ANN001, ANN201
    """A new tab behind the others. An ordinary new tab brings Agent Chrome to the front of the owner's screen when its
    window is minimised; this one leaves the window, the tab in front and the owner's keyboard as they are."""
    try:
        near = context.pages[0]
        cdp = context.new_cdp_session(near)
        try:
            home = cdp.send("Target.getTargetInfo")["targetInfo"].get("browserContextId")
            with context.expect_page(timeout=2_000) as came:
                cdp.send("Target.createTarget", {"url": "about:blank", "background": True, **({"browserContextId": home} if home else {})})
            return came.value
        finally:
            cdp.detach()
    except Exception:  # noqa: BLE001 - no tab open yet, or a browser that cannot do that
        return context.new_page()


def tab_answers(page, timeout_ms: int = TAB_ANSWER_MS) -> bool:  # noqa: ANN001
    """False when the tab does not respond (frozen, or its requests are being held). Asked before any call that has
    no time limit of its own."""
    try:
        page.locator("html").first.wait_for(state="attached", timeout=timeout_ms)
    except PlaywrightTimeoutError:
        return False
    except Exception:  # noqa: BLE001 - it answered, if only with an error
        pass
    return True


@contextmanager
def connect_cdp(cdp_url: str = "http://127.0.0.1:9333") -> Generator[Browser, None, None]:
    """Connect to a running Chrome profile over CDP, for at most `connection_limit` seconds."""
    _close_stuck_blank_tabs(cdp_url)
    timer: threading.Timer | None = None
    try:
        manager = sync_playwright()
        with manager as p:
            stop = _driver_stopper(manager)
            started = DRIVER_STARTED.get()
            if started is not None:
                started(stop)
            limit = _CONNECTION_LIMIT_S.get()
            if limit is not None:
                timer = threading.Timer(limit, stop)
                timer.daemon = True
                timer.start()
            try:
                browser = p.chromium.connect_over_cdp(cdp_url, timeout=12_000)
            except Exception as e:
                if _close_stuck_blank_tabs(cdp_url) > 0:
                    try:
                        browser = p.chromium.connect_over_cdp(cdp_url, timeout=12_000)
                    except Exception as retry_err:
                        raise CDPConnectionError(f"Could not connect to Chrome on {cdp_url}: {retry_err}") from retry_err
                else:
                    raise CDPConnectionError(f"Could not connect to Chrome on {cdp_url}: {e}") from e
            try:
                yield browser
            finally:
                browser.close()
    except CDPConnectionError:
        raise
    except Exception as e:
        raise CDPConnectionError(f"Playwright error connecting to {cdp_url}: {e}") from e
    finally:
        if timer is not None:
            timer.cancel()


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


def open_site_tabs(cdp_url: str, urls: list[str], *, transport=None) -> list[str]:  # noqa: ANN001
    """Focus matching tabs or request new ones. Never navigate an existing page or wait for its DOM."""
    import httpx
    from urllib.parse import quote

    base = _cdp_http_base(cdp_url)
    if not base:
        raise CDPConnectionError("Agent Chrome must be local")
    with httpx.Client(timeout=httpx.Timeout(3.0, connect=0.6), transport=transport) as client:
        try:
            response = client.get(f"{base}/json/list")
            response.raise_for_status()
            tabs = response.json()
            if not isinstance(tabs, list):
                raise ValueError
        except (httpx.HTTPError, ValueError):
            raise CDPConnectionError("Agent Chrome not reachable") from None
        results = []
        for url in urls:
            target = urlparse(url)
            if target.scheme != "https" or not target.hostname or target.username is not None:
                results.append("failed")
                continue
            for tab in tabs:
                if not isinstance(tab, dict) or tab.get("type") != "page":
                    continue
                current = urlparse(str(tab.get("url", "")))
                tab_id = str(tab.get("id", ""))
                if (current.scheme != "https" or current.netloc.lower() != target.netloc.lower()
                        or not re.fullmatch(r"[A-Za-z0-9_-]+", tab_id)):
                    continue
                try:
                    client.get(f"{base}/json/activate/{tab_id}").raise_for_status()
                except httpx.HTTPError:
                    continue
                results.append("existing")
                break
            else:
                try:
                    client.put(f"{base}/json/new?{quote(url, safe=':/')}").raise_for_status()
                    results.append("opened")
                except httpx.HTTPError:
                    results.append("failed")
    return results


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


_SCRIPT_RE = re.compile(r"<(script|style|noscript|template)\b[\s\S]*?</\1>", re.IGNORECASE)
_CONTROL_RE = re.compile(r"<(a|button)\b[^>]*>([\s\S]*?)</\1>|<input\b[^>]*\bvalue\s*=\s*[\"']([^\"']*)[\"'][^>]*>",
                         re.IGNORECASE)
_SIGNOUT_RE = re.compile(r"\b(?:log\s*-?\s*out|logout|sign\s*-?\s*out|signout|log\s*off)\b|登出|登出系統|退出登入",
                         re.IGNORECASE)
# marks a page shows only to a signed-in user (Canvas: the Account link in the global nav, the user's id in ENV)
_ACCOUNT_MARK_RE = re.compile(r"\bid\s*=\s*[\"']global_nav_profile_link[\"']|[\"']current_user_id[\"']\s*:\s*[\"']?\d+|"
                              r"href\s*=\s*[\"'][^\"']*/logout[\"']", re.IGNORECASE)
_OUTLOOK_HOST_SUFFIXES = ("outlook.office.com", "outlook.office365.com", "outlook.live.com", "outlook.cloud.microsoft")
_OUTLOOK_SIGNED_IN_RE = re.compile(
    r"\bid\s*=\s*[\"'](?:ReadingPaneContainerId|O365_MainLink_Me|mectrl_main_trigger)[\"']"
    r"|\bdata-convid\s*="
    r"|\baria-label\s*=\s*[\"'](?:New mail|Message list|Navigation pane|Folder pane|新郵件|郵件清單|資料夾窗格)[\"']",
    re.IGNORECASE,
)
_PLAIN_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$"
)
_SIGNIN_WORD_RE = re.compile(r"\b(?:log\s*-?\s*in|login|sign\s*-?\s*in|signin|netid)\b|登入|登錄|登录", re.IGNORECASE)


def page_signin_verdict(url: str, title: str = "", html: str | None = None, *, signin_hosts: Iterable[str] = (),
                        site_hosts: Iterable[str] = ()) -> str:
    """signed_out | signed_in | unknown for one tab. A sign-in page (address, title, heading, password box) is
    signed_out. Otherwise the page must show a way to sign out to count as signed in; a page that offers only a
    Login link or button (eStudent's start page) is signed_out, and a page with neither is unknown. Read only."""
    if is_session_expired(url, title, signin_hosts=signin_hosts, site_hosts=site_hosts, html=html):
        return "signed_out"
    if not html:
        return "unknown"
    clean = _SCRIPT_RE.sub(" ", html[:600_000])
    controls = " ".join(_TAG_RE.sub(" ", (m.group(2) or m.group(3) or "")) for m in _CONTROL_RE.finditer(clean))
    if _SIGNOUT_RE.search(controls) or _SIGNOUT_RE.search(_TAG_RE.sub(" ", clean)[:200_000]):
        return "signed_in"
    if _ACCOUNT_MARK_RE.search(html[:600_000]):
        return "signed_in"  # Canvas keeps Log out inside the Account tray; its page names the signed-in user
    host = (urlparse(url or "").hostname or "").lower()
    if host in _OUTLOOK_HOST_SUFFIXES and _OUTLOOK_SIGNED_IN_RE.search(html[:600_000]):
        return "signed_in"  # Outlook on the web keeps Sign out inside the account menu
    if _SIGNIN_WORD_RE.search(controls):
        return "signed_out"
    return "unknown"


def _valid_account_email(addr: str) -> bool:
    if not addr or not _PLAIN_EMAIL_RE.match(addr) or ".." in addr:
        return False
    local = addr.split("@", 1)[0].lower()
    if local.startswith(("olk-", "owa-")) or "stringsinformation" in local:
        return False
    return True


# Outlook sends its old address on to a new one, so a tab opened at one is found at the other.
_WORK_OUTLOOK_HOSTS = ("outlook.office.com", "outlook.office365.com", "outlook.cloud.microsoft")


def same_site_hosts(host: str) -> tuple[str, ...]:
    """The host itself, or every address of Outlook for work and school when it is one of them."""
    h = (host or "").strip().lower()
    return _WORK_OUTLOOK_HOSTS if h in _WORK_OUTLOOK_HOSTS else ((h,) if h else ())


def find_open_tab(bctx, host: str):  # noqa: ANN001, ANN201
    """The tab to use for `host`: a signed-in one, or else one that waits at the site's own sign-in page (a second
    copy of that page would help nobody)."""
    hosts = same_site_hosts(host)
    signed_in = find_signed_in_tab(bctx, hosts)
    if signed_in is not None:
        return signed_in
    for pg in reversed(list(getattr(bctx, "pages", None) or [])):
        try:
            at = (urlparse(str(getattr(pg, "url", "") or "")).hostname or "").lower()
            if at in hosts and not getattr(pg, "is_closed", lambda: False)() and tab_answers(pg):
                return pg
        except Exception:  # noqa: BLE001
            continue
    return None


def find_signed_in_tab(bctx, allowed_hosts: Iterable[str]):  # noqa: ANN001, ANN201
    """Find an already-open, non-closed signed-in tab matching `allowed_hosts` (most recent first)."""
    hosts = tuple(h for h in allowed_hosts if h)
    if not hosts:
        return None
    for pg in reversed(list(getattr(bctx, "pages", None) or [])):
        try:
            if getattr(pg, "is_closed", lambda: False)():
                continue
            url = str(getattr(pg, "url", "") or "")
            host = (urlparse(url).hostname or "").lower()
            if not host or not any(host_matches(host, h) for h in hosts):
                continue
            if not tab_answers(pg):
                continue  # a new tab is opened instead of waiting on this one
            title, html = pg.title(), pg.content()
            if page_signin_verdict(url, title or "", html or "") == "signed_in":
                return pg
        except Exception:  # noqa: BLE001
            continue
    return None


def outlook_signed_in_email(cdp_url: str) -> str | None:
    """Read-only probe of the signed-in account email on an open Outlook Web tab in Agent Chrome.

    Checks ONLY the O365 account button aria-label or MSAL account JSON objects in web storage
    (never raw OWA UI storage key names like 'olk-reportdialogstringsinformation-...' and never
    arbitrary message bodies). Returns None when Agent Chrome is offline or not signed in.
    """
    try:
        with connect_cdp(cdp_url) as browser:
            for ctx in browser.contexts:
                for pg in reversed(list(ctx.pages)):
                    url = str(getattr(pg, "url", "") or "")
                    host = (urlparse(url).hostname or "").lower()
                    if host not in _OUTLOOK_HOST_SUFFIXES or not tab_answers(pg):
                        continue
                    try:
                        title, html = pg.title(), pg.content()
                    except Exception:  # noqa: BLE001
                        continue
                    if page_signin_verdict(url, title or "", html or "") != "signed_in":
                        continue
                    try:
                        found = pg.evaluate(r"""() => {
                            const findRe = /[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}/;
                            for (const sel of ['#O365_MainLink_Me', '#mectrl_main_trigger']) {
                                const el = document.querySelector(sel);
                                const lbl = el ? (el.getAttribute('aria-label') || '') : '';
                                const m = lbl.match(findRe);
                                if (m) return m[0];
                            }
                            for (const store of [window.localStorage, window.sessionStorage]) {
                                try {
                                    for (let i = 0; i < store.length; i++) {
                                        const k = (store.key(i) || '').toLowerCase();
                                        if (!(k.includes('msal') || k.includes('login.windows.net') || k.includes('login.microsoftonline.com'))) {
                                            continue;
                                        }
                                        const raw = store.getItem(store.key(i)) || '';
                                        if (!raw.startsWith('{')) continue;
                                        let obj = null;
                                        try { obj = JSON.parse(raw); } catch (e) { continue; }
                                        const cand = obj && (obj.username || obj.userPrincipalName);
                                        if (typeof cand === 'string' && cand.includes('@')) return cand.trim();
                                    }
                                } catch (e) {}
                            }
                            return null;
                        }""")
                    except Exception:  # noqa: BLE001
                        continue
                    if isinstance(found, str):
                        addr = found.strip().lower()
                        if _valid_account_email(addr):
                            return addr
    except (CDPConnectionError, Exception):  # noqa: BLE001
        return None
    return None


def _same_school(host: str, site_hosts: Iterable[str]) -> bool:
    """A sign-in host of the same school as the site (adfs.polyu.edu.hk for www38.polyu.edu.hk)."""
    for h in site_hosts:
        parts = (h or "").lstrip("*.").lower().split(".")
        base = ".".join(parts[1:]) if len(parts) > 3 else ".".join(parts)
        if base and (host == base or host.endswith("." + base)):
            return True
    return False


def tabs_with_pages(cdp_url: str, hosts: Iterable[str]) -> list[dict[str, str]]:
    """The agent Chrome tabs on these hosts (or a sign-in host), with each page's HTML. Read only: it never
    navigates, clicks or types."""
    want = [h for h in hosts if h]
    out: list[dict[str, str]] = []
    with connect_cdp(cdp_url) as browser:
        for ctx in browser.contexts:
            for pg in ctx.pages:
                url = str(getattr(pg, "url", "") or "")
                host = (urlparse(url).hostname or "").lower()
                if not host or not (any(host_matches(host, h) for h in want) or is_identity_host(host)
                                    or any(e in host for e in EXPIRED_HOSTS)):
                    continue
                if not tab_answers(pg):
                    continue
                try:
                    title, html = pg.title(), pg.content()
                except Exception:  # noqa: BLE001 - a tab that is loading is read as unknown
                    title, html = "", ""
                out.append({"url": url, "title": title or "", "html": html or ""})
    return out


def site_signin_states(sites: Iterable, tabs: list[dict[str, str]]) -> list[dict]:  # noqa: ANN001
    """For each enabled site: is an agent Chrome tab open on it, and is it signed in? A tab with its page HTML
    is judged by page_signin_verdict; a tab known only by address and title is "unknown" unless it is plainly a
    sign-in page. Nothing is clicked."""
    out = []
    for s in sites:
        if not getattr(s, "enabled", True):
            continue
        own = [h for h in s.allowed_hosts if h]
        state, where = "not_open", None
        for t in reversed(tabs):
            host = (urlparse(t["url"]).hostname or "").lower()
            if host and any(host_matches(host, h) for h in own):
                verdict = page_signin_verdict(t["url"], t.get("title", ""), t.get("html") or None,
                                              signin_hosts=s.signin_hosts, site_hosts=own)
                state, where = verdict, host
                break
            if host and state == "not_open" and (any(host_matches(host, h) for h in s.signin_hosts if h)
                                                 or ((is_identity_host(host) or any(e in host for e in EXPIRED_HOSTS))
                                                     and _same_school(host, own))):
                state, where = "signing_in", host
        out.append({"name": s.name, "kind": s.kind, "state": state, "host": where,
                    "last_status": s.last_status, "last_run": s.last_run})
    return out
