"""Clock times in the owner's own words, and reminders that keep the hour. Made-up messages; no model."""
from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

import pytest

from secretary.chat.intents import detect_reminder_request
from secretary.chat.local_answers import reminder_due
from secretary.chat.said_time import said_time

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 28, 10, 0, tzinfo=HK)  # a Monday


@pytest.mark.parametrize("text, want", [
    ("朝早九點", time(9)), ("下晝三點半", time(15, 30)), ("兩點", time(14)), ("11點", time(11)), ("晚8點半", time(20, 30)),
    ("move it to 5pm", time(17)), ("at 15:30", time(15, 30)), ("12am", time(0)), ("from 2pm to 3pm", None), ("3個鐘", None), ("fri", None),
])
def test_one_time_is_read_and_two_or_none_are_not(text, want):
    assert said_time(text) == want


@pytest.mark.parametrize("text, what, due", [
    ("提我聽日朝早九點食藥", "食藥", datetime(2026, 12, 29, 9)),
    ("提醒我星期五晚8點半攞衫", "攞衫", datetime(2027, 1, 1, 20, 30)),
    ("提我聽晚八點打畀阿媽", "打畀阿媽", datetime(2026, 12, 29, 20)),
    ("提我下晝三點打畀阿媽", "打畀阿媽", datetime(2026, 12, 28, 15)),
    ("提我朝早九點食藥", "食藥", datetime(2026, 12, 29, 9)),  # nine has passed today
    ("remind me to take my pills at 9am tomorrow", "take my pills", datetime(2026, 12, 29, 9)),
    ("remind me to call mum at 3pm", "call mum", datetime(2026, 12, 28, 15)),
])
def test_a_reminder_keeps_its_hour(text, what, due):
    got = detect_reminder_request(text)
    assert got is not None and got.what == what
    assert reminder_due(got.when_text, now=NOW, tz=HK) == (due.replace(tzinfo=HK), True)
