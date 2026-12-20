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
