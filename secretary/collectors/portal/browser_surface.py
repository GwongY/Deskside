"""Playwright BrowserSurface adapter: the agent loop's hands on a live Agent Chrome tab.

Gives the agent limited, real human-like browser control (clicking links/tabs/pagination, selecting
filter dropdowns, typing in search boxes, scrolling, extracting tables) WITHOUT dropping the safety
boundaries:
- T0 actions run automatically.
- T2 actions (general buttons/inputs that are not irreversible) pause with an exact-call
  ApprovalRequest; once the owner approves that exact request, `execute_approved_action()` runs it
  after re-checking that the live URL and snapshot_hash still match.
- T3 actions (login/password/OTP, pay/transfer, delete/drop/withdraw, submit/confirm/register) are
  always refused with PermissionError — no executor exists.

Under the tier checks sits a browser-side guard, the same one ReadOnlyPage uses (readonly.decide_request):
a route on this page aborts every request that is not GET or HEAD, aborts any navigation off the allowed
hosts (a sign-in host is remembered so the run reports "signed out"), and closes popups. A T0 click or
search whose page tries to send a form (POST) is therefore stopped in the browser and comes back as
WriteNeedsApproval. Only an owner-approved T2 action opens a short window where a same-site POST may go.
"""
from __future__ import annotations

import re
import time
from dataclasses import replace
from html.parser import HTMLParser
from urllib.parse import urlsplit

from typing import Iterable

from secretary.collectors import pointer
from secretary.collectors.portal.agent_actions import (
    SSO_REASON,
    allow_sso_resume,
    allow_sso_resume_control,
    is_polyu_sso_hop,
    is_signin_page_host,
    ActionOutcome,
    ApprovalRequest,
    InteractiveControl,
    PageObservation,
    WriteNeedsApproval,
    compute_stable_signature,
    control_from_point,
    observe_parts,
)
from secretary.collectors.cdp import quiet_tab, tab_answers
from secretary.collectors.portal.outlook_web import message_rows, owa_read_post, reading_pane
from secretary.collectors.portal.readonly import READ_METHODS, decide_request
from secretary.collectors.sites import OUTLOOK_HOSTS
from secretary.safety.allowlist import is_site_url_allowed

_SCROLL_PX = 600
_SETTLE_MS = 250  # let a click's requests start inside the guarded window
_LOAD_WAIT_MS = 3_000  # how long observe() waits for domcontentloaded before reading the page
_IDLE_WAIT_MS = 500  # brief wait for late XHRs when the page body isn't rendered yet
_QUIET_MS = 120  # a short page that is loaded, asks for nothing and does not change for this long is finished
_QUIET_STEP_MS = 40
_ALMOST_EMPTY = 40  # characters: a page with less than this may still be starting, so it gets the whole wait
_PAGE_SIZE_JS = "() => [document.readyState, document.getElementsByTagName('*').length, (document.body?.innerText || '').length]"
_SHOWS_LOADING_JS = (
    "() => /^[^\\p{L}\\n]*(?:loading(?:\\s+[\\p{L}0-9_-]{1,20}){0,3}\\s*(?:\\.{2,}|\\u2026)"
    "|loading|please wait|\\u8f09\\u5165\\u4e2d|\\u52a0\\u8f09\\u4e2d|\\u8b80\\u53d6\\u4e2d|\\u52a0\\u8f7d\\u4e2d"
    "|\\u8f7d\\u5165\\u4e2d)[^\\p{L}\\n]*$/imu.test(document.body?.innerText || '')"
)
_LOADING_WAIT_MS = 4_000  # how long a page that says "Loading..." is given to show what it loads
_ARIA_WAIT_MS = 1_500  # cap aria_snapshot so slow SPAs don't stall every step

_NOISE_BANNER_RE = re.compile(
    r"(?:\bCAUTION\s*:\s*This\s+email\s+is\s+not\s+originated\b.*$"
    r"|\bEXTERNAL\s+EMAIL\b.*$"
    r"|\bThis\s+message\s+originated\s+from\s+outside\b.*$"
    r"|\bSender\s+marks\s+this\s+message\s+as\s+mandatory\b.*$)",
    re.IGNORECASE,
)


def strip_mail_noise(text: str) -> str:
    """Remove repetitive security/opt-out boilerplate appended to email row previews."""
    s = " ".join((text or "").split())
    s = _NOISE_BANNER_RE.sub("", s).strip(" |-–—:")
    return s


class _GenericListRowParser(HTMLParser):
    """Site-agnostic extractor for compact inbox/feed rows (Gmail, webmail, LMS tables/lists)."""

    _VOID = frozenset(("br", "img", "input", "meta", "link", "hr", "wbr", "source", "area", "col"))

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[str] = []
        self._stack: list[dict | None] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
        a = {k: (v or "") for k, v in attrs}
        cls = f" {a.get('class', '')} "
        role = a.get("role", "").lower()
        is_row = (
            (tag == "tr" and (" zA " in cls or role == "row"))
            or (tag in ("div", "li") and (role == "listitem" or (role == "option" and not a.get("data-convid") and not a.get("data-item-id"))))
        )
        entry = {"label": a.get("aria-label", ""), "text": []} if is_row else None
        if tag in self._VOID:
            if entry is not None:
                raw = entry["label"] or " ".join(entry["text"])
                if raw:
                    self.rows.append(raw)
            return
        self._stack.append(entry)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "template") and self._skip:
            self._skip -= 1
        if self._stack:
            entry = self._stack.pop()
            if entry is not None:
                raw = entry["label"] or " ".join(entry["text"])
                if raw:
                    self.rows.append(raw)

    def handle_data(self, data: str) -> None:
        if self._skip or not data:
            return
        for entry in self._stack:
            if entry is not None:
                entry["text"].append(data)


def extract_list_rows(html: str, *, max_rows: int = 20) -> list[str]:
    """Extract clean, deduplicated structured list/inbox rows from any webmail or LMS page."""
    raw_rows: list[str] = []
    for r in message_rows(html):
        if r.get("label"):
            raw_rows.append(str(r["label"]))
    gp = _GenericListRowParser()
    try:
        gp.feed(html or "")
        gp.close()
    except Exception:  # noqa: BLE001 - keep what was parsed
        pass
    raw_rows.extend(gp.rows)
    out: list[str] = []
    seen: set[str] = set()
    for r in raw_rows:
        cleaned = strip_mail_noise(r)[:220]
        if len(cleaned) < 12 or len(cleaned) > 400:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= max_rows:
            break
    return out

# The element under a point and its nearest clickable ancestor. Only tag, role, type, name, href and a
# short visible label come back; values typed in fields are never read.
_ELEMENT_AT_JS = """([x, y]) => {
  let el = document.elementFromPoint(x, y);
  if (!el) return null;
  const pick = el.closest('a,button,input,select,textarea,summary,label,[role],[onclick],[tabindex]') || el;
  const label = (pick.getAttribute('aria-label') || pick.getAttribute('title') || pick.innerText ||
                 pick.getAttribute('placeholder') || pick.getAttribute('alt') ||
                 (pick.tagName === 'INPUT' && ['button','submit','reset'].includes((pick.type||'').toLowerCase())
                    ? pick.value : '') || '').trim().slice(0, 120);
  return {tag: pick.tagName.toLowerCase(), role: pick.getAttribute('role') || '',
          type: (pick.getAttribute('type') || '').toLowerCase(), name: pick.getAttribute('name') || '',
          href: pick.tagName === 'A' ? pick.href : '', label: label, in_form: !!pick.closest('form')};
}"""

# Strictly boolean check: true only when a visible password box is already filled (value or Chrome autofill),
# any visible username box in the same form is also filled, and no visible OTP/2FA code box is present.
# Field values are never read or returned.
_AUTOFILLED_SIGNIN_JS = """() => {
  const vis = (el) => {
    if (!el || el.disabled) return false;
    const st = window.getComputedStyle ? window.getComputedStyle(el) : null;
    if (st && (st.display === 'none' || st.visibility === 'hidden')) return false;
    return el.offsetParent !== null || (el.getClientRects && el.getClientRects().length > 0);
  };
  const filled = (el) => {
    try {
      if ((el.value || '').trim().length > 0) return true;
      if (el.matches && el.matches(':-webkit-autofill')) return true;
    } catch (e) {}
    return false;
  };
  const otpRe = /\\b(otp|2fa|mfa|totp|verification|passcode|security[\\s_-]*code|one[\\s_-]*time)\\b|驗證碼|验证码/i;
  const inputs = Array.from(document.querySelectorAll('input'));
  const pwds = inputs.filter((el) => (el.type || '').toLowerCase() === 'password' && vis(el));
  if (!pwds.length || !pwds.some(filled)) return false;
  for (const el of inputs) {
    if (!vis(el)) continue;
    const t = (el.type || 'text').toLowerCase();
    if (t === 'password' || t === 'hidden' || t === 'submit' || t === 'button' || t === 'checkbox' || t === 'radio') continue;
    const meta = [el.name, el.id, el.autocomplete, el.placeholder, el.getAttribute('aria-label')].filter(Boolean).join(' ');
    if (otpRe.test(meta)) return false;
  }
  const form = pwds[0].form || document;
  const userInputs = Array.from(form.querySelectorAll('input')).filter((el) => {
    if (!vis(el)) return false;
    const t = (el.type || 'text').toLowerCase();
    return t === 'text' || t === 'email' || t === 'tel' || t === 'search' || t === '';
  });
  if (userInputs.length > 0 && !userInputs.some(filled)) return false;
  return true;
}"""


_GMAIL_LANDING_PATH_RE = re.compile(r"^/(?:intl/[a-zA-Z0-9_-]+/)?gmail/?$", re.IGNORECASE)


def _is_gmail_signed_out_redirect(url: str, allowed_hosts: Iterable[str]) -> bool:
    """True when a configured Gmail site bounced to Google's signed-out Gmail landing page."""
    if not any((h or "").lower().rstrip(".") == "mail.google.com" for h in allowed_hosts):
        return False
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower().rstrip(".")
    return host == "workspace.google.com" and bool(_GMAIL_LANDING_PATH_RE.match(parts.path or ""))


class ActionRefused(PermissionError):
    """Raised when a caller attempts a T3 action or leaves allowed hosts."""


class SiteLoadError(ActionRefused):
    """Raised when Agent Chrome lands on a chrome-error: page (connection/VPN failure, not a T3 block)."""


# the labels of a site's own navigation (a menu entry that only opens another page of the site)
_NAV_LABEL_RE = re.compile(
    r"^\s*(?:all\s+)?(?:courses?|dashboard|home|calendar|menu|modules?|assignments?|grades?|announcements?|"
    r"activity(?:\s+stream)?|stream|organi[sz]ations?|tools|content|syllabus|timetables?|schedule|messages|"
    r"notifications|my\s+courses|course\s+list)\s*$", re.IGNORECASE)


class PlaywrightBrowserSurface:
    """Thin BrowserSurface wrapping one Playwright Page on a site's allowed hosts."""

    def __init__(
        self,
        page,
        *,
        allowed_hosts: Iterable[str],
        extra_danger: Iterable[str] = (),
        timeout_ms: int = 15_000,
        sso_auto: bool = False,
    ) -> None:
        self._page = page
        self._sso_auto = bool(sso_auto)  # press PolyU's password-less Login by itself (Settings switch)
        self.sso_resumed = 0  # how many times it did, for the activity log
        self._allowed = tuple(h for h in allowed_hosts if h)
        self._extra_danger = tuple(extra_danger)
        self._timeout_ms = int(timeout_ms)
        if not self._allowed:
            raise ActionRefused("at least one allowed host is required")
        self._writes_allowed = False
        self._sso_ok = False  # inside an approved PolyU sign-in resume: its own sign-in hosts may load
        self._sso_nav = False  # inside goto() with sso_auto: allow GET redirects to school sign-in hosts
        self._spa_reads = False  # inside a T0 link click: same-site XHR/fetch posts are a single-page app reading
        self._blocked_write = False
        self.blocked: list[str] = []  # reasons only, never URLs from the page
        self.signin_seen = False
        self._last_obs: PageObservation | None = None
        self._guarded_pages: list = []
        self._loading: dict[int, object] = {}  # requests of this tab that have no answer yet
        self._always_loading: set[str] = set()  # pages whose "Loading..." never goes away
        self._settled: tuple[object, float] = (None, 0.0)  # the page's size before the last settling wait, and when it ended
        self._listeners = (("popup", self._close_popup), ("request", self._request_began),
                           ("requestfinished", self._request_ended), ("requestfailed", self._request_ended))
        self.attach()

    # ---- browser-side guard

    def attach(self) -> None:
        """Put the guard on the current tab (once)."""
        if any(p is self._page for p in self._guarded_pages):
            return
        route = getattr(self._page, "route", None)
        if route is not None:
            route("**/*", self._guard)
        on = getattr(self._page, "on", None)
        if on is not None:
            for name, fn in self._listeners:
                on(name, fn)
        self._guarded_pages.append(self._page)

    def _request_began(self, request) -> None:  # noqa: ANN001
        self._loading[id(request)] = request

    def _request_ended(self, request) -> None:  # noqa: ANN001
        self._loading.pop(id(request), None)

    def _guard(self, route, request) -> None:  # noqa: ANN001
        method = (getattr(request, "method", "") or "").upper()
        url = getattr(request, "url", "") or ""
        try:
            nav = bool(request.is_navigation_request())
        except Exception:  # noqa: BLE001
            nav = getattr(request, "resource_type", "") == "document"
        verdict = decide_request(method, url, is_navigation=nav, allowed_hosts=self._allowed)
        hop_allowed = self._sso_ok or (self._sso_nav and self._sso_auto and method in READ_METHODS)
        if hop_allowed and self._signin_hop_ok(url):
            # the approved PolyU sign-in resume: PolyU's own hosts and sign-in hosts may load and hand the saved
            # session back (redirects, the SAML post back to eStudent). Nothing is typed; a password page stops
            # the run below. Bosco's Dec 21 run: a hop off the identity-named hosts was aborted, Chrome showed its
            # error page and the approved step came back as "blocked".
            self.blocked.append("sso_resume")
            route.continue_()
            return
        if verdict == "abort" and method not in READ_METHODS:
            # Outlook on the web fetches mail lists & messages via POST to service.svc/startupdata.ashx.
            # Let ONLY the allowlisted read-only actions through; SendItem/CreateItem/DeleteItem stay aborted.
            if method == "POST" and not nav and owa_read_post(method, url, getattr(request, "headers", None) or {}):
                self.blocked.append("owa_read_post")
                route.continue_()
                return
            # A form post. Allowed only inside an owner-approved step, and only to the site itself.
            if self._writes_allowed and is_site_url_allowed(url, self._allowed):
                route.continue_()
                return
            kind = (getattr(request, "resource_type", "") or "").lower()
            if kind in ("ping", "beacon", "csp_report"):  # analytics: dropped quietly, never a reason to ask
                self.blocked.append("beacon")
                route.abort()
                return
            if self._spa_reads and not nav and kind in ("xhr", "fetch"):
                if is_site_url_allowed(url, self._allowed):
                    # A single-page app (Blackboard Ultra, Canvas) loads the page behind a plain nav link with POST
                    # calls to itself. Only inside a T0 link click, only same-site, never a document (form) post.
                    self.blocked.append("spa_read_post")
                    route.continue_()
                    return
                # an off-site background post (analytics, telemetry) during a plain nav click: dropped quietly,
                # never sent and never a reason to ask
                self.blocked.append("offsite_background_post")
                route.abort()
                return
            self._blocked_write = True
            self.blocked.append("non_get")
            route.abort()
            return
        if verdict == "continue":
            route.continue_()
            return
        if verdict == "signin":
            if self._main_frame(request):
                self.signin_seen = True
                self.blocked.append("signin_navigation")
            else:  # a hidden frame checking the session (Canvas does this when signed in): not a sign-in page
                self.blocked.append("signin_subframe")
        elif _is_gmail_signed_out_redirect(url, self._allowed) and self._main_frame(request):
            self.signin_seen = True
            self.blocked.append("signin_navigation")
        else:
            self.blocked.append("outside_host")
        route.abort()

    def _main_frame(self, request) -> bool:  # noqa: ANN001
        """True when the request loads the tab's own page (not an iframe inside it)."""
        frame, main = getattr(request, "frame", None), getattr(self._page, "main_frame", None)
        if frame is None or main is None:
            return True  # cannot tell: treat it as the page itself (the safe side shows a sign-in card)
        try:
            return frame == main or getattr(frame, "parent_frame", None) is None
        except Exception:  # noqa: BLE001
            return True

    def _close_popup(self, popup) -> None:  # noqa: ANN001
        self.blocked.append("popup_closed")
        try:
            popup.close()
        except Exception:  # noqa: BLE001
            pass

    def _settle(self) -> None:
        ev = getattr(self._page, "evaluate", None)
        try:
            before = ev(_PAGE_SIZE_JS) if ev is not None else None
        except Exception:  # noqa: BLE001 - moving to another page
            before = None
        self._settle_wait()
        self._settled = (before, time.monotonic())

    def _settle_wait(self) -> None:
        for name, args in (("wait_for_load_state", ("domcontentloaded",)), ("wait_for_timeout", (_SETTLE_MS,))):
            fn = getattr(self._page, name, None)
            if fn is None:
                continue
            try:
                fn(*args)
            except Exception:  # noqa: BLE001 - a slow page is not an error here
                pass

    def _has_autofilled_signin(self) -> bool:
        """True when the live page has a visible, already-filled password box (and any visible username box filled)
        with no visible OTP/2FA code box. Strictly returns a boolean — never reads or returns field values."""
        ev = getattr(self._page, "evaluate", None)
        if ev is None:
            return False
        try:
            return bool(ev(_AUTOFILLED_SIGNIN_JS))
        except Exception:  # noqa: BLE001 - detached/navigating page or offline fake
            return False

    def _wait_sso(self, *, rounds: int = 24, step_ms: int = 500, from_autofill: bool = False) -> None:
        """A sign-in resume passes through several redirects. Wait (up to about 12 s) while the tab is on a sign-in
        host, and stop early when that page shows an empty password box (then it is the owner's step)."""
        from secretary.collectors.cdp import has_visible_password_field

        for i in range(rounds):
            host = (urlsplit(str(getattr(self._page, "url", "") or "")).hostname or "").lower()
            if not is_signin_page_host(host):
                return
            try:
                if has_visible_password_field(self._page.content()):
                    if not from_autofill or (i >= 4 and not self._has_autofilled_signin()):
                        return
            except Exception:  # noqa: BLE001 - a page mid-redirect has no content yet
                pass
            wait = getattr(self._page, "wait_for_timeout", None)
            if wait is None:
                return
            wait(step_ms)

    def _guarded(self, approved: bool, fn) -> None:  # noqa: ANN001
        """Run one browser action inside the guard. A blocked form post on an unapproved step raises
        WriteNeedsApproval, so the loop asks the owner instead of reporting a silent no-op."""
        self._blocked_write = False
        self._writes_allowed = bool(approved)
        try:
            fn()
            self._settle()
        finally:
            self._writes_allowed = False
        if self._blocked_write and not approved:
            raise WriteNeedsApproval("the page tried to send a form, so this step needs your approval")
        here = str(self._page.url)
        if self._sso_ok and is_signin_page_host((urlsplit(here).hostname or "").lower()):
            # PolyU's sign-in page stayed open: the session has ended and it wants a password. Never typed here.
            self.signin_seen = True
            raise ActionRefused("your school's sign-in page asked for your password (the saved session has ended)")
        if self._sso_ok and here.startswith("chrome-error:"):
            self.signin_seen = True
            raise ActionRefused("the school sign-in did not come back to the site")
        self._assert_host(here)

    def detach(self) -> None:
        """Take the guard off every tab it is on, so the owner can browse there normally.

        The guard answers requests only while a step runs. Left on a tab while the task waits for the owner, it
        would hold every request of that tab: nothing loads there, for the owner or for the next task. `attach`
        puts it back before the next step."""
        pages, self._guarded_pages = self._guarded_pages, []
        self._loading.clear()
        for page in pages:
            for name, args in (("unroute", ("**/*", self._guard)), *(("remove_listener", x) for x in self._listeners)):
                fn = getattr(page, name, None)
                if fn is None:
                    continue
                try:
                    fn(*args)
                except Exception:  # noqa: BLE001 - the tab is gone
                    pass

    def goto(self, url: str) -> None:
        """Open a start URL on an allowed host (checked before and after, the guard watches redirects).
        Reuses an already-loaded signed-in Outlook mail tab without forcing a slow reload."""
        self._assert_host(url)
        cur_url = str(getattr(self._page, "url", "") or "")
        cur_host = (urlsplit(cur_url).hostname or "").lower()
        target_parts = urlsplit(url)
        target_host = (target_parts.hostname or "").lower()
        if target_host in OUTLOOK_HOSTS and cur_host in OUTLOOK_HOSTS and target_parts.path.rstrip("/") in ("/mail", "/owa", ""):
            try:
                from secretary.collectors.cdp import page_signin_verdict

                if page_signin_verdict(cur_url, self._page.title() or "", self._page.content() or "") == "signed_in":
                    return
            except Exception:  # noqa: BLE001
                pass
        self._spa_reads = True  # the start page of a single-page app reads its data with same-site POST calls
        self._sso_nav = bool(self._sso_auto)
        try:
            try:
                self._page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
            except Exception as exc:  # noqa: BLE001 - only a page that is too slow is handled here
                if "timeout" not in type(exc).__name__.lower():
                    raise
                self._stop_loading()
                now_url = str(getattr(self._page, "url", "") or "")
                if now_url.startswith("about:") or now_url.split("#", 1)[0] == cur_url.split("#", 1)[0]:
                    raise  # nothing of the new page arrived
                # the page is there and only its last parts were slow: read what arrived
            if target_host in OUTLOOK_HOSTS:
                try:
                    self._page.locator(
                        '[role="option"][data-convid], #ReadingPaneContainerId, '
                        'button[aria-label="New mail"], button[aria-label="新郵件"]'
                    ).first.wait_for(state="visible", timeout=8_000)
                except Exception:  # noqa: BLE001 - sign-in shell or slow load proceeds safely
                    pass
        finally:
            self._spa_reads = False
            self._sso_nav = False
        if self._sso_auto:
            self._auto_resume_signin()
        self._assert_host(str(self._page.url))

    def start_reading(self, url: str) -> "PlaywrightBrowserSurface":
        """Begin loading one more page of the site in a tab of its own, behind this one, without waiting for it. The same
        guard is on it (no form is sent, no other host). `finish_reading` waits for it and closes the tab."""
        self._assert_host(url)
        page = quiet_tab(self._page.context)
        side = PlaywrightBrowserSurface(page, allowed_hosts=self._allowed, extra_danger=self._extra_danger, timeout_ms=self._timeout_ms)
        side._spa_reads = True
        page.evaluate("u => { setTimeout(() => { location.href = u }, 0) }", url)
        return side

    def finish_reading(self) -> PageObservation | None:
        """What the page started above shows, or None when it did not come or wants a sign-in. Its tab is closed."""
        try:
            for _ in range(self._timeout_ms // 50):
                if not str(self._page.url).startswith("about:"):
                    break
                self._page.wait_for_timeout(50)
            obs = self.observe()
            return None if obs.has_password else obs
        except Exception:  # noqa: BLE001 - the page in front was read, and this one can still be opened by itself
            return None
        finally:
            self.detach()
            try:
                self._page.close()
            except Exception:  # noqa: BLE001 - already gone
                pass

    def _signin_hop_ok(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        return is_site_url_allowed(url, self._allowed) or is_signin_page_host(host) or is_polyu_sso_hop(host)

    def _auto_resume_signin(self) -> None:
        """If goto() landed on a sign-in page whose credentials are already autofilled in Agent Chrome,
        or on a password-less PolyU SSO resume page, press its Sign in / Continue button automatically
        (up to 3 hops) so the owner is not interrupted."""
        from secretary.collectors.cdp import has_visible_password_field

        for _ in range(3):
            cur_url = str(getattr(self._page, "url", "") or "")
            cur_host = (urlsplit(cur_url).hostname or "").lower()
            if not self._signin_hop_ok(cur_url):
                return
            on_signin = is_signin_page_host(cur_host)
            try:
                html = self._page.content()
            except Exception:  # noqa: BLE001
                return
            has_pwd = has_visible_password_field(html)
            autofilled = self._has_autofilled_signin()
            if (on_signin or has_pwd) and not autofilled:
                self._settle()
                try:
                    html = self._page.content()
                except Exception:  # noqa: BLE001
                    return
                has_pwd = has_visible_password_field(html)
                autofilled = self._has_autofilled_signin()
            obs = observe_parts(cur_url, html, frames=self._frames(), aria=self._aria(),
                                extra_danger=self._extra_danger)
            if autofilled:
                obs = replace(obs, autofilled_signin=True)
            obs = allow_sso_resume(obs, auto=True)
            self._last_obs = obs
            btn = next((c for c in obs.controls if c.tier == "T0" and c.block_reason == SSO_REASON), None)
            if btn is None:
                if on_signin:
                    self.signin_seen = True
                    raise ActionRefused("the sign-in page asked for your password (the saved session has ended)")
                return
            self.click(btn)

    def _stop_loading(self) -> None:
        """Give up a page that is still loading (the browser's own Stop button). Without it the tab keeps waiting for
        that page, and the next read or open of the tab hangs with it."""
        try:
            cdp = self._page.context.new_cdp_session(self._page)
            try:
                cdp.send("Page.stopLoading")
            finally:
                cdp.detach()
        except Exception:  # noqa: BLE001 - a fake page, or the tab is gone
            pass

    def _assert_host(self, url: str) -> None:
        if url.startswith("about:"):
            raise SiteLoadError("No page is open in this tab yet. Call open with the site's address first.")
        if url.startswith("chrome-error:"):
            raise SiteLoadError("Agent Chrome couldn't load the site. Check the connection and retry the page.")
        if not is_site_url_allowed(url, self._allowed):
            if _is_gmail_signed_out_redirect(url, self._allowed):
                self.signin_seen = True
                raise ActionRefused(
                    "Gmail is signed out in Agent Chrome (it redirected to Google's Gmail sign-in page). "
                    "Sign in to Gmail in Agent Chrome, then try again."
                )
            host = (urlsplit(url).hostname or "").lower()
            if self._sso_auto and is_signin_page_host(host) and self._has_autofilled_signin():
                return
            raise ActionRefused(f"URL is outside allowed hosts: {url}")

    def _assert_allowed_tier(self, ctrl: InteractiveControl, *, approved: bool = False) -> None:
        if ctrl.tier == "T3":
            raise ActionRefused(ctrl.block_reason or "T3 action is permanently blocked")
        if ctrl.tier == "T2" and not approved:
            raise ActionRefused("T2 action requires owner approval first")

    def _wait_loaded(self) -> None:
        """Wait for late content without stalling on SPAs that keep persistent connections open."""
        fn = getattr(self._page, "wait_for_load_state", None)
        if fn is None:
            return
        try:
            fn("domcontentloaded", timeout=_LOAD_WAIT_MS)
        except TypeError:
            try:
                fn("domcontentloaded")
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass
        self._wait_while_it_says_loading()
        # If the page already has substantial rendered text, skip networkidle (works for any SPA).
        try:
            body_text = self._page.inner_text("body", timeout=_LOAD_WAIT_MS)
            if isinstance(body_text, str) and len(body_text.strip()) > 200:
                return
        except Exception:  # noqa: BLE001
            pass
        if self._quiet_page():
            return
        try:
            fn("networkidle", timeout=_IDLE_WAIT_MS)
        except TypeError:
            try:
                fn("networkidle")
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001 - a page that never goes idle is read as it is
            pass

    def _wait_while_it_says_loading(self) -> None:
        """A page with a line that only says "Loading..." has not shown its content yet. Read too early, the agent
        looks for the answer everywhere else. A page that says so for good is waited for once."""
        ev, pause = getattr(self._page, "evaluate", None), getattr(self._page, "wait_for_timeout", None)
        here = str(getattr(self._page, "url", "") or "").split("#", 1)[0]
        if ev is None or pause is None or here in self._always_loading:
            return
        try:
            for _ in range(_LOADING_WAIT_MS // 100):
                if ev(_SHOWS_LOADING_JS) is not True:
                    return
                pause(100)
            self._always_loading.add(here)
        except Exception:  # noqa: BLE001 - moving to another page: it is read as it is
            pass

    def _quiet_page(self) -> bool:
        """True once a short page is plainly finished: loaded, nothing on its way, unchanged for `_QUIET_MS`.

        "networkidle" by itself always takes half a second, and that was about a third of the time of an everyday
        task. False (wait as before) while anything still loads, and for a page that shows almost nothing yet."""
        ev, pause = getattr(self._page, "evaluate", None), getattr(self._page, "wait_for_timeout", None)
        if ev is None or pause is None:
            return False
        try:
            before = ev(_PAGE_SIZE_JS)
            seen, at = self._settled
            if (isinstance(before, list) and before == seen and before[0] == "complete" and before[2] >= _ALMOST_EMPTY
                    and not self._loading and time.monotonic() - at < 0.2):
                return True  # the wait after the click already showed that nothing changes
            for _ in range(_QUIET_MS // _QUIET_STEP_MS):
                if not isinstance(before, list) or before[0] != "complete" or before[2] < _ALMOST_EMPTY or self._loading:
                    return False
                pause(_QUIET_STEP_MS)  # events of the tab arrive while waiting
                now = ev(_PAGE_SIZE_JS)
                if now[:2] != before[:2] or abs(now[2] - before[2]) > 3:  # a ticking clock may change a few letters
                    return False
                before = now
            return not self._loading
        except Exception:  # noqa: BLE001 - moving to another page: the ordinary wait handles it
            return False

    def _frames(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        main = getattr(self._page, "main_frame", None)
        for fr in list(getattr(self._page, "frames", None) or [])[:12]:
            if fr is main:
                continue
            furl = str(getattr(fr, "url", "") or "")
            if not furl or not is_site_url_allowed(furl, self._allowed):
                continue  # only same-site frames are read; ads and other sites stay out
            try:
                out.append((furl, fr.content()))
            except Exception:  # noqa: BLE001 - a detached frame is skipped
                continue
        return out

    def _aria(self) -> str | None:
        try:
            return self._page.locator("body").aria_snapshot(timeout=_ARIA_WAIT_MS)
        except Exception:  # noqa: BLE001 - older Playwright or a page without a body
            return None

    def observe(self) -> PageObservation:
        self._wait_loaded()
        if not tab_answers(self._page, self._timeout_ms):  # still waiting for a page that does not come
            self._stop_loading()
        url = str(getattr(self._page, "url", "") or "")
        self._assert_host(url)
        html = self._page.content()
        base_obs = observe_parts(url, html, frames=self._frames(), aria=self._aria(),
                                 extra_danger=self._extra_danger)
        if base_obs.has_password and self._has_autofilled_signin():
            base_obs = replace(base_obs, autofilled_signin=True)
        obs = allow_sso_resume(base_obs, auto=self._sso_auto)
        rows = extract_list_rows(html, max_rows=15)
        pane = reading_pane(html) if (urlsplit(url).hostname or "").lower() in OUTLOOK_HOSTS else None
        sections: list[str] = []
        if len(rows) >= 2:
            sections.append(
                "Visible items / messages (newest first):\n"
                + "\n".join(f"- {r}" for r in rows)
            )
        if pane and pane.get("text"):
            pane_txt = strip_mail_noise(pane["text"])[:1000]
            if pane_txt:
                sections.append("Opened email:\n" + pane_txt)
        if sections:
            obs = replace(obs, text="\n\n".join(sections) + ("\n\n" + obs.text if obs.text else ""))
        self._last_obs = obs
        return obs

    def _root(self, frame_url: str):
        if not frame_url:
            return self._page
        for fr in list(getattr(self._page, "frames", None) or []):
            if str(getattr(fr, "url", "") or "") == frame_url:
                return fr
        raise LookupError("the frame that held this control is gone")

    @staticmethod
    def _pick(loc, occurrence: int):
        try:
            if loc.count() > occurrence:
                return loc.nth(occurrence)
        except Exception:  # noqa: BLE001 - fakes without count(): fall back to position
            pass
        return loc.nth(occurrence) if occurrence else loc.first

    def _locate(self, ctrl: InteractiveControl):
        root = self._root(ctrl.frame_url)
        k = ctrl.occurrence
        role = ctrl.kind if ctrl.kind in ("link", "tab", "menuitem", "treeitem", "button", "checkbox", "radio") else None
        if ctrl.kind == "input" and ctrl.source == "aria":
            role = "searchbox" if ctrl.type_attr == "search" else "textbox"
        if ctrl.kind == "select" and ctrl.source == "aria":
            role = "combobox"
        if role and ctrl.label:
            exact = root.get_by_role(role, name=ctrl.label, exact=True)
            try:
                if exact.count() > k:
                    return exact.nth(k)
            except Exception:  # noqa: BLE001
                pass
            return self._pick(root.get_by_role(role, name=ctrl.label, exact=False), k)
        if ctrl.kind == "select" and ctrl.name:
            return self._pick(root.locator(f'select[name="{ctrl.name}"]'), k)
        if ctrl.kind == "input" and ctrl.name:
            return self._pick(root.locator(f'input[name="{ctrl.name}"]'), k)
        if ctrl.label:
            return self._pick(root.get_by_text(ctrl.label, exact=False), k)
        raise LookupError(f"cannot locate control [{ctrl.n}]")

    # ---- vision steps: the point is checked against the real element before anything is pressed

    def _viewport(self) -> tuple[int, int]:
        size = getattr(self._page, "viewport_size", None)
        if isinstance(size, dict) and size.get("width") and size.get("height"):
            return int(size["width"]), int(size["height"])
        try:
            w, h = self._page.evaluate("[window.innerWidth, window.innerHeight]")
            return int(w), int(h)
        except Exception:  # noqa: BLE001
            return 1280, 800

    def to_pixels(self, x: int, y: int) -> tuple[int, int]:
        w, h = self._viewport()
        return max(0, min(w - 1, round(x * w / 1000))), max(0, min(h - 1, round(y * h / 1000)))

    def element_at(self, x: int, y: int) -> InteractiveControl | None:
        """The real control under a 0..1000 point, classified by its own text (not the model's label)."""
        px, py = self.to_pixels(x, y)
        try:
            info = self._page.evaluate(_ELEMENT_AT_JS, [px, py])
        except Exception:  # noqa: BLE001
            return None
        ctrl = control_from_point(info, extra_danger=self._extra_danger)
        if ctrl is None or ctrl.tier != "T3":
            return ctrl
        url = str(getattr(self._page, "url", "") or "")
        obs = self._last_obs
        if obs is None or obs.url != url:
            try:
                obs = observe_parts(url, self._page.content(), frames=self._frames(), aria=self._aria(),
                                    extra_danger=self._extra_danger)
                if obs.has_password and self._has_autofilled_signin():
                    obs = replace(obs, autofilled_signin=True)
                self._last_obs = obs
            except Exception:  # noqa: BLE001 - fail closed if we cannot verify the page has no password box
                return ctrl
        return allow_sso_resume_control(ctrl, obs, auto=self._sso_auto)

    def click_at(self, x: int, y: int, *, approved: bool = False) -> None:
        ctrl = self.element_at(x, y)
        if ctrl is None:
            raise LookupError("nothing to click at that point")
        self._assert_allowed_tier(ctrl, approved=approved)
        px, py = self.to_pixels(x, y)
        if ctrl.block_reason == SSO_REASON and (approved or (ctrl.tier == "T0" and self._sso_auto)):
            from_autofill = bool(getattr(self._last_obs, "autofilled_signin", False))
            self._sso_ok = True
            self.sso_resumed += 1
            try:
                def _resume() -> None:
                    self._page.mouse.click(px, py)
                    self._wait_sso(from_autofill=from_autofill)

                self._guarded(True, _resume)
            finally:
                self._sso_ok = False
            return
        self._guarded(approved, lambda: self._page.mouse.click(px, py))

    def type_at(self, x: int, y: int, text: str, *, approved: bool = False) -> None:
        ctrl = self.element_at(x, y)
        if ctrl is None or ctrl.kind != "input":
            raise LookupError("no text box at that point")
        self._assert_allowed_tier(ctrl, approved=approved)
        px, py = self.to_pixels(x, y)

        def _do() -> None:
            self._page.mouse.click(px, py)
            self._page.keyboard.type(text[:200])
            self._page.keyboard.press("Enter")

        self._guarded(approved, _do)

    def fill_at(self, x: int, y: int, text: str, *, approved: bool = False) -> None:
        """Click an input at (x, y) and type text without pressing Enter. The write guard stays shut."""
        ctrl = self.element_at(x, y)
        if ctrl is None or ctrl.kind != "input":
            raise LookupError("no text box at that point")
        self._assert_allowed_tier(ctrl, approved=approved)
        px, py = self.to_pixels(x, y)

        def _do() -> None:
            self._page.mouse.click(px, py)
            self._page.keyboard.insert_text(text[:20_000])  # typed key by key, a new line would be Enter

        self._guarded(False, _do)

    def point_at(self, ctrl: InteractiveControl) -> None:
        """Only for the drawn cursor: where this control is on the screen."""
        pointer.on_page(self._page, lambda: self._locate(ctrl))

    def click(self, ctrl: InteractiveControl, *, approved: bool = False) -> None:
        self._assert_allowed_tier(ctrl, approved=approved)
        self.point_at(ctrl)
        if ctrl.block_reason == SSO_REASON and (approved or (ctrl.tier == "T0" and self._sso_auto)):
            from_autofill = bool(getattr(self._last_obs, "autofilled_signin", False))
            self._sso_ok = True
            self.sso_resumed += 1
            try:
                def _resume() -> None:
                    self._locate(ctrl).click(timeout=self._timeout_ms)
                    self._wait_sso(from_autofill=from_autofill)

                self._guarded(True, _resume)  # the SAML post back to the site is part of the resume
            finally:
                self._sso_ok = False
            return
        if ctrl.url and ctrl.kind == "link":
            self._assert_host(ctrl.url)
            # opening a plain T0 link loads a page; a single-page app then reads its data with POST calls
            self._spa_reads = ctrl.tier == "T0" and not ctrl.in_form
            try:
                self._guarded(approved, lambda: self._page.goto(ctrl.url, wait_until="domcontentloaded",
                                                                timeout=self._timeout_ms))
            finally:
                self._spa_reads = False
            return
        if ctrl.tier == "T0" and not ctrl.in_form and (ctrl.kind in ("link", "tab", "menuitem") or
                                                       (ctrl.kind == "button" and _NAV_LABEL_RE.match(ctrl.label or ""))):
            # a plain nav link, tab or nav button (Blackboard Ultra's Courses is a button): the app then reads
            # the page's data with same-site POST calls
            self._spa_reads = True
            try:
                self._guarded(approved, lambda: self._locate(ctrl).click(timeout=self._timeout_ms))
            finally:
                self._spa_reads = False
            return
        self._guarded(approved, lambda: self._locate(ctrl).click(timeout=self._timeout_ms))

    def select(self, ctrl: InteractiveControl, value: str, *, approved: bool = False) -> None:
        self._assert_allowed_tier(ctrl, approved=approved)
        if ctrl.options and value not in ctrl.options:
            raise ValueError(f"option not in dropdown list: {value}")
        self._guarded(approved, lambda: self._locate(ctrl).select_option(label=value, timeout=self._timeout_ms))

    def search(self, ctrl: InteractiveControl, query: str, *, approved: bool = False) -> None:
        self._assert_allowed_tier(ctrl, approved=approved)
        loc = self._locate(ctrl)

        def _do() -> None:
            loc.fill(query[:200], timeout=self._timeout_ms)
            loc.press("Enter", timeout=self._timeout_ms)

        self._guarded(approved, _do)

    def fill(self, ctrl: InteractiveControl, text: str, *, approved: bool = False) -> None:
        """Put text in one form box without pressing Enter, so nothing is submitted. A T3 box (password, code,
        identity number) stays refused even when approved. The guard stays shut while typing: if the page
        tries to send the form by itself, that post is blocked and WriteNeedsApproval is raised."""
        if ctrl.kind != "input":
            raise LookupError("that control is not a text box")
        self._assert_allowed_tier(ctrl, approved=approved)
        loc = self._locate(ctrl)
        self.point_at(ctrl)
        self._guarded(False, lambda: loc.fill(text[:20_000], timeout=self._timeout_ms))

    def choose(self, ctrl: InteractiveControl, value: str, *, approved: bool = False) -> None:
        """Pick one dropdown option for a form fill, with the guard shut like `fill`."""
        if ctrl.kind != "select":
            raise LookupError("that control is not a dropdown")
        self._assert_allowed_tier(ctrl, approved=approved)
        if ctrl.options and value not in ctrl.options:
            raise ValueError("option not in dropdown list")
        loc = self._locate(ctrl)
        self._guarded(False, lambda: loc.select_option(label=value, timeout=self._timeout_ms))

    def press_key(self, key: str, *, approved: bool = False, in_form: bool = False) -> None:
        """Press one keyboard key or chord after checking its safety tier (T3 blocked, T2 needs approval)."""
        from secretary.collectors.desktop.policy import classify_shortcut

        tier, reason = classify_shortcut(key, in_form=in_form)
        if tier == "T3":
            raise ActionRefused(reason)
        if tier == "T2" and not approved:
            raise ActionRefused(reason)
        self._guarded(approved, lambda: self._page.keyboard.press(key))

    def screenshot(self) -> bytes:
        """Capture a PNG screenshot of the current allowed page (stays on this PC)."""
        self._assert_host(str(getattr(self._page, "url", "") or ""))
        return self._page.screenshot(type="png")

    def switch_tab(self, direction: str = "next") -> PageObservation | None:
        """Switch strictly between tabs whose URLs are on this surface's allowed hosts."""
        ctx = getattr(self._page, "context", None)
        pages = list(getattr(ctx, "pages", None) or []) if ctx is not None else []
        allowed_pages = [p for p in pages if is_site_url_allowed(str(getattr(p, "url", "") or ""), self._allowed)]
        if len(allowed_pages) <= 1:
            return None
        try:
            idx = allowed_pages.index(self._page)
        except ValueError:
            idx = 0
        step = -1 if direction in ("prev", "previous") else 1
        target_page = allowed_pages[(idx + step) % len(allowed_pages)]
        if target_page is self._page:
            return None
        self._page = target_page
        self.attach()
        return self.observe()

    def scroll(self, direction: str) -> None:
        delta = -_SCROLL_PX if direction == "up" else _SCROLL_PX
        self._page.evaluate(f"window.scrollBy(0, {delta})")

    def back(self) -> None:
        # "commit", not "load": Chrome brings the last page back from memory and never sends a load event for it,
        # so waiting for one failed after the full timeout although the page was there. observe() waits for content.
        self._guarded(False, lambda: self._page.go_back(wait_until="commit", timeout=self._timeout_ms))


def _same_page(live: str, approved: str) -> bool:
    """The same page for an approved step: identical address, or the same https host and path where only the
    part after # differs (a single-page app updates that while you look)."""
    if live == approved:
        return True
    a, b = live.split("#", 1)[0], approved.split("#", 1)[0]
    return a == b and a.startswith("https://")


def execute_approved_action(
    surface: PlaywrightBrowserSurface,
    approval: ApprovalRequest,
) -> ActionOutcome:
    """Execute a single owner-approved T2 action ONLY if the live page still matches `approval`."""
    obs = surface.observe()
    if not _same_page(obs.url, approval.url):
        return ActionOutcome(status="stale", tier="T2", message="page changed since approval was shown")
    if obs.snapshot_hash != approval.snapshot_hash:
        # A single-page app redraws while you read the card. Same page, same controls in the same order: go on.
        # Anything else (a new or moved button, a re-sorted list, another page): stale, nothing is pressed.
        if not approval.stable_sig or compute_stable_signature(obs.url, obs.controls) != approval.stable_sig:
            return ActionOutcome(status="stale", tier="T2", message="page changed since approval was shown")
    if approval.point is not None:
        # A vision step: the element under the point must still be the one that was approved.
        x, y = approval.point
        live = surface.element_at(x, y)
        if live is None or live.label != approval.control_label:
            return ActionOutcome(status="stale", tier="T2", message="the element at that point changed")
        if live.tier == "T3":
            return ActionOutcome(status="blocked", tier="T3", message=live.block_reason or "T3 action forbidden")
        try:
            if approval.action_kind == "search":
                surface.type_at(x, y, approval.value, approved=True)
            else:
                surface.click_at(x, y, approved=True)
            return ActionOutcome(status="ok", tier="T2", message=f"approved:{live.label}")
        except ActionRefused as exc:
            return ActionOutcome(status="blocked", tier="T3", message=str(exc))
        except Exception as exc:  # noqa: BLE001
            return ActionOutcome(status="error", tier="T2", message=type(exc).__name__)
    ctrl = next((c for c in obs.controls if c.n == approval.control_n and c.label == approval.control_label
                 and c.kind == approval.control_kind), None)
    if ctrl is None:
        return ActionOutcome(status="stale", tier="T2", message="approved control is no longer present")
    if ctrl.tier == "T3":
        return ActionOutcome(status="blocked", tier="T3", message=ctrl.block_reason or "T3 action forbidden")
    kind = approval.action_kind
    try:
        if kind == "click":
            surface.click(ctrl, approved=True)
        elif kind == "select":
            surface.select(ctrl, approval.value, approved=True)
        elif kind == "search":
            surface.search(ctrl, approval.value, approved=True)
        else:
            return ActionOutcome(status="error", tier="T2", message=f"unsupported approved kind: {approval.action_kind}")
        return ActionOutcome(status="ok", tier="T2", message=f"approved:{ctrl.label}")
    except ActionRefused as exc:
        return ActionOutcome(status="blocked", tier="T3", message=str(exc))
    except Exception as exc:
        return ActionOutcome(status="error", tier="T2", message=type(exc).__name__)
