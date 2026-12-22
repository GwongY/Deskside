"""Playwright BrowserSurface adapter for running agent_loop.run_goal() on a live Agent Chrome tab.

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
from urllib.parse import urlsplit

from typing import Iterable

from secretary.collectors.portal.agent_actions import (
    SSO_REASON,
    allow_sso_resume,
    allow_sso_resume_control,
    is_polyu_sso_hop,
    is_signin_page_host,
    is_polyu_identity_host,
    ActionOutcome,
    ApprovalRequest,
    InteractiveControl,
    PageObservation,
    WriteNeedsApproval,
    compute_stable_signature,
    control_from_point,
    observe_parts,
)
from secretary.collectors.portal.agent_loop import GoalRunResult, run_goal
from secretary.collectors.portal.readonly import READ_METHODS, decide_request
from secretary.safety.allowlist import is_site_url_allowed

_SCROLL_PX = 600
_SETTLE_MS = 400  # let a click's requests start inside the guarded window
_LOAD_WAIT_MS = 3_000  # how long observe() waits for late content before reading the page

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


class ActionRefused(PermissionError):
    """Raised when a caller attempts a T3 action or leaves allowed hosts."""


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
        self._spa_reads = False  # inside a T0 link click: same-site XHR/fetch posts are a single-page app reading
        self._blocked_write = False
        self.blocked: list[str] = []  # reasons only, never URLs from the page
        self.signin_seen = False
        self._last_obs: PageObservation | None = None
        route = getattr(page, "route", None)
        if route is not None:
            route("**/*", self._guard)
        on = getattr(page, "on", None)
        if on is not None:
            on("popup", self._close_popup)

    # ---- browser-side guard

    def _guard(self, route, request) -> None:  # noqa: ANN001
        method = (getattr(request, "method", "") or "").upper()
        url = getattr(request, "url", "") or ""
        try:
            nav = bool(request.is_navigation_request())
        except Exception:  # noqa: BLE001
            nav = getattr(request, "resource_type", "") == "document"
        verdict = decide_request(method, url, is_navigation=nav, allowed_hosts=self._allowed)
        if self._sso_ok and is_polyu_sso_hop((urlsplit(url).hostname or "").lower()):
            # the approved PolyU sign-in resume: PolyU's own hosts and sign-in hosts may load and hand the saved
            # session back (redirects, the SAML post back to eStudent). Nothing is typed; a password page stops
            # the run below. Bosco's Dec 21 run: a hop off the identity-named hosts was aborted, Chrome showed its
            # error page and the approved step came back as "blocked".
            self.blocked.append("sso_resume")
            route.continue_()
            return
        if verdict == "abort" and method not in READ_METHODS:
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
        for name, args in (("wait_for_load_state", ("domcontentloaded",)), ("wait_for_timeout", (_SETTLE_MS,))):
            fn = getattr(self._page, name, None)
            if fn is None:
                continue
            try:
                fn(*args)
            except Exception:  # noqa: BLE001 - a slow page is not an error here
                pass

    def _wait_sso(self, *, rounds: int = 24, step_ms: int = 500) -> None:
        """A sign-in resume passes through several redirects. Wait (up to about 12 s) while the tab is on a sign-in
        host, and stop early when that page shows a password box (then it is the owner's step)."""
        from secretary.collectors.cdp import has_visible_password_field

        for _ in range(rounds):
            host = (urlsplit(str(getattr(self._page, "url", "") or "")).hostname or "").lower()
            if not is_signin_page_host(host):
                return
            try:
                if has_visible_password_field(self._page.content()):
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

    def goto(self, url: str) -> None:
        """Open a start URL on an allowed host (checked before and after, the guard watches redirects)."""
        self._assert_host(url)
        self._spa_reads = True  # the start page of a single-page app reads its data with same-site POST calls
        try:
            self._page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
        finally:
            self._spa_reads = False
        self._assert_host(str(self._page.url))

    def _assert_host(self, url: str) -> None:
        if not is_site_url_allowed(url, self._allowed):
            raise ActionRefused(f"URL is outside allowed hosts: {url}")

    def _assert_allowed_tier(self, ctrl: InteractiveControl, *, approved: bool = False) -> None:
        if ctrl.tier == "T3":
            raise ActionRefused(ctrl.block_reason or "T3 action is permanently blocked")
        if ctrl.tier == "T2" and not approved:
            raise ActionRefused("T2 action requires owner approval first")

    def _wait_loaded(self) -> None:
        """Wait for late content (menus, tables filled by scripts) without hanging on a busy page."""
        for args in (("domcontentloaded",), ("networkidle",)):
            fn = getattr(self._page, "wait_for_load_state", None)
            if fn is None:
                return
            try:
                fn(*args, timeout=_LOAD_WAIT_MS)
            except TypeError:
                try:
                    fn(*args)
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001 - a page that never goes idle is read as it is
                pass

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
            return self._page.locator("body").aria_snapshot(timeout=_LOAD_WAIT_MS)
        except Exception:  # noqa: BLE001 - older Playwright or a page without a body
            return None

    def observe(self) -> PageObservation:
        self._wait_loaded()
        url = str(getattr(self._page, "url", "") or "")
        self._assert_host(url)
        html = self._page.content()
        obs = allow_sso_resume(observe_parts(url, html, frames=self._frames(), aria=self._aria(),
                                             extra_danger=self._extra_danger), auto=self._sso_auto)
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
            self._sso_ok = True
            self.sso_resumed += 1
            try:
                def _resume() -> None:
                    self._page.mouse.click(px, py)
                    self._wait_sso()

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
            self._page.keyboard.type(text[:500])

        self._guarded(False, _do)

    def click(self, ctrl: InteractiveControl, *, approved: bool = False) -> None:
        self._assert_allowed_tier(ctrl, approved=approved)
        if ctrl.block_reason == SSO_REASON and (approved or (ctrl.tier == "T0" and self._sso_auto)):
            self._sso_ok = True
            self.sso_resumed += 1
            try:
                def _resume() -> None:
                    self._locate(ctrl).click(timeout=self._timeout_ms)
                    self._wait_sso()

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
        self._guarded(False, lambda: loc.fill(text[:500], timeout=self._timeout_ms))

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
        if not hasattr(self, "_guarded_page_ids"):
            self._guarded_page_ids: set[int] = set()
        if id(target_page) not in self._guarded_page_ids:
            route = getattr(target_page, "route", None)
            if route is not None:
                route("**/*", self._guard)
            on = getattr(target_page, "on", None)
            if on is not None:
                on("popup", self._close_popup)
            self._guarded_page_ids.add(id(target_page))
        bring = getattr(target_page, "bring_to_front", None)
        if callable(bring):
            try:
                bring()
            except Exception:  # noqa: BLE001
                pass
        return self.observe()

    def scroll(self, direction: str) -> None:
        delta = -_SCROLL_PX if direction == "up" else _SCROLL_PX
        self._page.evaluate(f"window.scrollBy(0, {delta})")

    def back(self) -> None:
        self._guarded(False, lambda: self._page.go_back(wait_until="domcontentloaded", timeout=self._timeout_ms))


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
    if kind == "ask_approval" and ctrl.kind not in ("select", "input"):
        kind = "click"  # a card staged before the step was named: pressing that same control is what was shown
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


def run_portal_goal_on_page(
    page,
    *,
    start_url: str,
    goal: str,
    allowed_hosts: Iterable[str],
    llm=None,
    max_steps: int = 12,
    extra_danger: Iterable[str] = (),
) -> GoalRunResult:
    """Navigate an existing Playwright page (Agent Chrome tab) to `start_url` and run `goal` safely."""
    allowed = tuple(allowed_hosts)
    surface = PlaywrightBrowserSurface(page, allowed_hosts=allowed, extra_danger=extra_danger)
    surface.goto(start_url)
    return run_goal(goal, surface=surface, allowed_hosts=allowed, llm=llm, max_steps=max_steps)
