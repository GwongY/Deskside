"""Deterministic parser for owner lecture-recording commands in chat and Discord.

Owner-only: never added to the model's intent schema, so text inside mail, web pages, or
transcripts can never follow a course, approve a host, or ask for a transcript.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

LectureAction = Literal["follow", "unfollow", "list", "get_transcript", "request_link", "check_course"]

_COURSE_RE = re.compile(r"\b([A-Za-z]{2,6})[\s\-]?(\d{3,4}[A-Za-z]?)\b")
_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")
_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")

_FOLLOW_RE = re.compile(
    r"(?:start|begin)\s+(?:getting|grabbing|fetching|saving|tracking|following|get|grab|fetch|save|track|follow)\s+(?:the\s+)?(?:lecture\s+)?(?:transcripts?|recordings?|lectures?)\s+(?:for|of)\s+.+"
    r"|(?:track|follow)\s+(?:the\s+)?(?:lecture\s+)?(?:transcripts?|recordings?|lectures?)\s+(?:for|of)\s+.+"
    r"|(?:get|grab|fetch|save)\s+(?:the\s+)?(?:lecture\s+)?(?:transcripts|recordings|lectures)\s+(?:for|of)\s+.+"
    r"|(?:follow)\s+[A-Za-z]{2,6}[\s\-]?\d{3,4}[A-Za-z]?(?:\s+lectures?|\s+recordings?)?"
    r"|(?:幫我跟|追蹤|追踪|開始拎|開始攞|开始拿|帮我跟).{0,16}(?:錄影|錄像|录像|字幕|逐字稿|transcript|lecture)",
    re.IGNORECASE,
)
_UNFOLLOW_RE = re.compile(
    r"(?:stop|quit|pause)\s+(?:getting|grabbing|fetching|saving|tracking|following)\s+(?:the\s+)?(?:lecture\s+)?(?:transcripts?|recordings?|lectures?)\s+(?:for|of)\s+.+"
    r"|unfollow\s+[A-Za-z]{2,6}[\s\-]?\d{3,4}[A-Za-z]?"
    r"|stop\s+following\s+[A-Za-z]{2,6}[\s\-]?\d{3,4}[A-Za-z]?"
    r"|(?:唔好再跟|停止追蹤|停止追踪|唔要再拎|取消追蹤|取消追踪).{0,16}(?:錄影|錄像|录像|字幕|逐字稿|transcript|lecture)",
    re.IGNORECASE,
)
_LIST_RE = re.compile(
    r"\b(?:which|what)\s+(?:lectures?|courses?|recordings?)\s+(?:do\s+you|are\s+you)\s+follow(?:ing)?\b"
    r"|\blist\s+(?:followed\s+)?(?:lecture|recording)\s*(?:courses?)?\b"
    r"|(?:你跟緊|跟緊|追蹤緊|追踪紧).{0,12}(?:邊啲|哪|哪些|邊個)?(?:科|課程|课程)?(?:錄影|錄像|录像|字幕|逐字稿)?",
    re.IGNORECASE,
)
_GET_TRANSCRIPT_RE = re.compile(
    r"\b(?:give|send|show|get|share|fetch)\s+(?:me\s+)?(?:the\s+)?transcript\b"
    r"|\btranscript\s+(?:of|for)\b"
    r"|(?:俾我|給我|给我|拎|拿|攞|發我|发我|睇|看).{0,16}(?:逐字稿|字幕|transcript)",
    re.IGNORECASE,
)
_CHECK_RECORDINGS_RE = re.compile(
    r"\b(?:check|find|look\s+for)\s+(?:new\s+)?(?:recordings?|lectures?|transcripts?)\b"
    r"|(?:查|搵|找|睇吓|看看).{0,12}(?:錄影|錄像|录像|字幕|逐字稿)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LectureCommand:
    action: LectureAction
    course: str | None = None
    week_hint: str | None = None
    url: str | None = None


def _extract_course(text: str) -> str | None:
    m = _COURSE_RE.search(text or "")
    if not m:
        return None
    return f"{m.group(1).upper()}{m.group(2).upper()}"


def _extract_week_hint(text: str) -> str | None:
    low = (text or "").lower()
    dm = _DATE_RE.search(low)
    if dm:
        return dm.group(1)
    if "last week" in low or "上星期" in low or "上週" in low or "上周" in low:
        return "last_week"
    if "this week" in low or "今星期" in low or "這星期" in low or "本週" in low or "本周" in low:
        return "this_week"
    return None


def detect_lecture_command(text: str) -> LectureCommand | None:
    """Detect an owner lecture-recording request from plain text, or return None."""
    raw = (text or "").strip()
    if not raw or len(raw) > 500:
        return None

    course = _extract_course(raw)
    url_match = _URL_RE.search(raw)
    url = url_match.group(0).rstrip(".,;:!?。，；：！？") if url_match else None

    if _UNFOLLOW_RE.search(raw) and course:
        return LectureCommand(action="unfollow", course=course)

    if _FOLLOW_RE.search(raw) and course:
        return LectureCommand(action="follow", course=course, url=url)

    if _LIST_RE.search(raw):
        return LectureCommand(action="list")

    if url and re.search(r"\b(?:transcript|recording|lecture|captions?|subtitles?)\b|錄影|逐字稿|字幕", raw, re.I):
        return LectureCommand(action="request_link", course=course, url=url)

    if _GET_TRANSCRIPT_RE.search(raw) and course:
        return LectureCommand(
            action="get_transcript",
            course=course,
            week_hint=_extract_week_hint(raw),
        )

    if _CHECK_RECORDINGS_RE.search(raw) and course:
        return LectureCommand(action="check_course", course=course)

    return None
