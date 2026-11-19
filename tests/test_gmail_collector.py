"""Tests for Gmail / Forwarded Outlook collector."""
from datetime import datetime, timezone
from secretary.collectors.gmail import parse_gmail_message_dict, collect_gmail_messages

SAMPLE_GMAIL_MSG = {
    "id": "1a1f3572c666de40",
    "snippet": "誠邀出席理大校慶日升旗禮...",
    "payload": {
        "headers": [
            {"name": "Subject", "value": "PolyU Innovation Challenge 2026 Registration Open"},
            {"name": "From", "value": "Innovation Office <innovation@polyu.edu.hk>"},
            {"name": "Date", "value": "Thu, 19 Nov 2026 18:25:34 +0800"},
        ],
        "body": {},
        "parts": [
            {
                "mimeType": "text/plain",
                "body": {
                    "data": "VGhlIGRlYWRsaW5lIHRvIHJlZ2lzdGVyIGlzIDMwIE5vdiAyMDI2IGF0IDIzOjU5Lg=="  # "The deadline to register is 30 Nov 2026 at 23:59."
                },
            }
        ],
    },
}


def test_parse_gmail_message_dict():
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    page = parse_gmail_message_dict(SAMPLE_GMAIL_MSG, now=now)

    assert page.kind == "outlook"
    assert "innovation@polyu.edu.hk" in page.source_name
    assert page.external_id == "email_1a1f3572c666de40"
    assert page.title == "PolyU Innovation Challenge 2026 Registration Open"
    assert "30 Nov 2026 at 23:59" in page.body_text
    assert page.received.year == 2026
    assert page.received.month == 11
    assert page.received.day == 19


def test_collect_gmail_with_mock_runner():
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)

    def mock_runner(cmd):
        return [SAMPLE_GMAIL_MSG]

    pages = collect_gmail_messages(query="polyu", max_results=1, now=now, runner=mock_runner)
    assert len(pages) == 1
    assert pages[0].title == "PolyU Innovation Challenge 2026 Registration Open"
