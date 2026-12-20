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

from typing import Iterable

from secretary.collectors.portal.agent_actions import (
    ActionOutcome,
    ApprovalRequest,
    InteractiveControl,
    PageObservation,
    WriteNeedsApproval,
    observe_html,
)
from secretary.collectors.portal.agent_loop import GoalRunResult, run_goal
from secretary.collectors.portal.readonly import READ_METHODS, decide_request
from secretary.safety.allowlist import is_site_url_allowed

_SCROLL_PX = 600
_SETTLE_MS = 400  # let a click's requests start inside the guarded window


class ActionRefused(PermissionError):
    """Raised when a caller attempts a T3 action or leaves allowed hosts."""


class PlaywrightBrowserSurface:
    """Thin BrowserSurface wrapping one Playwright Page on a site's allowed hosts."""

    def __init__(
        self,
        page,
        *,
        allowed_hosts: Iterable[str],
        extra_danger: Iterable[str] = (),
        timeout_ms: int = 15_000,
    ) -> None:
        self._page = page
        self._allowed = tuple(h for h in allowed_hosts if h)
        self._extra_danger = tuple(extra_danger)
        self._timeout_ms = int(timeout_ms)
        if not self._allowed:
            raise ActionRefused("at least one allowed host is required")
        self._writes_allowed = False
        self._blocked_write = False
        self.blocked: list[str] = []  # reasons only, never URLs from the page
        self.signin_seen = False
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
        if verdict == "abort" and method not in READ_METHODS:
            # A form post. Allowed only inside an owner-approved step, and only to the site itself.
            if self._writes_allowed and is_site_url_allowed(url, self._allowed):
                route.continue_()
                return
            self._blocked_write = True
            self.blocked.append("non_get")
            route.abort()
            return
        if verdict == "continue":
            route.continue_()
            return
        if verdict == "signin":
            self.signin_seen = True
            self.blocked.append("signin_navigation")
        else:
            self.blocked.append("outside_host")
        route.abort()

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
        self._assert_host(str(self._page.url))

    def goto(self, url: str) -> None:
        """Open a start URL on an allowed host (checked before and after, the guard watches redirects)."""
        self._assert_host(url)
        self._page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
        self._assert_host(str(self._page.url))

    def _assert_host(self, url: str) -> None:
        if not is_site_url_allowed(url, self._allowed):
            raise ActionRefused(f"URL is outside allowed hosts: {url}")

    def _assert_allowed_tier(self, ctrl: InteractiveControl, *, approved: bool = False) -> None:
        if ctrl.tier == "T3":
            raise ActionRefused(ctrl.block_reason or "T3 action is permanently blocked")
        if ctrl.tier == "T2" and not approved:
            raise ActionRefused("T2 action requires owner approval first")

    def observe(self) -> PageObservation:
        url = str(getattr(self._page, "url", "") or "")
        self._assert_host(url)
        html = self._page.content()
        return observe_html(url, html, extra_danger=self._extra_danger)

    def _locate(self, ctrl: InteractiveControl):
        role = ctrl.kind if ctrl.kind in ("link", "tab", "menuitem", "treeitem", "button", "checkbox", "radio") else None
        if role and ctrl.label:
            return self._page.get_by_role(role, name=ctrl.label, exact=False).first
        if ctrl.kind == "select" and ctrl.name:
            return self._page.locator(f'select[name="{ctrl.name}"]').first
        if ctrl.kind == "input" and ctrl.name:
            return self._page.locator(f'input[name="{ctrl.name}"]').first
        if ctrl.label:
            return self._page.get_by_text(ctrl.label, exact=False).first
        raise LookupError(f"cannot locate control [{ctrl.n}]")

    def click(self, ctrl: InteractiveControl, *, approved: bool = False) -> None:
        self._assert_allowed_tier(ctrl, approved=approved)
        if ctrl.url and ctrl.kind == "link":
            self._assert_host(ctrl.url)
            self._guarded(approved, lambda: self._page.goto(ctrl.url, wait_until="domcontentloaded",
                                                            timeout=self._timeout_ms))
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

    def scroll(self, direction: str) -> None:
        delta = -_SCROLL_PX if direction == "up" else _SCROLL_PX
        self._page.evaluate(f"window.scrollBy(0, {delta})")

    def back(self) -> None:
        self._guarded(False, lambda: self._page.go_back(wait_until="domcontentloaded", timeout=self._timeout_ms))


def execute_approved_action(
    surface: PlaywrightBrowserSurface,
    approval: ApprovalRequest,
) -> ActionOutcome:
    """Execute a single owner-approved T2 action ONLY if the live page still matches `approval`."""
    obs = surface.observe()
    if obs.url != approval.url or obs.snapshot_hash != approval.snapshot_hash:
        return ActionOutcome(status="stale", tier="T2", message="page changed since approval was shown")
    ctrl = next((c for c in obs.controls if c.n == approval.control_n and c.label == approval.control_label), None)
    if ctrl is None:
        return ActionOutcome(status="stale", tier="T2", message="approved control is no longer present")
    if ctrl.tier == "T3":
        return ActionOutcome(status="blocked", tier="T3", message=ctrl.block_reason or "T3 action forbidden")
    try:
        if approval.action_kind == "click":
            surface.click(ctrl, approved=True)
        elif approval.action_kind == "select":
            surface.select(ctrl, approval.value, approved=True)
        elif approval.action_kind == "search":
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
