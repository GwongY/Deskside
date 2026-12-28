"""One goal on one of the owner's sites, on a browser tab that is already open.

Used for "check my GPA on eStudent", for the site watches, and to carry on after an approved step. It is the
ordinary agent loop (same gate, same ledger, same audit) with only the browser tools, plus what these callers need:

- what the pages show is also read by code (GPA, class sections, tables), so the answer does not rest on the model;
- a sign-in page ends the run at once (login stays T3); the caller shows the sign-in card;
- a step that changes something ends the run with one `ApprovalRequest` for that exact control. The caller signs it
  as a card, checks the page and the control again (`browser_surface.execute_approved_action`) and presses it;
- typing in a search box also searches (the browser guard still stops anything that is not a plain read);
- when the local model is off, a small keyword planner opens the best matching link, so a plain read still works.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from secretary.agent_loop.browser_steps import BrowserStepController
from secretary.agent_loop.runner import _default_planner, run_agent_loop
from secretary.agent_loop.schemas import PlannerCall
from secretary.agent_loop.tools import BrowserOfflineError, ToolContext
from secretary.collectors.portal.agent_actions import (
    ApprovalRequest,
    InteractiveControl,
    PageObservation,
    compute_stable_signature,
)
from secretary.collectors.portal.browser_surface import ActionRefused
from secretary.collectors.portal.extract_data import (
    collect_extracted,
    extract_course_sections,
    extract_gpa_and_credits,
    parse_tables_as_records,
)
from secretary.llm.client import model_unreachable
from secretary.safety.allowlist import is_site_url_allowed
from secretary.safety.untrusted import detect_injection

BROWSER_ONLY = frozenset({"open", "look", "click", "type", "choose", "scroll", "back", "point", "finish"})
MAX_STEPS = 20
MAX_SECONDS, MAX_SECONDS_AFTER_CARD = 180.0, 75.0  # the owner is waiting for this answer

_STATUS = {
    "done": "done", "not_checked": "unverified", "waiting_approval": "needs_approval", "blocked": "blocked",
    "stopped_limit": "max_steps", "stopped_no_browser": "error", "stopped_injection": "stuck",
}
_STOP = frozenset("my the on in of for to me and all get show check find from what is are open".split())


@dataclass
class GoalRunResult:
    status: str  # done | unverified | needs_approval | signed_out | blocked | stuck | max_steps | error
    goal: str
    answer: str = ""
    extracted: dict[str, Any] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)
    approval_request: ApprovalRequest | None = None
    suspicious: int = 0
    reason: str = ""


class SignInPageError(BrowserOfflineError):
    """The page asks for a password: only the owner can go on, so the run ends here."""


class SiteController(BrowserStepController):
    """The loop's step controller, which also reads every page by code and stops at a sign-in page."""

    def __init__(self, surface: Any, *, allowed_hosts: tuple[str, ...], goal: str) -> None:
        super().__init__(surface, allowed_hosts=allowed_hosts)
        self.goal = goal
        self.extracted: dict[str, Any] = {}
        self.signed_out = False
        self.last_typed = ""
        self.first_text = ""  # the page as the run began (after an approved step: what that step led to)
        self._read: set[str] = set()

    def _note(self, obs: PageObservation) -> PageObservation:
        if not is_site_url_allowed(obs.url, self.allowed_hosts):
            raise ActionRefused("page left allowed site hosts")
        if obs.has_password:
            from secretary.collectors.portal.agent_actions import SSO_REASON

            can_auto_signin = (obs.autofilled_signin or not obs.has_password) and any(
                c.tier == "T0" and c.block_reason == SSO_REASON for c in obs.controls
            )
            if not can_auto_signin:
                self.signed_out = True
                raise SignInPageError("sign-in page detected (login stays T3)")
        if not self._read:
            self.first_text = " ".join(obs.text.split())
        if obs.snapshot_hash not in self._read:
            self._read.add(obs.snapshot_hash)
            for key, value in collect_extracted(obs).items():
                if isinstance(value, list):
                    self.extracted.setdefault(key, []).extend(value)
                else:
                    self.extracted[key] = value
        return obs

    def open_url(self, url: str, allowed_hosts: tuple[str, ...] | list[str]) -> PageObservation:
        return self._note(super().open_url(url, allowed_hosts))

    def look(self) -> PageObservation:
        return self._note(super().look())

    def _change_text(self, before: PageObservation, after: PageObservation) -> str:
        return super()._change_text(before, self._note(after))

    def type_text(self, ctrl: InteractiveControl, text: str, expected_hash: str, *,
                  approved: bool = False) -> tuple[PageObservation, str]:
        self.last_typed = text
        if ctrl.tier != "T0":
            return super().type_text(ctrl, text, expected_hash, approved=approved)
        surface = self.surface

        class _Searching:  # the same steps and errors as typing, but Enter is pressed in the search box
            observe = staticmethod(surface.observe)

            @staticmethod
            def fill(c: InteractiveControl, value: str, *, approved: bool = False) -> None:  # noqa: ARG004
                surface.search(c, value[:200])

        self.surface = _Searching
        self._box_text = self._change_text  # a search that changes nothing on the page is worth saying
        try:
            return super().type_text(ctrl, text, expected_hash)
        finally:
            del self._box_text
            self.surface = surface


class _KeywordPlanner:
    """Without a model: open the link that shares most words with the goal, search a course code, then finish."""

    def __init__(self, goal: str, ctx: ToolContext) -> None:
        self.goal, self.ctx = goal, ctx
        self.used: set[tuple[str, str]] = set()

    def _finish(self, answer: str) -> PlannerCall:
        self.ctx.assessor_fn = lambda _req, _entry: (True, "read by code")
        return PlannerCall(tool="finish", args={"answer": answer, "evidence": [
            {"requirement": "read the page", "step": self.step}]})

    def __call__(self, messages: list[dict[str, Any]], step_num: int) -> tuple[PlannerCall, None]:
        self.step = step_num - 1
        return self._next(self.ctx.session.last_browser_obs if self.ctx.session else None), None

    def _next(self, obs: PageObservation | None) -> PlannerCall:
        if obs is None or self.step < 1:
            return PlannerCall(tool="look", args={})
        low = self.goal.lower()
        if re.search(r"gpa|credit|學分|成績", low):
            info = extract_gpa_and_credits(obs.text, obs.tables)
            if any(info[k] is not None for k in ("cgpa", "gpa", "credits_earned")) or info["grades"]:
                return self._finish("Read the GPA and credits on this page.")
        if re.search(r"timeslot|timetable|schedule|clash|時間表|課程", low) and extract_course_sections(obs.tables):
            return self._finish("Read the class sections on this page.")
        code = re.search(r"\b([A-Z]{2,5}\d{3,4}[A-Z]?)\b", self.goal, re.I)
        fresh = [c for c in obs.controls if c.tier == "T0" and (obs.url, f"{c.kind}:{c.label}") not in self.used]
        box = next((c for c in fresh if c.kind == "input"), None) if code else None
        if box is not None:
            return self._use(obs, box, "type", text=code.group(1).upper())
        words = [w for w in re.findall(r"[a-z0-9]{2,}|[㐀-鿿]+", low) if w not in _STOP]
        scored = [(sum(2 for w in words if w in c.label.lower())
                   or int(bool(re.search(r"\b(?:next|more)\b|下一頁", c.label.lower()))), -c.n, c)
                  for c in fresh if c.kind not in ("input",)]
        best = max(scored, default=(0, 0, None))
        if best[0] > 0:
            ctrl = best[2]
            if ctrl.kind == "select":
                option = next((o for o in ctrl.options if any(w in o.lower() for w in words)), None)
                if option:
                    return self._use(obs, ctrl, "choose", option=option)
            else:
                return self._use(obs, ctrl, "click")
        rows = len(parse_tables_as_records(obs.tables))
        return self._finish(f"Read {rows} table rows.") if rows else PlannerCall(
            tool="finish", args={"answer": "I found nothing else to open for this."})

    def _use(self, obs: PageObservation, ctrl: InteractiveControl, tool: str, **extra: Any) -> PlannerCall:
        self.used.add((obs.url, f"{ctrl.kind}:{ctrl.label}"))
        return PlannerCall(tool=tool, args={"n": ctrl.n, "snapshot_hash": obs.snapshot_hash, **extra})


def step_words(a: ApprovalRequest) -> str:
    """The approved step in plain words: Press 'Book', Choose 'Term' with 'Sem 2'."""
    verb = "Type" if a.action_kind == "search" else ("Choose" if a.action_kind == "select" else "Press")
    return f"{verb} '{a.control_label}'" + (f" with '{a.value}'" if a.value else "")


def _step_key(a: ApprovalRequest) -> tuple[Any, ...]:
    return (a.url.split("#", 1)[0], a.action_kind, a.control_label, a.occurrence, a.frame_url, a.value)


def _approval(pending: dict[str, Any], ctx: ToolContext, box: SiteController) -> ApprovalRequest | None:
    """The one exact step the loop paused on, as the request the signed card is made from."""
    obs = box.last_obs
    args = dict(pending.get("args") or {})
    tool = str(pending.get("tool") or "")
    if obs is None:
        return None
    common = {"url": obs.url, "snapshot_hash": obs.snapshot_hash,
              "stable_sig": compute_stable_signature(obs.url, obs.controls),
              "reason": str(pending.get("question") or "")[:200]}
    text = str(args.get("text") or box.last_typed or "")[:200]
    if tool == "point":
        sess = ctx.session
        hit = sess.last_point_hits.get(sess.point_key("browser", obs.snapshot_hash, str(args.get("description") or "")))
        real = box.surface.element_at(hit["x"], hit["y"]) if hit else None
        if real is None:
            return None
        typing = args.get("action") == "type"
        return ApprovalRequest(action_kind="search" if typing else "click", control_n=0, control_kind=real.kind,
                               control_label=real.label, value=text if typing else "",
                               point=(int(hit["x"]), int(hit["y"])), **common)
    kind = {"click": "click", "type": "search", "choose": "select"}.get(tool)
    ctrl = next((c for c in obs.controls if c.n == args.get("n")), None)
    if kind is None or ctrl is None or text.startswith("vault:"):
        return None  # saved personal details go through the form-fill card, never through this one
    return ApprovalRequest(action_kind=kind, control_n=ctrl.n, control_kind=ctrl.kind, control_label=ctrl.label,
                           occurrence=ctrl.occurrence, frame_url=ctrl.frame_url,
                           value={"search": text, "select": str(args.get("option") or "")[:200]}.get(kind, ""),
                           **common)


def _block_reason(res: Any, box: SiteController) -> str:
    """Why the gate stopped the step, in the words of the control itself (the caller names the owner's step by it)."""
    entry = res.ledger.entries[-1] if res.ledger.entries else None
    n = (entry.args_summary or {}).get("n") if entry is not None else None
    mine = getattr(res.state, "his_step", None)  # the step the owner was led to, by its name
    ctrl = next((c for c in (box.last_obs.controls if box.last_obs else ())
                 if (c.label == mine.label if mine is not None else c.n == n)), None)
    if ctrl is not None and ctrl.tier == "T3":
        return f"{ctrl.block_reason or 'T3 action forbidden'}: '{ctrl.label[:80]}'"
    return entry.observation if entry is not None else "T3 action forbidden"


_MORE_ASKED = re.compile(r"\b(?:and|then|after|also)\b|[,;?\uff0c\uff1b\uff1f]|\u7136\u5f8c|\u540c\u57cb|\u4e26|\u518d", re.I)
_MORE_STEPS = re.compile(r"\b(?:next|continue|confirm|proceed|step)\b|\u4e0b\u4e00\u6b65|\u7e7c\u7e8c|\u78ba\u8a8d", re.I)


def _nothing_left(goal: str, approved: tuple[ApprovalRequest, ...], obs: PageObservation) -> bool:
    """The approved button was the end of it: one thing was asked, a button (not a link) was pressed, and the page it
    led to has nothing to press or fill in and names no further step. In doubt the loop goes on as usual."""
    last = approved[-1]
    return (last.action_kind == "click" and last.control_kind != "link" and not _MORE_ASKED.search(goal)
            and all(c.kind == "link" and c.tier == "T0" for c in obs.controls)
            and not _MORE_STEPS.search(" ".join([obs.text, *(c.label for c in obs.controls)]))
            and bool(obs.text.strip()) and not detect_injection(obs.text))


def _pressed(approved: tuple[ApprovalRequest, ...], page_text: str) -> str:
    return f"Done with your OK: {'; '.join(step_words(a) for a in approved)}." + (
        f" Right after that the page showed: {page_text[:200]}" if page_text else "")


def run_site_goal(goal: str, *, surface: Any, allowed_hosts: tuple[str, ...], ctx: ToolContext,
                  max_steps: int = MAX_STEPS, approved: tuple[ApprovalRequest, ...] = (),
                  allow_download: bool = False) -> GoalRunResult:
    """Run `goal` on the open tab until it is answered, needs the owner, or runs out of steps.

    `approved` are the steps of this request the owner already approved and that were pressed, oldest first."""
    box = SiteController(surface, allowed_hosts=tuple(allowed_hosts), goal=goal)
    tools = (BROWSER_ONLY | {"download"}) if allow_download else BROWSER_ONLY
    ctx.browser_steps, ctx.desktop_surface, ctx.allowed_tools = box, None, tools
    if approved:
        try:
            obs = box.look()
        except Exception:  # noqa: BLE001 - the loop below looks again and reports what is wrong
            obs = None
        if obs is not None and _nothing_left(goal, approved, obs):
            # Only what was pressed and what the page says: no claim beyond that, so there is nothing to prove.
            return GoalRunResult(status="done", goal=goal, answer=_pressed(approved, box.first_text),
                                 extracted=box.extracted, reason="pressed")
    keyword = _KeywordPlanner(goal, ctx)
    model = _default_planner(ctx) if ctx.llm is not None else None

    def plan(messages: list[dict[str, Any]], step_num: int) -> Any:
        nonlocal model
        if model is not None:
            try:
                return model(messages, step_num)
            except Exception as exc:  # noqa: BLE001 - only "the model is gone" is handled here
                if not model_unreachable(exc):
                    raise
                model = None
        return keyword(messages, step_num)

    done_steps = "; ".join(step_words(a) + (" (a link: it only opened a page)" if a.control_kind == "link" else "")
                           for a in approved)
    note = (f"Already done with the owner's approval: {done_steps}. Only that was pressed; every other "
            "button, even one with similar words, has not been pressed. Look at the page that is open now: if the "
            "request still needs a step there, take that step (the owner is asked again when needed); if the page shows "
            "it is done, finish." if approved else "")
    res = run_agent_loop(goal, ctx, planner=plan, max_steps=max_steps, computer_use=True, first_look=True, note=note,
                         max_seconds=MAX_SECONDS_AFTER_CARD if approved else MAX_SECONDS)

    out = GoalRunResult(status=_STATUS.get(res.status, "stuck"), goal=goal, extracted=box.extracted,
                        steps=[e.to_dict() for e in res.ledger.entries if e.tool != "finish"])
    if box.signed_out:
        out.status, out.reason = "signed_out", "sign-in page detected (login stays T3)"
    elif out.status == "needs_approval":
        out.approval_request = _approval(res.pending_approval or {}, ctx, box)
        out.reason = str((res.pending_approval or {}).get("question") or "")
        if out.approval_request is None:
            out.status, out.reason = "stuck", "no exact step to approve"
        elif _step_key(out.approval_request) in {_step_key(a) for a in approved}:
            # Never offer the same press twice for one request: a second one could book or send twice.
            out.status, out.reason, out.approval_request = "unverified", "repeat_step", None
    elif out.status == "blocked":
        out.reason = _block_reason(res, box)
    elif res.status == "stopped_injection":
        out.suspicious, out.reason = 1, "injection"
    elif out.status in ("done", "unverified"):
        out.answer = res.answer
        if model is None and not box.extracted:
            out.status, out.answer = "stuck", ""  # the keyword planner never claims an answer it did not read
    else:
        out.reason = res.status
    if approved and not out.answer and out.status in ("unverified", "stuck", "max_steps", "error"):
        # The press went through. "Did not finish" would hide that, and the owner might do it a second time.
        out.status = "unverified"
        out.answer = _pressed(approved, box.first_text)
    return out
