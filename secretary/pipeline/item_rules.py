"""Corrections made by code to what the small model extracted from one message. No model, no database.

1. A period ("register from 31 December to 4 January") is due on its last day, not its first.
2. A class, lab, talk or trip is something to attend, not a deadline, unless the words around its date ask for something by then.
3. An invitation is not a plan: an event the student was only invited to is titled "Invitation: ...", until they join.

Every rule reads the words of the message around the item's own date. When they do not decide, the item stays as the model
made it: showing a class as a deadline is a smaller mistake than hiding a true deadline."""
from __future__ import annotations

import dataclasses
import re
from calendar import month_abbr, month_name
from collections.abc import Callable
from datetime import date, datetime
from zoneinfo import ZoneInfo

from secretary.domain import ItemRow

INVITATION = "Invitation: "
MAX_PERIOD_DAYS = 200
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MON = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
        r"nov(?:ember)?|dec(?:ember)?)\b\.?")
_D = r"(?<!\d)\d{1,2}(?:st|nd|rd|th)?(?!\d)"
_WEEKDAY = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*|(?:星期|週|周|禮拜)?[一二三四五六日]"
_CLOCK = (r"\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.|noon)|\d{1,2}:\d{2}|noon|midnight|"
          r"(?:上午|早上|朝早|中午|下午|晚上|夜晚)?\s*\d{1,2}\s*[時时點点](?:半|\d{1,2}\s*分)?")


def _date_token(tag: str) -> str:
    """One written date, with its parts in groups named after `tag`."""
    return (rf"(?:(?P<y1{tag}>20\d\d)[-/.](?P<m1{tag}>\d{{1,2}})[-/.](?P<d1{tag}>\d{{1,2}})(?!\d)"
            rf"|(?:(?P<y2{tag}>20\d\d)\s*年\s*)?(?P<m2{tag}>\d{{1,2}})\s*月\s*(?P<d2{tag}>\d{{1,2}})\s*[日號号]"
            rf"|(?P<d3{tag}>{_D})\s*(?:of\s+)?(?P<m3{tag}>{_MON})(?:,?\s*(?P<y3{tag}>20\d\d))?"
            rf"|(?P<m4{tag}>\b{_MON})\s*(?P<d4{tag}>{_D})(?:,?\s*(?P<y4{tag}>20\d\d))?"
            rf"|(?<![\d/])(?P<d5{tag}>\d{{1,2}})/(?P<m5{tag}>\d{{1,2}})(?:/(?P<y5{tag}>20\d\d))?(?![\d/]))")


_NOISE = rf"(?:[\s,()（），]|{_WEEKDAY}|{_CLOCK}|\bat\b){{0,12}}"
_TO = r"(?:to|until|till|through|and\s+(?:ends?|closes?)(?:\s+on)?|-|–|—|~|至|到)"
_FULL_PERIOD_RE = re.compile(_date_token("a") + _NOISE + _TO + _NOISE + _date_token("b"), re.IGNORECASE)
_SHORT_PERIOD_RE = re.compile(rf"(?P<d0>{_D})\s*{_TO}\s*(?={_D}\s*(?:of\s+)?{_MON})" + _date_token("b"), re.IGNORECASE)
_AFTER_CLOCK_RE = re.compile(rf"^(?:[\s,()（），@]|{_WEEKDAY}|\bat\b|\bby\b){{0,8}}({_CLOCK})", re.IGNORECASE)

# something to do inside a period, as opposed to something that lasts from one day to another
_TO_DO_RE = re.compile(
    r"\b(?:regist(?:er|ration)|sign[\s-]?up|enrol(?:l|ment|lment)?|appl(?:y|ications?)|nominat\w*|submi(?:t|ssion)\w*|add[\s/]*drop|"
    r"subject\s+selection|survey|questionnaire|book(?:ing)?|pay(?:ment)?|collect(?:ion)?|declar\w*|complete|renew\w*)"
    r"|報名|登記|申請|提名|提交|遞交|繳交|繳費|選科|加退選|問卷|預約|領取", re.IGNORECASE)
_OPENS_RE = re.compile(r"\b(?:opens?|opening|starts?|begins?|commences?)\b|開始|開放", re.IGNORECASE)

_ACTIVITY_RE = re.compile(
    r"\b(?:lectures?|tutorials?|class(?:es)?|labs?|laborator(?:y|ies)|practicals?|seminars?|webinars?|talks?|workshops?|briefings?|"
    r"info(?:rmation)?\s+(?:session|day)s?|orientation|tours?|trips?|visits?|excursions?|fairs?|ceremon(?:y|ies)|concerts?|"
    r"gatherings?|part(?:y|ies)|open\s+day|forums?|symposium|conference|sharing\s+sessions?|consultation)\b"
    r"|講座|導修|課堂|上課|實驗課|研討會|工作坊|分享會|簡介會|迎新|參觀|考察|交流團|旅行|活動|典禮|音樂會|論壇", re.IGNORECASE)
_GATHERING_RE = re.compile(
    r"\b(?:venue|room|rm|held|takes?\s+place|taking\s+place|location|zoom|teams|hall|theatre|theater|auditorium|join\s+us|attend(?:ance)?|"
    r"meet(?:ing)?\s+(?:at|point)|speakers?|welcome|invited?|assemble|depart\w*|itinerary)\b"
    r"|\b\d{1,2}[:.]\d{2}\s*(?:am|pm)?\s*(?:-|–|—|to)\s*\d{1,2}[:.]\d{2}|地點|課室|舉行|出席|參加|集合|講者|歡迎", re.IGNORECASE)
_GRADED_RE = re.compile(
    r"\b(?:tests?|exam\w*|quiz(?:zes)?|mid-?terms?|assessments?|presentations?|viva|orals?)\b|測驗|考試|小測|默書|匯報|口試", re.IGNORECASE)
_WORK_RE = re.compile(
    r"\b(?:reports?|assignments?|homework|projects?|essays?|papers?|worksheets?|problem\s+sets?|journals?|proposals?|drafts?|exercises?|"
    r"pre-?labs?|forms?|slides|posters?|portfolio|fees?|payments?|reflections?|logbooks?|dissertation|thesis)\b"
    r"|報告|功課|作業|習作|論文|計劃書|日誌|專題|表格|費用", re.IGNORECASE)
_DUE_RE = re.compile(
    r"\b(?:due|deadlines?|submi(?:t|ts|tted|ssion|ssions)|hand(?:ed)?[\s-]+in|turn(?:ed)?\s+in|upload|no\s+later\s+than|on\s+or\s+before|"
    r"before|by|until|till|clos(?:e|es|ed|ing)|cut-?off|last\s+(?:day|date|chance)|expir\w*|latest|return|pay|complete|reply|confirm|rsvp|"
    r"must\s+(?!attend|come|arrive|be\s+present))\b"
    r"|截止|限期|提交|遞交|呈交|繳交|交(?=\S{0,6}(?:功課|報告|作業))|繳費|回覆|之前|(?<=[日號号])前", re.IGNORECASE)
_DUE_AFTER_RE = re.compile(
    r"^[\s,()（）\d:.]{0,16}(?:am|pm)?[\s,)）]*(?:(?:is|are|will\s+be)\s+)?(?:the\s+|our\s+|your\s+)?(?:\w+\s+)?"
    r"(?:deadline|due\b|last\s+(?:day|date)|cut-?off|or\s+(?:before|earlier))|^[^\n。，,]{0,10}(?:或之前|之前|前|截止)", re.IGNORECASE)
_NOW_OPEN_RE = re.compile(r"\b(?:registrations?|applications?|enrol?lments?|sign-?ups?)\s+(?:(?:is|are)\s+)?(?:now\s+)?open\b(?:\s+(?:for|to))?",
                          re.IGNORECASE)
_SIGNUP_TITLE_RE = re.compile(
    r"\s*[-–—:(]*\s*\b(?:event\s+)?(?:regist(?:er|ration)|sign[\s-]?up|rsvp|enrol?lment|application)\b(?:\s+(?:deadline|cut-?off|due|closes?))?"
    r"(?:\s+(?:for|to))?\s*\)?\s*|\s*(?:報名|登記)(?:截止|限期)?(?:日期)?\s*", re.IGNORECASE)

_INVITES_RE = re.compile(
    r"\b(?:(?:you\s+are|you're|are|be|is)\s+(?:all\s+)?(?:cordially\s+|warmly\s+)?invited|(?:cordially\s+|warmly\s+)?invites?\s+(?:you|all|students)|"
    r"join\s+us|all\s+(?:are\s+)?welcome|don'?t\s+miss|interested\s+(?:students?|parties|in)|if\s+(?:you\s+are|you're)\s+interested|"
    r"(?:register|sign\s*up|enrol?l|apply|rsvp|book)\s+(?:now|here|today|online|via|at|by|before|through|for)|limited\s+(?:seats?|quota|places)|"
    r"first[\s-]come|registration\s+(?:is\s+)?(?:now\s+)?open|quota)\b|歡迎(?:各位|參加|同學|報名)|誠邀|邀請|名額|先到先得|有興趣|踴躍", re.IGNORECASE)
_JOINED_RE = re.compile(
    r"\b(?:you\s+(?:have|are)\s+(?:been\s+|now\s+|successfully\s+|already\s+)*(?:registered|enrolled|enroled|confirmed|selected|accepted|allocated|"
    r"assigned|signed\s+up|offered)|(?:registration|booking|application|enrol?lment|place|seat|participation)\s+(?:has\s+been\s+|have\s+been\s+|is\s+|was\s+)"
    r"(?:now\s+)?(?:successful(?:ly)?|confirmed|accepted|approved|received)|thank(?:s|\s+you)\s+for\s+(?:registering|signing\s+up|joining|your\s+"
    r"(?:registration|booking|enrol?lment))|(?:confirmation|confirming)\s+(?:of\s+)?your|your\s+(?:e-?)?ticket|successfully\s+(?:registered|enrolled))\b"
    r"|(?:已|經已)(?:成功)?(?:報名|登記|確認|取錄)|成功(?:報名|登記)|報名成功|獲(?:取錄|選|接納)", re.IGNORECASE)
_REQUIRED_RE = re.compile(
    r"\b(?:compulsory|mandatory|(?:are|is)\s+required\s+to|must\s+attend|required\s+to\s+attend|attendance\s+(?:is|will\s+be)\s+(?:required|taken|recorded))\b"
    r"|必須出席|必須參加|必修|強制|點名|務必出席", re.IGNORECASE)
_NOT_REQUIRED_RE = re.compile(r"\b(?:not|non|isn'?t)[\s-]+(?:compulsory|mandatory|required)\b|非(?:必須|強制)|不(?:是)?(?:必須|強制)", re.IGNORECASE)
_SENTENCE_END_RE = re.compile(r"(?<=[!?。！？;；])|(?<=[.])\s+(?=[A-Z\u4e00-\u9fff])|\n")


def date_patterns(d: date) -> tuple[str, ...]:
    """Every way the calendar date `d` is commonly written (ISO, D/M, DD Mon, Mon DD, 18th, M月D日)."""
    y, m, day = d.year, d.month, d.day
    mon = "|".join([month_abbr[m], month_name[m], *(["Sept"] if m == 9 else [])])
    return (
        rf"(?<!\d){y}[-/.]0?{m}[-/.]0?{day}(?!\d)",
        rf"(?<!\d)0?{day}[-/.]0?{m}(?:[-/.](?:{y}|{y % 100:02d}))?(?!\d)",
        rf"(?<!\d)0?{day}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{mon})\.?\b",
        rf"\b(?:{mon})\.?\s+0?{day}(?:st|nd|rd|th)?(?!\d)",
        rf"(?<!\d)0?{day}(?:st|nd|rd|th)\b",  # "Friday 18th": an ordinal day is never a coincidence
        rf"(?<!\d)0?{m}\s*月\s*0?{day}\s*[日號号]",
    )


def _token_day(m: re.Match[str], tag: str, near: date) -> date | None:
    for i in range(1, 6):
        if m.group(f"d{i}{tag}") is None:
            continue
        mon = m.group(f"m{i}{tag}")
        month = int(mon) if mon.isdigit() else _MONTHS.index(mon[:3].lower()) + 1
        day = int(re.match(r"\d+", m.group(f"d{i}{tag}"))[0])
        year = m.group(f"y{i}{tag}")
        try:
            got = date(int(year) if year else near.year, month, day)
            return got if year or got >= near else date(near.year + 1, month, day)
        except ValueError:
            return None
    return None


def period_end(first: date, text: str) -> tuple[date, str, str] | None:
    """(last day, the clock time written after it, the words before the period) for a period in `text` that starts on `first`."""
    for m in _FULL_PERIOD_RE.finditer(text):
        if _token_day(m, "a", first) == first and (last := _token_day(m, "b", first)):
            break
    else:
        for m in _SHORT_PERIOD_RE.finditer(text):  # "23 - 24 January"
            last = _token_day(m, "b", first)
            if last and last.month == first.month and int(re.match(r"\d+", m["d0"])[0]) == first.day:
                break
        else:
            return None
    if not 0 < (last - first).days <= MAX_PERIOD_DAYS:
        return None
    clock = _AFTER_CLOCK_RE.match(text[m.end():])
    return last, clock[1] if clock else "", text[:m.start()]


def _around(line: str, quote: str) -> str:
    return line if quote.strip() and quote.strip() in line else f"{line} {quote}"


def _words_about(d: date, text: str) -> tuple[str, str] | None:
    """The words of the sentence before and after the date `d`, up to the next date, or None if the date is not written."""
    for sentence in _SENTENCE_END_RE.split(text):
        spans = [m.span() for p in date_patterns(d) for m in re.finditer(p, sentence, re.IGNORECASE)]
        if not spans:
            m = next((m for m in _SHORT_PERIOD_RE.finditer(sentence) if int(re.match(r"\d+", m["d0"])[0]) == d.day), None)
            if m is None:
                continue
            spans = [m.span()]
        start, end = min(spans)
        others = [m.span() for m in re.finditer(_date_token("x"), sentence, re.IGNORECASE)]
        left = max((b for _a, b in others if b <= start), default=0)
        right = min((a for a, _b in others if a >= end), default=len(sentence))
        return sentence[left:start], sentence[end:right]
    return None


def _asks_by(d: date, unit: str) -> bool:
    """True when the message asks for something by the date `d` (or when no sentence with that date can tell)."""
    unit = _NOW_OPEN_RE.sub(" ", unit)
    words = _words_about(d, unit)
    if words is None:
        return bool(_DUE_RE.search(unit) or _TO_DO_RE.search(unit))
    before, after = words
    return bool(_DUE_RE.search(before) or _TO_DO_RE.search(before) or _DUE_AFTER_RE.search(after))


def is_only_invited(text: str) -> bool:
    """The message invites the student and does not say that they already joined or have to come."""
    if not _INVITES_RE.search(text) or _JOINED_RE.search(text):
        return False
    return not _REQUIRED_RE.search(_NOT_REQUIRED_RE.sub(" ", text))


def _last_day_of_period(it: ItemRow, unit: str, tz: ZoneInfo, clock_of: Callable[[str], tuple[int, int] | None]) -> ItemRow:
    first = it.due_at.astimezone(tz).date()
    found = period_end(first, unit)
    if found is None:
        return it
    last, clock, before = found
    if not _TO_DO_RE.search(f"{it.title} {before[-160:]}"):
        return it  # a trip or an exam week lasts from one day to the other: its first day is right
    if _OPENS_RE.search(it.title):  # "Registration opens": worth knowing, but nothing is due that day
        return dataclasses.replace(it, type="event", item_type="optional_event", is_mandatory=False)
    hm = clock_of(clock) if clock else None
    due = datetime(last.year, last.month, last.day, *(hm or (0, 0)), tzinfo=tz)
    return dataclasses.replace(it, due_at=due, time_known=hm is not None, due_date=last.isoformat(),
                               due_time=f"{due:%H:%M}" if hm else None)


def _event_not_deadline(it: ItemRow, unit: str, tz: ZoneInfo) -> ItemRow:
    d = it.due_at.astimezone(tz).date()
    title = it.title
    if _GRADED_RE.search(f"{title} {it.evidence_quote}") or _asks_by(d, unit):
        return it
    if _SIGNUP_TITLE_RE.search(title):  # a sign-up deadline that the message does not state
        title = _SIGNUP_TITLE_RE.sub(" ", title).strip(" -–—:") or title
    if _WORK_RE.search(title) or not _ACTIVITY_RE.search(f"{title} {it.evidence_quote}") or not _GATHERING_RE.search(unit):
        return it
    return dataclasses.replace(it, type="event", title=title, item_type="optional_event", is_mandatory=False)


def apply_item_rules(items: list[ItemRow], text: str, *, tz: ZoneInfo, line_of: Callable[[str, str], str],
                     clock_of: Callable[[str], tuple[int, int] | None],
                     disabled_rules: frozenset[str] = frozenset()) -> tuple[list[ItemRow], int]:
    """The items with the three rules applied, and how many became the same item as another one and were dropped.

    `disabled_rules` may contain any of {"period", "event", "invitation"} to score each rule removal alone.
    """
    invited = False if "invitation" in disabled_rules else is_only_invited(text)
    out: list[ItemRow] = []
    seen: set[tuple] = set()
    dropped = 0
    for it in items:
        if not it.suspicious and it.due_at is not None:
            unit = _around(line_of(it.evidence_quote, text), it.evidence_quote)
            if it.type in ("deadline", "opportunity"):
                moved = it if "period" in disabled_rules else _last_day_of_period(it, unit, tz, clock_of)
                if moved is it and it.type == "deadline" and "event" not in disabled_rules:
                    it = _event_not_deadline(it, unit, tz)
                else:
                    it = moved
            if it.type == "event" and invited and not it.course and not _GRADED_RE.search(it.title) \
                    and "invit" not in it.title.lower() and "邀請" not in it.title:
                it = dataclasses.replace(it, title=INVITATION + it.title, is_mandatory=False)
        key = (it.type, it.due_at, " ".join(it.title.casefold().split())) if it.due_at is not None else (id(it),)
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        out.append(it)
    return out, dropped
