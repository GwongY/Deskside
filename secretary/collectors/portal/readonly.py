"""ReadOnlyPage: the only browser surface the generic reader and teach-mode replay ever touch
(docs/PORTAL_READER_SPEC.md section 5.4).

The class wraps one Playwright page and exposes read methods only: url, title, goto (GET on an allowed host),
click_link (a Candidate from the safe link list, checked again at click time), content, frames, screenshot,
fetch_file (a GET of a file on an allowed host, max 10 MB) and close. There is no fill, type, press, select,
check, upload, submit, evaluate, route or request method, and asking for any other attribute raises
ReadOnlyViolation. The wrapped page is kept in a private slot and never handed out.

Two guards sit under it in the browser itself:
- a route on this one page aborts every request that is not GET or HEAD (so no POST, PUT or DELETE ever
  leaves the page, whoever asks for it), and aborts any navigation to a host outside the site's allowed
  hosts (a sign-in host is remembered, so the reader can report "signed out" without loading the page);
- new tabs a click opens are closed at once.
After every navigation the main frame's host is checked again (an HTTP redirect is not seen by the route).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable
from urllib.parse import urlsplit

from secretary.collectors.cdp import host_matches, is_identity_host
from secretary.collectors.portal.capture import capture_html
from secretary.collectors.portal.links import Candidate, candidate_refusal, safe_links
from secretary.safety.allowlist import is_site_url_allowed

MAX_FILE_BYTES = 10 * 1024 * 1024
READ_METHODS = ("GET", "HEAD")
PUBLIC_METHODS = ("url", "title", "goto", "click_link", "content", "frames", "screenshot", "fetch_file",
                  "close", "signin_url", "blocked")


class ReadOnlyViolation(AttributeError):
    """Something asked the read-only page for a method it does not have (fill, type, evaluate, ...)."""


class NavigationRefused(RuntimeError):
    """A URL or link failed the read-only rules (outside host, not https, danger word, in a form ...)."""


class ElementMissing(LookupError):
    """A menu item to click is no longer on the page (or is not unique)."""


@dataclass(frozen=True)
class FrameSnapshot:
    url: str
    name: str
    html: str


def decide_request(method: str, url: str, *, is_navigation: bool, allowed_hosts: Iterable[str],
                   signin_hosts: Iterable[str] = ()) -> str:
    """'continue', 'abort' or 'signin' for one browser request. Pure, so it is tested without a browser.

    Every non-GET/HEAD request is aborted. A navigation (document request, any frame) must be https on an
    allowed host; a navigation to a sign-in host is aborted and reported as 'signin'. Sub-resources (images,
    scripts, styles) may come from other hosts with GET, as any page needs."""
    if (method or "").upper() not in READ_METHODS:
        return "abort"
    if not is_navigation:
        return "continue"
    if (url or "").startswith(("about:", "data:")):
        return "abort" if url.startswith("data:") else "continue"
    if is_site_url_allowed(url, tuple(allowed_hosts)):
        return "continue"
    host = (urlsplit(url).hostname or "").lower()
    if host and (is_identity_host(host) or any(host_matches(host, h) for h in signin_hosts if h)):
        return "signin"
    return "abort"


class _State:
    """The private state of a ReadOnlyPage. Not reachable through the ReadOnlyPage's public surface."""

    def __init__(self, page, allowed: tuple[str, ...], signin: tuple[str, ...], extra_danger: tuple[str, ...],
                 timeout_ms: Callable[[], int], fetch: Callable | None) -> None:
        self.page = page
        self.allowed = allowed
        self.signin = signin
        self.extra_danger = extra_danger
        self.timeout_ms = timeout_ms
        self.fetch = fetch
        self.signin_url: str | None = None
        self.blocked: list[str] = []  # reasons only (no URLs from the page are kept)
        self.closed = False


class ReadOnlyPage:
    __slots__ = ("_ReadOnlyPage__s",)

    def __init__(self, page, *, allowed_hosts: Iterable[str], signin_hosts: Iterable[str] = (),
                 extra_danger: Iterable[str] = (), timeout_ms: Callable[[], int] | int = 30_000,
                 fetch: Callable | None = None) -> None:
        allowed = tuple(h for h in allowed_hosts if h)
        if not allowed:
            raise NavigationRefused("a site needs at least one allowed host")
        tm = timeout_ms if callable(timeout_ms) else (lambda v=int(timeout_ms): v)
        object.__setattr__(self, "_ReadOnlyPage__s",
                           _State(page, allowed, tuple(signin_hosts), tuple(extra_danger), tm, fetch))
        route = getattr(page, "route", None)
        if route is not None:
            route("**/*", self.__guard)
        on = getattr(page, "on", None)
        if on is not None:
            on("popup", self.__close_popup)

    # ---- the guard (browser side)

    def __guard(self, route, request) -> None:  # noqa: ANN001
        s = self.__s
        try:
            nav = bool(request.is_navigation_request())
        except Exception:  # noqa: BLE001
            nav = getattr(request, "resource_type", "") == "document"
        verdict = decide_request(request.method, request.url, is_navigation=nav, allowed_hosts=s.allowed,
                                 signin_hosts=s.signin)
        if verdict == "continue":
            route.continue_()
            return
        if verdict == "signin":
            s.signin_url = request.url
            s.blocked.append("signin_navigation")
        else:
            s.blocked.append("non_get" if (request.method or "").upper() not in READ_METHODS else "outside_host")
        route.abort()

    def __close_popup(self, popup) -> None:  # noqa: ANN001
        self.__s.blocked.append("popup_closed")
        try:
            popup.close()
        except Exception:  # noqa: BLE001
            pass

    # ---- nothing else is reachable

    def __getattr__(self, name: str):
        raise ReadOnlyViolation(f"ReadOnlyPage has no {name!r}: the portal reader can only read")

    def __setattr__(self, name: str, value) -> None:  # noqa: ANN001
        raise ReadOnlyViolation("ReadOnlyPage cannot be changed")

    def __dir__(self):
        return list(PUBLIC_METHODS)

    # ---- read methods

    def url(self) -> str:
        return self.__s.page.url or ""

    def title(self) -> str:
        try:
            return self.__s.page.title() or ""
        except Exception:  # noqa: BLE001
            return ""

    def signin_url(self) -> str | None:
        """The sign-in address a navigation tried to reach (and was stopped from reaching), if any."""
        return self.__s.signin_url

    def blocked(self) -> tuple[str, ...]:
        return tuple(self.__s.blocked)

    def content(self) -> str:
        return self.__s.page.content() or ""

    def __check_landed(self) -> None:
        """After any navigation: the main frame must still be on an allowed host."""
        s = self.__s
        url = s.page.url or ""
        if url.startswith("about:") or is_site_url_allowed(url, s.allowed):
            return
        host = (urlsplit(url).hostname or "").lower()
        if host and (is_identity_host(host) or any(host_matches(host, h) for h in s.signin if h)):
            s.signin_url = url
        s.blocked.append("landed_outside")
        try:
            s.page.goto("about:blank", timeout=5_000)
        except Exception:  # noqa: BLE001
            pass
        raise NavigationRefused("the page left the site's allowed hosts")

    def goto(self, url: str) -> None:
        s = self.__s
        if not is_site_url_allowed(url, s.allowed):
            s.blocked.append("goto_outside")
            raise NavigationRefused("not an https URL on the site's allowed hosts")
        try:
            s.page.goto(url, wait_until="domcontentloaded", timeout=max(1_000, s.timeout_ms()))
        except Exception as e:  # noqa: BLE001
            if s.signin_url:
                return  # the route stopped a sign-in redirect: the reader reports it
            self.__check_landed()
            raise NavigationRefused(f"page did not open: {type(e).__name__}") from e
        self.__settle()
        self.__check_landed()

    def __settle(self) -> None:
        wait = getattr(self.__s.page, "wait_for_load_state", None)
        if wait is not None:
            try:
                wait("networkidle", timeout=min(5_000, max(500, self.__s.timeout_ms())))
            except Exception:  # noqa: BLE001 - a busy page still gets read
                pass

    def frames(self) -> list[FrameSnapshot]:
        """The main frame and every frame on an allowed host, as (url, name, html). Others are skipped."""
        s = self.__s
        out: list[FrameSnapshot] = []
        for fr in list(getattr(s.page, "frames", []) or []):
            url = getattr(fr, "url", "") or ""
            if not is_site_url_allowed(url, s.allowed):
                continue
            try:
                html = fr.content() or ""
            except Exception:  # noqa: BLE001 - a frame that went away
                continue
            out.append(FrameSnapshot(url=url, name=getattr(fr, "name", "") or "", html=html))
        return out

    def screenshot(self) -> bytes:
        return self.__s.page.screenshot(type="png")

    def __frame(self, frame_url: str):
        s = self.__s
        frames = list(getattr(s.page, "frames", []) or [])
        if not frame_url:
            return getattr(s.page, "main_frame", None) or (frames[0] if frames else None)
        for fr in frames:
            if (getattr(fr, "url", "") or "") == frame_url:
                return fr
        return None

    def click_link(self, c: Candidate) -> None:
        """Open one safe candidate. A URL candidate is a GET of that URL; a menu item is clicked by its role and
        visible text, only when the same rules still pass on the live page and exactly one such element exists."""
        s = self.__s
        if candidate_refusal(c, allowed_hosts=s.allowed, extra_danger=s.extra_danger):
            s.blocked.append("candidate_refused")
            raise NavigationRefused("the link no longer passes the safe link rules")
        if c.url:
            self.goto(c.url)
            return
        frame = self.__frame(c.frame_url)
        if frame is None:
            raise ElementMissing("the frame holding this menu item is gone")
        # Re-read the frame and find the same item again, with the same rules, before clicking.
        try:
            html = frame.content() or ""
        except Exception as e:  # noqa: BLE001
            raise ElementMissing("the frame could not be read") from e
        cap = capture_html(html, getattr(frame, "url", "") or s.page.url, frame_url=c.frame_url)
        live = safe_links(cap.links, allowed_hosts=s.allowed, extra_danger=s.extra_danger)
        same = [x for x in live.candidates if x.url is None and x.role == c.role
                and x.text.casefold() == c.text.casefold()]
        if len(same) != 1:
            raise ElementMissing("the menu item is missing or not unique")
        loc = frame.get_by_role(c.role, name=c.text, exact=True)
        if loc.count() != 1:
            raise ElementMissing("the menu item is missing or not unique")
        try:
            loc.click(timeout=max(1_000, min(10_000, s.timeout_ms())))
        except Exception as e:  # noqa: BLE001
            if s.signin_url:
                return
            raise ElementMissing(f"the click did not happen: {type(e).__name__}") from e
        self.__settle()
        self.__check_landed()

    def fetch_file(self, url: str) -> bytes | None:
        """GET one linked file (PDF, DOCX, XLSX, ICS) on an allowed host, no redirects, max 10 MB."""
        s = self.__s
        if not is_site_url_allowed(url, s.allowed):
            s.blocked.append("file_outside")
            raise NavigationRefused("file not on the site's allowed hosts")
        if s.fetch is not None:
            data = s.fetch(url)
        else:
            ctx = getattr(s.page, "context", None)
            request = getattr(ctx, "request", None)
            if request is None:
                return None
            resp = request.get(url, max_redirects=0, timeout=max(1_000, s.timeout_ms()), fail_on_status_code=False)
            if resp.status != 200:
                return None
            size = (resp.headers or {}).get("content-length")
            if size and size.isdigit() and int(size) > MAX_FILE_BYTES:
                return None
            data = resp.body()
        if data is None or len(data) > MAX_FILE_BYTES:
            return None
        return data

    def close(self) -> None:
        s = self.__s
        if s.closed:
            return
        s.closed = True
        try:
            s.page.close()
        except Exception:  # noqa: BLE001
            pass
