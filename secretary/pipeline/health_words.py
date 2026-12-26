"""Reads "I slept 7 hours last night" / "尋晚瞓咗六個鐘半" in the owner's own words. Code only, no model.

Deliberately strict: every clause of the message must be, as a whole, a number with a health unit or word
that the owner says about themselves. A question, a plan, a reminder or a longer sentence gives None.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_WORDS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), start=1)}
_ZH_DIGITS = {"零": 0, "一": 1, "二": 2, "兩": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_ZH_UNITS = {"十": 10, "百": 100, "千": 1000, "萬": 10000, "万": 10000}
_ZN = r"(?:\d+(?:\.\d+)?|[零一二兩两三四五六七八九十百千萬万]+)"
_N = r"\d+(?:\.\d+)?"

# Which day a word means, as days before today. "last night" is the night that ended today for sleep,
# and yesterday evening for anything else.
_DAY_WORDS = (
    (re.compile(r"\b(?:last\s+night)\b|昨晚|尋晚|琴晚|噚晚"), "night"),
    (re.compile(r"\b(?:yesterday)\b|昨日|昨天|尋日|琴日|噚日"), 1),
    (re.compile(r"\b(?:today|this\s+morning|so\s+far)\b|今日|今天|今朝"), 0),
)

_DUR = (rf"(?P<h>{_N})(?P<half1>\s*half)?\s*(?:hours?|hrs?|h)(?P<half2>\s*half)?"
        rf"(?:\s*(?P<hm>\d{{1,2}})\s*(?:minutes?|mins?|m)?)?|(?P<m>{_N})\s*(?:minutes?|mins?)")
_HR = r"(?:\s*(?:is|was|:|=)\s*|\s+)(?P<n>" + _N + r")(?:\s*bpm)?"

_EN = (
    ("sleep_min", rf"(?:i\s+)?(?:only\s+)?(?:slept|sleep\s+was)(?:\s+for)?\s+(?:{_DUR})"),
    ("sleep_min", rf"(?:i\s+)?(?:only\s+)?(?:got|had)\s+(?:{_DUR})\s+(?:of\s+)?sleep"),
    ("sleep_min", rf"my\s+sleep\s+(?:was|is)\s+(?:{_DUR})"),
    ("steps", rf"(?:i\s+)?(?:walked|did|got|took|have\s+done|i've\s+done)\s+(?P<n>{_N})\s*(?P<k>k)?\s+steps"),
    ("steps", rf"my\s+steps?(?:\s+count)?\s*(?:are|were|is|was|:)\s*(?P<n>{_N})\s*(?P<k>k)?"),
    ("exercise_min", rf"(?:i\s+)?(?:ran|jogged|swam|cycled|exercised|worked\s+out|trained)(?:\s+for)?\s+(?:{_DUR})"),
    ("exercise_min", rf"(?:i\s+)?(?:did|got|had)\s+(?:{_DUR})\s+of\s+(?:exercise|running|swimming|cycling|sport)"),
    ("resting_hr", rf"my\s+resting\s+(?:heart\s+rate|hr|pulse){_HR}"),
    ("heart_rate", rf"my\s+(?:heart\s+rate|pulse){_HR}"),
)
_ZH_DUR = (rf"(?:(?P<h>{_ZN})(?:個)?(?P<half1>半)?(?:鐘頭|鐘|钟头|小時|小时)(?P<half2>半)?(?:(?P<hm>{_ZN})(?:分鐘|分钟|分)?)?"
           rf"|(?P<m>{_ZN})(?:分鐘|分钟))")
_ZH = (
    ("sleep_min", rf"(?:瞓|訓|睡)(?:咗|左|了)?{_ZH_DUR}"),
    ("steps", rf"(?:行|走)(?:咗|左|了)?(?P<n>{_ZN})步"),
    ("exercise_min", rf"(?:跑步|跑|游水|游泳|做運動|運動|做gym|健身|踩單車)(?:咗|左|了)?{_ZH_DUR}"),
    ("resting_hr", rf"(?:靜止|静止)(?:心率|心跳)(?:係|是|:|：)?(?P<n>{_ZN})(?:下)?"),
    ("heart_rate", rf"(?:心率|心跳)(?:係|是|:|：)?(?P<n>{_ZN})(?:下)?"),
)

_DELETE_EN = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:delete|remove|erase|clear)\s+(?:the\s+|my\s+)?(?:typed\s+)?"
    r"(?P<what>sleep|steps|exercise|resting\s+heart\s+rate|heart\s+rate)(?:\s+(?:entry|number))?"
    r"(?P<typed>\s+(?:that\s+)?i\s+(?:typed|entered|added|logged|put\s+in))?"
    r"(?:\s+(?:for|from|on))?(?:\s+(?P<day>today|yesterday|last\s+night|this\s+morning))?$")
_DELETE_ZH = re.compile(
    r"^(?:請|唔該|幫我)?(?:刪除|刪走|刪咗|刪|删除|删|移除)(?:我)?(?P<day>今日|今天|尋日|琴日|昨日|昨天|尋晚|琴晚|昨晚)?(?:我)?"
    r"(?P<typed>(?:打|輸入|入)(?:咗|左)?)?(?:嘅|的)?(?P<what>睡眠|步數|運動|靜止心率|心率|心跳)(?:紀錄|記錄)?$")
_MEASURES = {"sleep": "sleep_min", "steps": "steps", "exercise": "exercise_min", "resting heart rate": "resting_hr",
             "heart rate": "heart_rate", "睡眠": "sleep_min", "步數": "steps", "運動": "exercise_min",
             "靜止心率": "resting_hr", "心率": "heart_rate", "心跳": "heart_rate"}


@dataclass
class HealthWords:
    action: str  # "save" | "delete"
    # (measure, value or None when deleting, days before today)
    entries: list[tuple[str, float | None, int]] = field(default_factory=list)


def zh_number(text: str) -> float:
    """'8000', '六', '八千', '一萬二' (= 12000) -> a number."""
    if re.fullmatch(_N, text):
        return float(text)
    total = section = digit = 0
    unit = 1
    last_unit = 1
    for ch in text:
        if ch in _ZH_DIGITS:
            digit = _ZH_DIGITS[ch]
            unit = 1 if ch == "零" else last_unit // 10 or 1
            if ch == "零":
                last_unit = 1
        elif _ZH_UNITS[ch] == 10000:
            total = (section + digit or 1) * 10000
            section = digit = 0
            last_unit = 10000
        else:
            last_unit = _ZH_UNITS[ch]
            section += (digit or 1) * last_unit
            digit = 0
    return float(total + section + digit * (unit if digit else 1))


def _day(text: str) -> tuple[str, int | str | None]:
    """Take the day word out of a clause."""
    found: int | str | None = None
    for rx, value in _DAY_WORDS:
        if rx.search(text):
            if found is not None:
                return text, "two"
            found, text = value, rx.sub(" ", text)
    return text, found


def _offset(day: int | str | None, measure: str) -> int:
    if day == "night":
        return 0 if measure == "sleep_min" else 1
    return int(day or 0)


def _value(measure: str, groups: dict[str, str | None]) -> float:
    if groups.get("n") is not None:
        return zh_number(groups["n"]) * (1000 if groups.get("k") else 1)
    if groups.get("m") is not None:
        return zh_number(groups["m"])
    hours = zh_number(groups["h"]) + (0.5 if groups.get("half1") or groups.get("half2") else 0)
    return hours * 60 + (zh_number(groups["hm"]) if groups.get("hm") else 0)


def _clause(clause: str) -> tuple[str, float, int] | None:
    clause, day = _day(clause)
    if day == "two":
        return None
    zh = bool(re.search(r"[\u4e00-\u9fff]", clause))
    if zh:
        body = re.sub(r"\s+|[我啊呀喇啦]|大約|大概|約|其實|先至", "", clause)
    else:
        body = " ".join(clause.split())
        body = re.sub(r"\b(?:about|around|roughly|only|just|also)\b\s*", "", body).strip()
    for measure, pattern in (_ZH if zh else _EN):
        m = re.fullmatch(pattern, body)
        if m:
            return measure, _value(measure, m.groupdict()), _offset(day, measure)
    return None


def _normalise(text: str) -> str:
    t = " ".join((text or "").strip().casefold().replace("’", "'").split())
    t = t.rstrip(" .!。！~")
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
    # a correction: "actually I slept 8 hours, not 7"
    t = re.sub(r"^(?:(?:actually|sorry|oh|no|correction|btw)\b[\s,:]*)+", "", t)
    t = re.sub(r"^(?:其實|唔好意思|更正)[\s,，:：]*", "", t)
    t = re.sub(r"\s*[,，]?\s*(?:\bnot\b\s*[\w.]+(?:\s*(?:hours?|h|steps|minutes|mins|bpm))?|唔係[^,，]{1,10})$", "", t)
    for word, n in _WORDS.items():
        t = re.sub(rf"\b{word}\b", str(n), t)
    t = re.sub(r"\band\s+a\s+half\b", "half", t)
    return re.sub(r"\b(hours?|hrs?)\s+and\s+(?=\d)", r"\1 ", t)


def parse(text: str) -> HealthWords | None:
    """What the owner is typing in or taking out, or None when the message is anything else."""
    if not text or len(text) > 160 or re.search(r"[?？]|嗎|咪", text):
        return None
    t = _normalise(text)
    for rx in (_DELETE_EN, _DELETE_ZH):
        m = rx.match(t)
        if m and (m.group("typed") or m.group("day")):
            what = " ".join(m.group("what").split())
            _, day = _day(m.group("day") or "")
            measure = _MEASURES[what]
            return HealthWords("delete", [(measure, None, _offset(day, measure))])
    whole = _clause(t)
    if whole:
        return HealthWords("save", [whole])
    parts = [p for p in re.split(r"\s*(?:[,，;；]|\band\b|同埋|同時)\s*", t) if p]
    found = [_clause(p) for p in parts]
    if len(parts) > 1 and all(found):
        return HealthWords("save", [f for f in found if f])
    return None
