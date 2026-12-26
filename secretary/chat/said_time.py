"""The clock time in the owner's own words ("3pm", "15:30", "下晝三點半"), read by code: the small model mixes hours up."""
from __future__ import annotations

import re
from datetime import time

_ZH_HOUR = {c: n for n, c in enumerate("一二三四五六七八九十", 1)} | {"兩": 2, "十一": 11, "十二": 12}
_LATE = ("下晝", "下午", "晏晝", "夜晚", "今晚", "聽晚", "晚上", "晚")
SAID_TIME = re.compile(
    r"(?P<part>朝早|早上|上晝|上午|下晝|下午|晏晝|夜晚|今晚|聽晚|晚上|晚|朝)?\s*(?P<zh>十[一二]|[一二兩三四五六七八九十]|\d{1,2})\s*點(?:鐘)?(?P<half>半)?"
    r"|\b(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>[ap]m)\b|\b(?P<h2>\d{1,2}):(?P<m2>\d{2})\b", re.I)


def said_time(text: str) -> time | None:
    """The one clock time in the text, or None when there is none or more than one."""
    found = list(SAID_TIME.finditer(text))
    if len(found) != 1:
        return None
    m = found[0]
    if m["zh"]:
        hour, minute = _ZH_HOUR.get(m["zh"]) or int(m["zh"]), 30 if m["half"] else 0
        if hour < 12 and (m["part"] in _LATE or (not m["part"] and hour < 8)):
            hour += 12  # nobody says 兩點 for two in the morning
    elif m["ap"]:
        hour, minute = int(m["h"]) % 12 + (12 if m["ap"].lower() == "pm" else 0), int(m["m"] or 0)
    else:
        hour, minute = int(m["h2"]), int(m["m2"])
    return time(hour, minute) if hour < 24 and minute < 60 else None
