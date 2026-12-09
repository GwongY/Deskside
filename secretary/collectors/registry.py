"""Multi-university LMS collector registry covering all 8 UGC-funded Hong Kong universities."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from secretary.collectors.base import FetchedPage
from secretary.collectors.blackboard import collect_blackboard
from secretary.collectors.canvas import collect_canvas
from secretary.collectors.moodle import collect_moodle

CollectorFn = Callable[..., list[FetchedPage]]


@dataclass(frozen=True)
class UniversityProfile:
    code: str
    name: str
    lms_kind: str  # blackboard | canvas | moodle
    lms_domain: str


HK_UGC_UNIVERSITIES: dict[str, UniversityProfile] = {
    "PolyU": UniversityProfile("PolyU", "The Hong Kong Polytechnic University", "blackboard", "learn.polyu.edu.hk"),
    "HKU": UniversityProfile("HKU", "The University of Hong Kong", "moodle", "moodle.hku.hk"),
    "CUHK": UniversityProfile("CUHK", "The Chinese University of Hong Kong", "blackboard", "blackboard.cuhk.edu.hk"),
    "HKUST": UniversityProfile("HKUST", "The Hong Kong University of Science and Technology", "canvas", "canvas.ust.hk"),
    "CityU": UniversityProfile("CityU", "City University of Hong Kong", "canvas", "canvas.cityu.edu.hk"),
    "HKBU": UniversityProfile("HKBU", "Hong Kong Baptist University", "moodle", "buelearning.hkbu.edu.hk"),
    "Lingnan": UniversityProfile("Lingnan", "Lingnan University", "moodle", "moodle.ln.edu.hk"),
    "EdUHK": UniversityProfile("EdUHK", "The Education University of Hong Kong", "moodle", "moodle.eduhk.hk"),
}


class CollectorRegistry:
    """Standardized collector registry for Blackboard Learn Ultra, Canvas LMS, and Moodle."""

    def __init__(self) -> None:
        self._collectors: dict[str, CollectorFn] = {}

    def register(self, kind: str, fn: CollectorFn) -> None:
        self._collectors[kind.strip().lower()] = fn

    def get(self, kind: str) -> CollectorFn:
        key = kind.strip().lower()
        if key not in self._collectors:
            raise KeyError(f"Unsupported collector kind: {kind}")
        return self._collectors[key]

    def supported_kinds(self) -> tuple[str, ...]:
        return tuple(sorted(self._collectors.keys()))

    def collect(self, kind: str, browser, *, now: datetime, **kwargs) -> list[FetchedPage]:
        return self.get(kind)(browser, now=now, **kwargs)

    def collect_for_university(self, uni_code: str, browser, *, now: datetime) -> list[FetchedPage]:
        profile = HK_UGC_UNIVERSITIES[uni_code]
        return self.collect(profile.lms_kind, browser, now=now)


def default_registry() -> CollectorRegistry:
    reg = CollectorRegistry()
    reg.register("blackboard", collect_blackboard)
    reg.register("canvas", collect_canvas)
    reg.register("moodle", collect_moodle)
    return reg
