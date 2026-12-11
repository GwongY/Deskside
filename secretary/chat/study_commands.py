"""Deterministic study-plan commands from the owner's own chat message (EN / Cantonese).

Like `detect_save_contact`, these never come from the model: a number of hours, a study window
or a block to tick off is read from the owner's typed text only. Returns None when the message
is not one of these commands, and the normal router runs.
"""
from __future__ import annotations

import re

from secretary.chat.intents import (
    ExportStudyPlanIntent,
    SetEffortIntent,
    StudyBlockStatusIntent,
    UpdateStudyPrefsIntent,
)

# no \b: a Chinese character next to the code ("唔溫ABCT1101") is a word character too
_COURSE_RE = re.compile(r"(?<![A-Za-z])([A-Z]{2,5}\s?\d{3,4}[A-Z]?)(?![A-Za-z0-9])", re.IGNORECASE)

_CAL = re.compile(r"\b(calendar|ics|outlook calendar|google calendar)\b|日曆|日历|行事曆", re.I)
_PLAN = re.compile(r"\b(study plan|plan|study blocks?|blocks)\b|溫書|讀書計劃|溫習", re.I)
_PLAN_ID = re.compile(r"\bplan\s*#?(\d+)\b|#(\d+)", re.I)

_BLOCK_ID = re.compile(r"\bblock\s*#?(\d+)\b", re.I)
_DONE_STUDY = re.compile(
    r"\b(done|finished)\s+(studying|study(ing)? block|revising)\b|\bstudied\b|\bblock\s*#?\d+\s+(is\s+)?done\b"
    r"|\bdone\s+(with\s+)?block\s*#?\d+\b|溫完|讀完書", re.I)
_SKIP_STUDY = re.compile(
    r"\bskip(ped)?\s+(today'?s\s+)?(study|studying|revision|block)\b|\bblock\s*#?\d+\s+skip(ped)?\b"
    r"|\bskip(ped)?\s+block\s*#?\d+\b|唔溫|冇溫|跳過溫書", re.I)

_HOURS = r"(\d{1,2}(?:\.\d)?|half an?|an?|one|two|three|four|five|six|seven|eight|nine|ten)"
_HOUR_UNIT = r"\s*(?:h\b|hrs?\b|hours?\b|個鐘|個小時|小時|粒鐘)"
_EFFORT = re.compile(
    r"(?:\bneeds?|\btakes?|\brequires?|\bwill take|\bshould take|\bis about|要|需要|估計要)\s*(?:about|around|roughly|大概|約)?\s*"
    + _HOURS + _HOUR_UNIT, re.I)
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10, "half a": 0.5, "half an": 0.5}

_CLOCK = r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?"
_NOT_AFTER = re.compile(r"\b(?:don'?t|do not|no|never|stop)\s+(?:study(?:ing)?|plan(?:ning)?|revis(?:e|ing))"
                        r"(?:\s+anything)?\s+after\s+" + _CLOCK, re.I)
_NOT_BEFORE = re.compile(r"\b(?:don'?t|do not|no|never)\s+(?:study(?:ing)?|plan(?:ning)?|revis(?:e|ing))"
                         r"(?:\s+anything)?\s+before\s+" + _CLOCK, re.I)
_ZH_NOT_AFTER = re.compile(r"(?:唔好|不要|唔想)(?:排|溫|溫書|讀書)?(?:過|超過)?(?:夜晚|晚上|下晝)?\s*(\d{1,2})\s*點(?:之?後)?")
_ZH_NOT_BEFORE = re.compile(r"(?:唔好|不要)(?:排|溫|溫書|讀書)?(?:早過|早於)(?:朝早|早上)?\s*(\d{1,2})\s*點")
_MAX_DAY = re.compile(r"\b(?:at most|max(?:imum)?|no more than|up to|not more than)\s+(\d{1,2}(?:\.\d)?)"
                      r"\s*(?:h|hrs?|hours?)\s+(?:a|per|each)\s+day\b", re.I)
_ZH_MAX_DAY = re.compile(r"(?:每日|一日|每天)(?:最多|唔好多過|不超過)\s*(\d{1,2}(?:\.\d)?)\s*(?:個鐘|小時|粒鐘)")
_PREFER = re.compile(r"\b(?:i\s+)?(?:prefer|like)\s+(?:to\s+)?(?:study(?:ing)?|revis(?:e|ing))\s+(?:in\s+the\s+)?"
                     r"(mornings?|afternoons?|evenings?|nights?)\b", re.I)
_DAYNAMES = {"monday": "mon", "tuesday": "tue", "wednesday": "wed", "thursday": "thu", "friday": "fri",
             "saturday": "sat", "sunday": "sun", "weekend": "weekend"}
_NO_DAY = re.compile(r"\b(?:don'?t|do not|no|never)\s+(?:study(?:ing)?|plan(?:ning)?|revis(?:e|ing))\s+on\s+"
                     r"((?:(?:mon|tues|wednes|thurs|fri|satur|sun)days?|weekends?)"
                     r"(?:\s*(?:,|and|or)\s*(?:(?:mon|tues|wednes|thurs|fri|satur|sun)days?|weekends?))*)", re.I)
_ZH_DAY = {"一": "mon", "二": "tue", "三": "wed", "四": "thu", "五": "fri", "六": "sat", "日": "sun", "天": "sun"}
_ZH_NO_DAY = re.compile(r"(?:星期|禮拜)([一二三四五六日天])(?:唔好|不要)(?:排|溫|溫書|讀書)")
_ORDER = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _clock(h: str, m: str | None, ampm: str | None) -> str | None:
    hour, minute = int(h), int(m or 0)
    ap = (ampm or "").lower().replace(".", "")
    if ap == "pm" and hour < 12:
        hour += 12
    if ap == "am" and hour == 12:
        hour = 0
    if not ap and 1 <= hour <= 7:
        hour += 12  # "don't study after 9" means 21:00 for a student; early hours are pm unless said
    if hour > 23 or minute not in (0, 30):
        return None
    return f"{hour:02d}:{minute:02d}"


def _zh_clock(h: str, evening: bool) -> str | None:
    hour = int(h)
    if evening and hour < 12:
        hour += 12
    return f"{hour:02d}:00" if 0 <= hour <= 23 else None


def _days_without(excluded: set[str]) -> str | None:
    keep = [d for d in _ORDER if d not in excluded]
    return ",".join(keep) if keep and len(keep) < 7 else None


def _effort_hours(text: str) -> float | None:
    m = _EFFORT.search(text)
    if not m:
        return None
    raw = m.group(1).lower()
    val = _WORDS.get(raw) if raw in _WORDS else float(raw)
    return float(val) if val and 0.5 <= float(val) <= 60 else None


def detect_study_command(text: str):
    """The owner's study-plan command, or None."""
    t = text.strip()
    if not t or len(t) > 400:
        return None

    # 1. add the proposed plan to the calendar (T2, approved on a card)
    if _CAL.search(t) and _PLAN.search(t) and not _EFFORT.search(t):
        m = _PLAN_ID.search(t)
        pid = int(m.group(1) or m.group(2)) if m else None
        return ExportStudyPlanIntent(plan_id=pid)

    # 2. tick a block off
    skip = bool(_SKIP_STUDY.search(t))
    if skip or _DONE_STUDY.search(t):
        bm = _BLOCK_ID.search(t)
        cm = _COURSE_RE.search(t)
        return StudyBlockStatusIntent(block_id=int(bm.group(1)) if bm else None,
                                      course_code=re.sub(r"\s+", "", cm.group(1)).upper() if cm else None,
                                      status="skipped" if skip else "done")

    # 3. the owner's own estimate for one item
    hours = _effort_hours(t)
    if hours is not None:
        id_m = re.search(r"#(\d+)\b", t)
        hint = _EFFORT.split(t, maxsplit=1)[0].strip()[:120] or t[:120]
        return SetEffortIntent(item_id=id_m.group(1) if id_m else None, title_hint=hint, hours=hours)

    # 4. study window / daily cap / preferred time / days off
    fields: dict = {}
    if m := _NOT_AFTER.search(t):
        fields["window_end"] = _clock(m.group(1), m.group(2), m.group(3))
    if m := _NOT_BEFORE.search(t):
        ap = m.group(3) or "am"
        fields["window_start"] = _clock(m.group(1), m.group(2), ap)
    if m := _ZH_NOT_AFTER.search(t):
        fields["window_end"] = _zh_clock(m.group(1), evening=int(m.group(1)) < 12)
    if m := _ZH_NOT_BEFORE.search(t):
        fields["window_start"] = _zh_clock(m.group(1), evening=False)
    if m := (_MAX_DAY.search(t) or _ZH_MAX_DAY.search(t)):
        fields["max_hours_per_day"] = float(m.group(1))
    if m := _PREFER.search(t):
        word = m.group(1).lower().rstrip("s")
        fields["prefer"] = "evening" if word in ("evening", "night") else word
    excluded: set[str] = set()
    if m := _NO_DAY.search(t):
        for word in re.findall(r"[a-z]+", m.group(1).lower()):
            stem = word.rstrip("s")
            if stem == "weekend":
                excluded |= {"sat", "sun"}
            else:
                for full, short in _DAYNAMES.items():
                    if full.startswith(stem[:3]) and stem.endswith("day") and short != "weekend":
                        excluded.add(short)
    for m in _ZH_NO_DAY.finditer(t):
        excluded.add(_ZH_DAY[m.group(1)])
    if "週末" in t and re.search(r"(?:週末|周末)(?:唔好|不要)(?:排|溫)", t):
        excluded |= {"sat", "sun"}
    if excluded:
        fields["days"] = _days_without(excluded)
    fields = {k: v for k, v in fields.items() if v is not None}
    if fields:
        return UpdateStudyPrefsIntent(**fields)
    return None
