"""Pure deterministic clash-free course planner and offline Mock Registration helper.

Never touches eStudent or submits anything (real registration stays T3). Takes extracted
CourseSection items (from extract_data.extract_course_sections or an imported CSV) plus any
existing timetable commitments, checks weekday time overlaps, computes total credits, and
returns ranked clash-free combinations plus a copy-paste registration plan for the owner.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from secretary.collectors.portal.extract_data import CourseSection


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
    from secretary.collectors.portal.agent_actions import ApprovalRequest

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
        # 1) Search for the course code using a T0 search box if one is visible.
        search_ctrl = next(
            (c for c in obs.controls if c.kind == "input" and c.tier == "T0"),
            None,
        )
        if search_ctrl is not None:
            surface.search(search_ctrl, code)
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
        if match.tier == "T2":
            req = ApprovalRequest(
                url=obs.url,
                snapshot_hash=obs.snapshot_hash,
                action_kind="click",
                control_n=match.n,
                control_label=match.label,
                control_kind=match.kind,
                reason=f"Stage {code} ({sec.section}); final submit stays manual (T3).",
            )
            steps.append(StageStep(code, sec.section, "needs_approval", f"approve click '{match.label}'", approval=req))
            return StagePlanResult(
                status="needs_approval",
                steps=steps,
                submitted=False,
                message=f"Paused for approval to select '{match.label}' ({code} {sec.section}).",
            )
        # T0 safe control (e.g. open course detail / expand group)
        surface.click(match)
        obs = surface.observe()
        steps.append(StageStep(code, sec.section, "searched", f"opened '{match.label}'"))

    return StagePlanResult(
        status="ready_for_owner_submit",
        steps=steps,
        submitted=False,
        message="Staged course lookups. Review and click Confirm Registration / Submit yourself (T3).",
    )
