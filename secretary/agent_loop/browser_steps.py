"""Computer-use session state and observation-bound browser step controller (§9.1, §9.3b).

Wraps `PlaywrightBrowserSurface` (or an offline fake implementing the same methods) with:
- Snapshot-hash checks before every mutating action (or `stable_sig` match on SPA redraw when approved).
- Post-action change detection and clean error classification:
  - Stale snapshot -> `StaleSnapshotError` (recoverable: planner calls `look` again).
  - Unclear result (timeout, connection drop, tab closed) -> `UncertainActionError` (reconcile, never replay).
  - Browser guard blocked a form POST -> `StepNeedsApprovalError` (pause on exact-step T2 card).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from secretary.collectors.desktop.policy import DesktopObservation
from secretary.collectors.portal.agent_actions import (
    InteractiveControl,
    PageObservation,
    WriteNeedsApproval,
    compute_stable_signature,
)
from secretary.safety.allowlist import is_site_url_allowed

ComputerUseMode = Literal["live", "dry_run", "guide"]


class StaleSnapshotError(RuntimeError):
    """The page or window changed since the last observation; call `look` again."""


class UncertainActionError(RuntimeError):
    """The step's outcome is unknown (timeout/crash/closed tab); check with `look`, never repeat."""


class StepNeedsApprovalError(RuntimeError):
    """An action needs owner approval before running (exact-step card)."""

    def __init__(self, message: str, *, pending_approval: dict[str, Any], tier: str = "T2") -> None:
        super().__init__(message)
        self.pending_approval = pending_approval
        self.tier = tier


@dataclass
class ComputerUseSession:
    """Mutable per-task state shared across tool calls, approval pauses, and user-input pauses."""

    mode: ComputerUseMode = "live"
    last_browser_obs: PageObservation | None = None
    last_desktop_obs: DesktopObservation | None = None
    last_point_hits: dict[str, dict[str, Any]] = field(default_factory=dict)
    current_site: dict[str, Any] | None = None
    seen_links: dict[str, str] = field(default_factory=dict)  # address -> label of plain T0 links on pages read so far
    opened_urls: set[str] = field(default_factory=set)
    active_desktop_window: str | None = None
    apps_expected: tuple[str, ...] = ()  # the allowed apps this request seems to need, in the order of use (agent_loop/app_choice.py)
    lead: str = ""  # the owner takes the last step himself (lead_there.py): which kind of step it is
    task_apps: tuple[str, ...] = ()  # the allowed apps this task may open, fixed before anything is read
    apps_seen: list[str] = field(default_factory=list)  # which of them were looked at
    typed_by_app: dict[str, list[str]] = field(default_factory=dict)  # texts that wait in the other apps of this task
    steps_by_app: dict[str, list[str]] = field(default_factory=dict)  # what was pressed in the other apps of this task
    asked_facts: bool = False  # told once to look the fact up before writing about it
    asked_missing: int = 0  # how often a finish was sent back because a part of the wish was not done
    sent_log: list[str] = field(default_factory=list)  # what went out, in which app and what was chosen there
    wrong_apps: int = 0  # apps named by the planner that are not for this task
    asked_empty: bool = False  # told once that the box beside the button is still empty
    asked_empty_apps: set[str] = field(default_factory=set)  # per-app empty-box reminders sent in this task
    asked_apps: bool = False  # told once that one of them was not looked at
    asked_unseen: set[str] = field(default_factory=set)  # numbers in a text it wrote itself that no step had shown, said once
    desktop_steps: list[str] = field(default_factory=list)  # what was pressed in the app so far, for the card
    icons: dict[tuple[str, int], str] = field(default_factory=dict)  # (look, number) of a button without a name -> what the picture helper took it for
    wish: str = ""  # "send" or "wait": what the owner wants done with his words, read at the start when only the app's box is needed
    asked_first: bool = False
    only_his_words: bool = False  # the whole wish is his words in the box of this app: nothing else is left to do after them
    send_again: int = 0  # presses of Send in an AI chat that came too early (its window still moved) and were done once more
    his_words: str = ""  # those words, until they are typed
    unread: bool = False  # text in the AI chat's window reads like an order: the planner never sees it, only code types and sends
    words_for_them: str = ""  # his words for a person or group in the app: never replaced by words the planner made up
    changed_in_app: bool = False  # something else than sending was approved in the app (a file, a choice): it goes out too
    asked_send: bool = False  # whether the typed text is to be sent was asked once, right after typing
    desktop_typed: list[str] = field(default_factory=list)  # texts put into the app and not sent yet: all shown on the card
    desktop_last_typed_box: tuple[str, int] | None = None  # (window_id, control_n) when the cursor is known to be in a message box
    boxes_checked: bool = False  # read-back-and-fix-once box check ran for this task
    composes: bool | None = None  # the owner wants a text the AI words itself (long_text.py), asked once
    draft_stays: bool | None = None  # that text only has to stand in its box: it is not sent, asked once
    text_boxes: dict[tuple[str, ...], str] = field(default_factory=dict)  # boxes of a window -> the one for the text itself
    drafts: dict[str, str] = field(default_factory=dict)  # "draft:<name made from the text>" -> the whole text
    drafts_typed: list[tuple[str, tuple[str, str]]] = field(default_factory=list)  # such texts that are in a box, and in which window or page
    web_typed: list[str] = field(default_factory=list)  # what was typed on web pages in this task: shown before a press that may send it
    texts_sent: list[str] = field(default_factory=list)  # texts that went out after the owner's yes
    mouse_ok: bool = False  # the owner said yes to his real mouse and keyboard in the app of this task
    pressed_in_vain: set[tuple[str, str, str, str]] = field(default_factory=set)  # an app took these presses and nothing happened
    judged_labels: dict[str, bool] = field(default_factory=dict)  # buttons in another language: named by the owner or not
    not_boxes: set[str] = field(default_factory=set)  # labels the planner was told once are not text boxes
    no_door_screens: set[tuple[str, ...]] = field(default_factory=set)  # screens where no button led to the text box
    popup_checked: set[str] = field(default_factory=set)  # snapshot hashes already checked for a covering pop-up
    asked_named: set[str] = field(default_factory=set)  # named by the owner, on the screen, and pointed out to the planner once
    asked_order: list[int] = field(default_factory=list)  # told that something the owner named comes before typing, after this many presses
    asked_leaving: int = -1  # told once for each text: it still waits in its box, and something else was about to be pressed
    asked_to_conclude: bool = False  # told once to answer from the pages it read when only empty searches followed
    asked_elsewhere: bool = False  # told once which parts of the app were not opened when it said "it is not there"
    asked_texts: bool = False  # the planner was told once that one of several texts was never typed
    asked_unsent: bool = False  # the planner was told once that this text still waits in the box
    read_also: list[str] = field(default_factory=list)  # pages the next open reads at the same time (runner, "is it really not there?")
    uncertain_actions: set[str] = field(default_factory=set)
    needs_reconcile: bool = False
    reconcile_reason: str = ""
    dry_run_plan: list[dict[str, Any]] = field(default_factory=list)
    guide_steps: list[dict[str, Any]] = field(default_factory=list)
    point_attempts: list[dict[str, Any]] = field(default_factory=list)
    seen_hashes: list[str] = field(default_factory=list)
    focus_disturbances: int = 0
    cursor_disturbances: int = 0

    def point_key(self, target: str, snapshot_hash: str, description: str) -> str:
        return f"{target}:{snapshot_hash}:{' '.join((description or '').lower().split())}"

    def note_page(self, obs: PageObservation | None) -> None:
        """Remember which pages were read and which links they offered (for "is it really not there?")."""
        if obs is None:
            return
        self.opened_urls.add(str(obs.url or "").split("#", 1)[0].rstrip("/"))
        for c in obs.controls:
            if c.kind == "link" and c.tier == "T0" and c.url and c.label:
                self.seen_links.setdefault(c.url.split("#", 1)[0].rstrip("/"), c.label)

    def unopened_links(self) -> list[tuple[str, str]]:
        return [(label, url) for url, label in self.seen_links.items() if url not in self.opened_urls]

    def record_hash(self, h: str) -> None:
        if h:
            self.seen_hashes.append(h)


def _is_uncertain_exception(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError, BrokenPipeError)):
        return True
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return (
        "timeout" in name
        or "targetclosed" in name
        or "connection" in name
        or "timeout" in msg
        or "target closed" in msg
        or "page closed" in msg
        or "browser has been closed" in msg
    )


_DIGITS = re.compile(r"\d+")


class BrowserStepController:
    """Step-by-step controller over a `PlaywrightBrowserSurface`-compatible browser surface."""

    def __init__(self, surface: Any, *, allowed_hosts: tuple[str, ...] = ()) -> None:
        self.surface = surface
        self.allowed_hosts = tuple(allowed_hosts)
        self.last_obs: PageObservation | None = None

    def open_url(self, url: str, allowed_hosts: tuple[str, ...] | list[str]) -> PageObservation:
        allowed = tuple(allowed_hosts) or self.allowed_hosts
        if not is_site_url_allowed(url, allowed):
            raise PermissionError("That link is outside the site's allowed hosts.")
        try:
            self.surface.goto(url)
            obs = self.surface.observe()
        except Exception as exc:
            if _is_uncertain_exception(exc):
                raise UncertainActionError(f"Opening that page did not finish clearly ({type(exc).__name__}).") from exc
            raise
        self.last_obs = obs
        return obs

    def open_together(self, url: str, also: list[str], allowed_hosts: tuple[str, ...] | list[str]) -> tuple[PageObservation, list[PageObservation]]:
        """Open `url` as usual and read the pages `also` meanwhile, each in a tab of its own that is closed again."""
        allowed = tuple(allowed_hosts) or self.allowed_hosts
        start = getattr(self.surface, "start_reading", None)
        side = []
        for u in also if start is not None else ():
            if is_site_url_allowed(u, allowed):
                try:
                    side.append(start(u))
                except Exception:  # noqa: BLE001 - only a head start: the planner can still open that page
                    pass
        try:
            obs = self.open_url(url, allowed)
        finally:
            read = [s.finish_reading() for s in side]
        return obs, [o for o in read if o is not None]

    def look(self) -> PageObservation:
        try:
            obs = self.surface.observe()
        except Exception as exc:
            if _is_uncertain_exception(exc):
                raise UncertainActionError(f"Reading the page timed out ({type(exc).__name__}).") from exc
            raise
        self.last_obs = obs
        return obs

    def _require_fresh(self, expected_hash: str, *, ctrl: InteractiveControl | None = None) -> PageObservation:
        """The live page, if it is still the page the planner looked at.

        Text that changes by itself (a clock, an unread count, a late notice) does not make a step stale: real
        school pages do that all the time, and every click would be refused. The address and every control in
        order must be the same. A plain T0 link only needs to still be there itself, because it is opened by its
        own address. Tiers and approvals are unaffected: the gate has already judged this exact control.
        """
        live = self.surface.observe()
        if live.snapshot_hash != expected_hash:
            seen = self.last_obs
            if seen is not None and seen.snapshot_hash == expected_hash and (
                live.url.split("#", 1)[0] == seen.url.split("#", 1)[0]
            ):
                same_controls = (compute_stable_signature(live.url, live.controls)
                                 == compute_stable_signature(seen.url, seen.controls))
                same_link = (ctrl is not None and ctrl.kind == "link" and ctrl.tier == "T0" and bool(ctrl.url)
                             and not ctrl.in_form and any(
                                 c.kind == "link" and c.tier == "T0" and c.url == ctrl.url and c.label == ctrl.label
                                 and not c.in_form for c in live.controls))
                if same_controls or same_link:
                    self.last_obs = live
                    return live
            self.last_obs = live
            raise StaleSnapshotError("The page changed since you last looked. Call look again.")
        self.last_obs = live
        return live

    def _change_text(self, before: PageObservation, after: PageObservation) -> str:
        self.last_obs = after
        # the hash covers only the top of the page; numbers are left out so a ticking clock is not a change
        if after.snapshot_hash != before.snapshot_hash or _DIGITS.sub("#", after.text) != _DIGITS.sub("#", before.text):
            return f"Page updated: {after.title or after.url}"
        return "No visible change on the page."

    def _box_text(self, before: PageObservation, after: PageObservation) -> str:
        """After a box was filled: what a box holds is not in the page text, so "no change" would read as a failure."""
        change = self._change_text(before, after)
        return ("That worked: the box holds it now, and it is not listed in the page text. Go on with the next step."
                if change.startswith("No visible change") else change)

    def click(
        self,
        ctrl: InteractiveControl,
        expected_hash: str,
        *,
        approved: bool = False,
    ) -> tuple[PageObservation, str]:
        before = self._require_fresh(expected_hash, ctrl=ctrl)
        try:
            self.surface.click(ctrl, approved=approved)
            after = self.surface.observe()
        except WriteNeedsApproval as exc:
            raise StepNeedsApprovalError(
                str(exc),
                pending_approval={
                    "tool": "click",
                    "args": {"target": "browser", "n": ctrl.n, "snapshot_hash": before.snapshot_hash},
                    "diff_summary": f"Click [{ctrl.n}] '{ctrl.label}' (the page tried to send a form).",
                    "question": str(exc),
                },
            ) from exc
        except Exception as exc:
            if _is_uncertain_exception(exc):
                raise UncertainActionError(f"Clicking [{ctrl.n}] '{ctrl.label}' had an unclear result; call look to check.") from exc
            raise
        return after, self._change_text(before, after)

    def type_text(
        self,
        ctrl: InteractiveControl,
        text: str,
        expected_hash: str,
        *,
        approved: bool = False,
    ) -> tuple[PageObservation, str]:
        """Fill a text box WITHOUT pressing Enter, keeping the write guard shut."""
        before = self._require_fresh(expected_hash)
        try:
            self.surface.fill(ctrl, text, approved=approved)
            after = self.surface.observe()
        except WriteNeedsApproval as exc:
            raise StepNeedsApprovalError(
                str(exc),
                pending_approval={
                    "tool": "type",
                    "args": {"target": "browser", "n": ctrl.n, "text": "", "snapshot_hash": before.snapshot_hash},
                    "diff_summary": f"Type into [{ctrl.n}] '{ctrl.label}' (page tried to send a form).",
                    "question": str(exc),
                },
            ) from exc
        except Exception as exc:
            if _is_uncertain_exception(exc):
                raise UncertainActionError(f"Typing into [{ctrl.n}] '{ctrl.label}' had an unclear result; call look to check.") from exc
            raise
        return after, self._box_text(before, after)

    def choose(
        self,
        ctrl: InteractiveControl,
        option: str,
        expected_hash: str,
        *,
        approved: bool = False,
    ) -> tuple[PageObservation, str]:
        before = self._require_fresh(expected_hash)
        try:
            if hasattr(self.surface, "choose"):
                self.surface.choose(ctrl, option, approved=approved)
            else:
                self.surface.select(ctrl, option, approved=approved)
            after = self.surface.observe()
        except WriteNeedsApproval as exc:
            raise StepNeedsApprovalError(
                str(exc),
                pending_approval={
                    "tool": "choose",
                    "args": {"target": "browser", "n": ctrl.n, "option": option, "snapshot_hash": before.snapshot_hash},
                    "diff_summary": f"Choose '{option}' in [{ctrl.n}] '{ctrl.label}'.",
                    "question": str(exc),
                },
            ) from exc
        except Exception as exc:
            if _is_uncertain_exception(exc):
                raise UncertainActionError(f"Selecting '{option}' had an unclear result; call look to check.") from exc
            raise
        return after, self._box_text(before, after)

    def press_key(
        self,
        key: str,
        expected_hash: str,
        *,
        approved: bool = False,
        in_form: bool = False,
    ) -> tuple[PageObservation, str]:
        before = self._require_fresh(expected_hash)
        try:
            self.surface.press_key(key, approved=approved, in_form=in_form)
            after = self.surface.observe()
        except WriteNeedsApproval as exc:
            raise StepNeedsApprovalError(
                str(exc),
                pending_approval={
                    "tool": "press_key",
                    "args": {"target": "browser", "key": key, "snapshot_hash": before.snapshot_hash},
                    "diff_summary": f"Press '{key}' (the page tried to send a form).",
                    "question": str(exc),
                },
            ) from exc
        except Exception as exc:
            if _is_uncertain_exception(exc):
                raise UncertainActionError(f"Pressing '{key}' had an unclear result; call look to check.") from exc
            raise
        return after, self._change_text(before, after)

    def scroll(self, direction: str) -> tuple[PageObservation, str]:
        before = self.last_obs or self.look()
        self.surface.scroll("up" if direction == "up" else "down")
        after = self.surface.observe()
        return after, self._change_text(before, after)

    def back(self) -> tuple[PageObservation, str]:
        before = self.last_obs or self.look()
        self.surface.back()
        after = self.surface.observe()
        return after, self._change_text(before, after)

    def switch_tab(self, direction: str = "next") -> tuple[PageObservation | None, str]:
        obs = self.surface.switch_tab("prev" if direction in ("prev", "previous") else "next")
        if obs is None:
            return None, "No other tab on an allowed site is open."
        self.last_obs = obs
        return obs, f"Switched to tab: {obs.title or obs.url}"

    def screenshot(self) -> bytes:
        return self.surface.screenshot()

    def element_at(self, x: int, y: int) -> InteractiveControl | None:
        return self.surface.element_at(x, y)

    def click_at(
        self,
        x: int,
        y: int,
        expected_hash: str,
        expected_label: str,
        *,
        approved: bool = False,
    ) -> tuple[PageObservation, str]:
        before = self._require_fresh(expected_hash)
        live = self.surface.element_at(x, y)
        if live is None or (expected_label and live.label != expected_label):
            raise StaleSnapshotError("The element at that point changed. Call look/point again.")
        try:
            self.surface.click_at(x, y, approved=approved)
            after = self.surface.observe()
        except WriteNeedsApproval as exc:
            raise StepNeedsApprovalError(
                str(exc),
                pending_approval={
                    "tool": "point",
                    "args": {
                        "target": "browser",
                        "description": expected_label or live.label,
                        "action": "click",
                        "snapshot_hash": before.snapshot_hash,
                    },
                    "diff_summary": f"Click '{live.label}' at ({x}, {y}).",
                    "question": str(exc),
                },
            ) from exc
        except Exception as exc:
            if _is_uncertain_exception(exc):
                raise UncertainActionError(f"Clicking '{live.label}' at ({x}, {y}) had an unclear result; call look.") from exc
            raise
        return after, self._change_text(before, after)

    def fill_at(
        self,
        x: int,
        y: int,
        text: str,
        expected_hash: str,
        expected_label: str,
        *,
        approved: bool = False,
    ) -> tuple[PageObservation, str]:
        """Type into a pointed input WITHOUT pressing Enter."""
        before = self._require_fresh(expected_hash)
        live = self.surface.element_at(x, y)
        if live is None or (expected_label and live.label != expected_label):
            raise StaleSnapshotError("The element at that point changed. Call look/point again.")
        try:
            self.surface.fill_at(x, y, text, approved=approved)
            after = self.surface.observe()
        except WriteNeedsApproval as exc:
            raise StepNeedsApprovalError(
                str(exc),
                pending_approval={
                    "tool": "point",
                    "args": {
                        "target": "browser",
                        "description": expected_label or live.label,
                        "action": "type",
                        "text": "",
                        "snapshot_hash": before.snapshot_hash,
                    },
                    "diff_summary": f"Type into '{live.label}' at ({x}, {y}).",
                    "question": str(exc),
                },
            ) from exc
        except Exception as exc:
            if _is_uncertain_exception(exc):
                raise UncertainActionError(f"Typing into '{live.label}' had an unclear result; call look.") from exc
            raise
        return after, self._change_text(before, after)
