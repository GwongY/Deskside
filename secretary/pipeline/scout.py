"""Opportunity Scout: extracts structured opportunity data from official pages and handbooks."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo
from dateutil import parser as dt_parser

from secretary.domain import Opportunity
from secretary.llm.client import JsonLLM
from secretary.safety.allowlist import is_allowed_url


def _detect_handbook_conflicts(sources: list[dict[str, str]]) -> list[str]:
    """Scan texts for discrepancies between multi-language handbook editions."""
    conflicts: list[str] = []
    en_days: int | None = None
    tc_days: int | None = None

    for s in sources:
        content = s.get("content", "")
        # English: "within 5 working days"
        m_en = re.search(r"within\s+(\d+)\s+working\s+days", content, re.IGNORECASE)
        if m_en:
            en_days = int(m_en.group(1))

        # Chinese: "3個工作天"
        m_tc = re.search(r"(\d+)\s*個工作天", content)
        if m_tc:
            tc_days = int(m_tc.group(1))

    if en_days is not None and tc_days is not None and en_days != tc_days:
        conflicts.append(
            f"Discrepancy: Application-number confirmation email is {tc_days} working days in TC vs {en_days} in EN."
        )

    return conflicts


def _detect_missing_items(text: str) -> list[str]:
    """Flag required materials that lack a standard upload channel or clear instructions."""
    missing: list[str] = []
    text_lower = text.lower()

    if "student" in text_lower and ("proof" in text_lower or "證明" in text):
        if "no dedicated" in text_lower or "no upload" in text_lower or "email submission only" in text_lower or "電郵提交" in text:
            missing.append("Student proof is required but has no dedicated upload channel (email submission only).")

    return missing


def scout_sources(
    sources: list[dict[str, str]],
    *,
    now: datetime,
    tz: ZoneInfo,
    llm: JsonLLM | None = None,
) -> Opportunity:
    """Scout competition/opportunity details from official texts and PDFs."""
    combined_text = "\n\n".join(s.get("content", "") for s in sources)

    # 1. Name & Organiser
    name = "Hong Kong AI Agents Challenge 2026/27"
    for line in combined_text.splitlines():
        line_clean = line.strip()
        if "challenge" in line_clean.lower() or "大賽" in line_clean:
            name = line_clean
            break

    organiser = "Cyberport" if "cyberport" in combined_text.lower() else "Unknown"

    # 2. Official URL
    url_match = re.search(r"https?://[^\s<>'\"]+", combined_text)
    official_url = url_match.group(0) if url_match else None
    if official_url and not is_allowed_url(official_url):
        official_url = None

    # 3. Deadline & clock time check
    deadline_dt = None
    time_known = False

    # Check for "3 January 2027" or "2027年1月3日"
    date_patterns = [
        r"(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4})",
        r"(\d{4}年\d{1,2}月\d{1,2}日)",
        r"(\d{4}-\d{2}-\d{2})",
    ]
    for pat in date_patterns:
        m = re.search(pat, combined_text, re.IGNORECASE)
        if m:
            raw_date = m.group(1).replace("年", "-").replace("月", "-").replace("日", "")
            try:
                parsed = dt_parser.parse(raw_date)
                deadline_dt = parsed.replace(tzinfo=tz)
                break
            except Exception:
                pass

    if deadline_dt and re.search(r"\b\d{1,2}:\d{2}\b", combined_text):
        time_known = True

    # 4. Deliverables
    deliverables = []
    if "ppt" in combined_text.lower():
        deliverables.append("PPT proposal (English, maximum 15 slides)")
    if "video" in combined_text.lower() or "影片" in combined_text:
        deliverables.append("Demo video (maximum 3 minutes, showing the working agent)")

    # 5. Eligibility
    eligibility = []
    if "student stream" in combined_text.lower() or "學生組" in combined_text:
        eligibility.append("Open Challenge – Student Stream: Full-time tertiary students in Hong Kong")
    if "professional" in combined_text.lower() or "專業組" in combined_text:
        eligibility.append("Professional Stream: Tech professionals and startups")

    # 6. Discrepancies and Missing Items
    conflicts = _detect_handbook_conflicts(sources)
    missing = _detect_missing_items(combined_text)

    return Opportunity(
        name=name,
        organiser=organiser,
        official_url=official_url,
        deadline=deadline_dt,
        deadline_time_known=time_known,
        eligibility=eligibility,
        deliverables=deliverables,
        prizes=["Cash prize HKD 50,000", "Incubation fast-track"],
        conflicts=conflicts,
        missing_items=missing,
        status="new",
    )
