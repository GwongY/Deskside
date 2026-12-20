"""Playwright BrowserSurface adapter for running agent_loop.run_goal() on a live Agent Chrome tab.

Gives the agent limited, real human-like browser control (clicking links/tabs/pagination, selecting
filter dropdowns, typing in search boxes, scrolling, extracting tables) WITHOUT dropping the safety
boundaries:
- T0 actions run automatically.
- T2 actions (general buttons/inputs that are not irreversible) pause with an exact-call
  ApprovalRequest; once the owner approves that exact request, `execute_approved_action()` runs it
  after re-checking that the live URL and snapshot_hash still match.
- T3 actions (login/password/OTP, pay/transfer, delete/drop/withdraw, final confirm/submit) are
  always refused with PermissionError — no executor exists.
"""
from __future__ import annotations

from typing import Iterable

from secretary.collectors.portal.agent_actions import (
    ActionOutcome,
    ApprovalRequest,
    InteractiveControl,
    PageObservation,
    observe_html,
)
from secretary.collectors.portal.agent_loop import GoalRunResult, run_goal
from secretary.safety.allowlist import is_site_url_allowed

_SCROLL_PX = 600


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
            self._page.goto(ctrl.url, wait_until="domcontentloaded", timeout=self._timeout_ms)
            self._assert_host(str(self._page.url))
            return
        self._locate(ctrl).click(timeout=self._timeout_ms)
        self._assert_host(str(self._page.url))

    def select(self, ctrl: InteractiveControl, value: str, *, approved: bool = False) -> None:
        self._assert_allowed_tier(ctrl, approved=approved)
        if ctrl.options and value not in ctrl.options:
            raise ValueError(f"option not in dropdown list: {value}")
        self._locate(ctrl).select_option(label=value, timeout=self._timeout_ms)

    def search(self, ctrl: InteractiveControl, query: str, *, approved: bool = False) -> None:
        self._assert_allowed_tier(ctrl, approved=approved)
        loc = self._locate(ctrl)
        loc.fill(query[:200], timeout=self._timeout_ms)
        loc.press("Enter", timeout=self._timeout_ms)

    def scroll(self, direction: str) -> None:
        delta = -_SCROLL_PX if direction == "up" else _SCROLL_PX
        self._page.evaluate(f"window.scrollBy(0, {delta})")

    def back(self) -> None:
        self._page.go_back(wait_until="domcontentloaded", timeout=self._timeout_ms)
        self._assert_host(str(self._page.url))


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
    surface._assert_host(start_url)
    page.goto(start_url, wait_until="domcontentloaded", timeout=15_000)
    return run_goal(goal, surface=surface, allowed_hosts=allowed, llm=llm, max_steps=max_steps)
