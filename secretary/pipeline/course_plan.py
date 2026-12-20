"""Pure deterministic clash-free course planner and offline Mock Registration helper.

Never touches eStudent or submits anything (real registration stays T3). Takes extracted
CourseSection items (from extract_data.extract_course_sections or an imported CSV) plus any
existing timetable commitments, checks weekday time overlaps, computes total credits, and
returns ranked clash-free combinations plus a copy-paste registration plan for the owner.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import re

from secretary.collectors.portal.extract_data import CourseSection

# On a registration page only these controls are opened without asking: they show more, they add nothing.
_READ_ONLY_LABEL_RE = re.compile(
    r"\b(details?|view|info|information|expand|show|more|syllabus|outline|class\s+schedule|timetable)\b|"
    r"詳情|详情|查看|展開|展开|課程資料|课程资料",
    re.I,
)
_SEARCH_LABEL_RE = re.compile(r"\b(search|course|subject|code|keyword|find|q)\b|搜尋|搜索|課程|课程|科目", re.I)


def sections_clash(a: CourseSection, b: CourseSection) -> bool:
    """True iff two course sections overlap on the same weekday."""
    if a.day != b.day:
        return False
    return a.start_min < b.end_min and b.start_min < a.end_min


@dataclass(frozen=True)
class ScheduleOption:
    sections: tuple[CourseSection, ...]
    total_credits: float
    days_used: tuple[str, ...] = field(default_factory=tuple)


def find_clash_free_plans(
    candidates: Iterable[CourseSection],
    *,
    existing: Iterable[CourseSection] = (),
    required_codes: Iterable[str] = (),
    min_credits: float = 0.0,
    max_credits: float = 18.0,
    max_results: int = 5,
) -> list[ScheduleOption]:
    """Backtracking solver returning up to `max_results` clash-free combinations (one section per course)."""
    base = list(existing)
    by_code: dict[str, list[CourseSection]] = {}
    for s in candidates:
        if any(sections_clash(s, e) for e in base):
            continue
        by_code.setdefault(s.course_code, []).append(s)

    req = [c.upper() for c in required_codes if c]
    req_codes = [c for c in req if c in by_code]
    if len(req_codes) != len(req):
        return []  # at least one required course has no clash-free section
    opt_codes = [c for c in sorted(by_code) if c not in req_codes]
    ordered_codes = req_codes + opt_codes

    results: list[ScheduleOption] = []

    def backtrack(idx: int, chosen: list[CourseSection], credits: float) -> None:
        if len(results) >= max_results * 4:
            return
        if idx == len(ordered_codes):
            if credits >= min_credits:
                days = tuple(sorted({s.day for s in chosen}))
                results.append(ScheduleOption(tuple(chosen), round(credits, 2), days))
            return
        code = ordered_codes[idx]
        is_req = code in req_codes
        for sec in by_code[code]:
            new_credits = credits + sec.credits
            if new_credits > max_credits:
                continue
            if any(sections_clash(sec, prev) for prev in chosen):
                continue
            chosen.append(sec)
            backtrack(idx + 1, chosen, new_credits)
            chosen.pop()
        if not is_req:
            backtrack(idx + 1, chosen, credits)

    backtrack(0, [], 0.0)
    results.sort(key=lambda o: (-o.total_credits, len(o.days_used)))
    return results[:max_results]


def mock_register(
    selected: Iterable[CourseSection],
    *,
    existing: Iterable[CourseSection] = (),
) -> dict[str, object]:
    """Offline mock registration check (never touches eStudent). Returns clash report and copy-paste list."""
    sel = list(selected)
    all_secs = list(existing) + sel
    clashes: list[dict[str, str]] = []
    for i in range(len(all_secs)):
        for j in range(i + 1, len(all_secs)):
            a, b = all_secs[i], all_secs[j]
            if sections_clash(a, b):
                clashes.append({
                    "a": f"{a.course_code} ({a.section}) {a.day} {a.start_hhmm}-{a.end_hhmm}",
                    "b": f"{b.course_code} ({b.section}) {b.day} {b.start_hhmm}-{b.end_hhmm}",
                })
    total_credits = round(sum(s.credits for s in sel), 2)
    return {
        "mode": "offline_mock_only",
        "ok": len(clashes) == 0,
        "total_credits": total_credits,
        "clashes": clashes,
        "register_list": [
            {"course_code": s.course_code, "section": s.section, "slot": f"{s.day} {s.start_hhmm}-{s.end_hhmm}",
             "credits": s.credits, "venue": s.venue}
            for s in sel
        ],
    }


@dataclass(frozen=True)
class StageStep:
    course_code: str
    section: str
    status: str  # "searched" | "needs_approval" | "not_found" | "blocked" | "signed_out"
    message: str = ""
    approval: object | None = None


@dataclass
class StagePlanResult:
    status: str  # "ready_for_owner_submit" | "needs_approval" | "signed_out" | "blocked" | "empty"
    steps: list[StageStep] = field(default_factory=list)
    submitted: bool = False  # ALWAYS False: final Confirm Registration / Submit stays T3
    message: str = ""


def stage_registration_plan(
    selected: ScheduleOption | Iterable[CourseSection],
    *,
    surface,
) -> StagePlanResult:
    """Walk an eStudent registration page on a `BrowserSurface` to search courses and stop
    BEFORE `Confirm Registration` / `Submit` (which remain permanently T3).

    - T0 search inputs are filled automatically.
    - Selecting a matching course/section control pauses with `ApprovalRequest` if it is T2.
    - Any T3 control (confirm/submit/pay/drop/withdraw) is refused and never clicked.
    """
    from secretary.collectors.portal.agent_actions import ApprovalRequest, WriteNeedsApproval

    def _approval(obs, ctrl, kind: str, reason: str, value: str = "") -> ApprovalRequest:
        return ApprovalRequest(
            url=obs.url,
            snapshot_hash=obs.snapshot_hash,
            action_kind=kind,  # type: ignore[arg-type]
            control_n=ctrl.n,
            control_label=ctrl.label,
            control_kind=ctrl.kind,
            value=value,
            reason=reason,
        )

    secs = list(selected.sections if isinstance(selected, ScheduleOption) else selected)
    if not secs:
        return StagePlanResult(status="empty", message="No course sections to stage.")

    steps: list[StageStep] = []
    obs = surface.observe()
    if obs.has_password:
        return StagePlanResult(
            status="signed_out",
            steps=[StageStep(s.course_code, s.section, "signed_out", "sign in required") for s in secs],
            message="Please sign in manually first (login is T3).",
        )

    for sec in secs:
        code = sec.course_code.upper()
        # 1) Search for the course code, only in a T0 box that reads as a search/course box.
        search_ctrl = next(
            (c for c in obs.controls if c.kind == "input" and c.tier == "T0"
             and (c.type_attr == "search" or _SEARCH_LABEL_RE.search(f"{c.label} {c.name}"))),
            None,
        )
        if search_ctrl is not None:
            try:
                surface.search(search_ctrl, code)
            except WriteNeedsApproval:
                req = _approval(obs, search_ctrl, "search", f"Search for {code}: the page sends a form to search.",
                                value=code)
                steps.append(StageStep(code, sec.section, "needs_approval", f"approve search for {code}", approval=req))
                return StagePlanResult(status="needs_approval", steps=steps, submitted=False,
                                       message=f"Paused: searching for {code} sends a form, so it needs your approval.")
            obs = surface.observe()
            if obs.has_password:
                return StagePlanResult(
                    status="signed_out",
                    steps=steps + [StageStep(code, sec.section, "signed_out", "sign in required")],
                    message="Session expired; please sign in manually (login is T3).",
                )

        # 2) Find a control matching the course code & section (or just course code).
        sec_upper = sec.section.upper()
        match = next(
            (c for c in obs.controls if code in c.label.upper() and sec_upper in c.label.upper()),
            None,
        ) or next(
            (c for c in obs.controls if code in c.label.upper()),
            None,
        )
        if match is None:
            steps.append(StageStep(code, sec.section, "not_found", f"no control matched {code} {sec.section}"))
            continue
        if match.tier == "T3":
            steps.append(StageStep(code, sec.section, "blocked", match.block_reason or "T3 action forbidden"))
            return StagePlanResult(
                status="blocked",
                steps=steps,
                submitted=False,
                message=f"Stopped before protected/T3 control '{match.label}'.",
            )
        read_only = match.tier == "T0" and match.kind in ("link", "tab", "button", "treeitem", "menuitem") \
            and bool(_READ_ONLY_LABEL_RE.search(match.label))
        if not read_only:
            # Anything that may pick, add or change a course waits for the owner, even if it looked T0.
            req = _approval(obs, match, "click", f"Stage {code} ({sec.section}); final submit stays manual (T3).")
            steps.append(StageStep(code, sec.section, "needs_approval", f"approve click '{match.label}'", approval=req))
            return StagePlanResult(
                status="needs_approval",
                steps=steps,
                submitted=False,
                message=f"Paused for approval to select '{match.label}' ({code} {sec.section}).",
            )
        # Read-only control (course details / expand group)
        try:
            surface.click(match)
        except WriteNeedsApproval:
            req = _approval(obs, match, "click", f"Opening '{match.label}' sends a form.")
            steps.append(StageStep(code, sec.section, "needs_approval", f"approve click '{match.label}'", approval=req))
            return StagePlanResult(status="needs_approval", steps=steps, submitted=False,
                                   message=f"Paused: opening '{match.label}' sends a form, so it needs your approval.")
        obs = surface.observe()
        if obs.has_password:
            return StagePlanResult(
                status="signed_out",
                steps=steps + [StageStep(code, sec.section, "signed_out", "sign in required")],
                message="Session expired; please sign in manually (login is T3).",
            )
        steps.append(StageStep(code, sec.section, "searched", f"opened '{match.label}'"))

    return StagePlanResult(
        status="ready_for_owner_submit",
        steps=steps,
        submitted=False,
        message="Staged course lookups. Review and click Confirm Registration / Submit yourself (T3).",
    )
