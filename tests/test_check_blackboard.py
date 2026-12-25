"""Offline tests for Piece 2: scripts/check_blackboard.py prints no personal values."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "check_blackboard.py"
_SPEC = importlib.util.spec_from_file_location("check_blackboard", SCRIPT_PATH)
assert _SPEC and _SPEC.loader
bb = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bb)

BASE = "https://lms.example.edu"


def test_redact_path_strips_ids_and_queries():
    assert bb.redact_path("/learn/api/public/v1/courses/_12345_1/gradebook/columns?limit=100&userId=alice") == (
        "/learn/api/public/v1/courses/{id}/gradebook/columns"
    )
    assert bb.redact_path("/learn/api/v1/users/alice.wong/courses/externalId:CS101") == (
        "/learn/api/v1/users/{id}/courses/{id}"
    )


def test_probe_prints_no_personal_values_names_marks_ids_or_cookies():
    secrets = [
        "Alice Wong",
        "alice.wong@example.edu",
        "COMP1011",
        "Midterm Exam",
        "92.5",
        "A-",
        "_98765_1",
        "_44444_1",
        "session_cookie_xyz",
        "Secret announcement text",
        "2026-12-01T09:00:00Z",
        "secret_token_value",
        "student2026",
    ]
    courses_payload = {
        "results": [
            {
                "id": "_44444_1",
                "userId": "alice.wong@example.edu",
                "courseId": "_98765_1",
                "displayName": "Alice Wong",
                "courseRoleId": "Student",
                "availability": {"available": "Yes"},
                "created": "2026-12-01T09:00:00Z",
            },
            {
                "id": "_44445_1",
                "courseId": "_98766_1",
                "title": "COMP1011",
            },
        ]
    }
    calendar_payload = {
        "results": [
            {
                "id": "_77777_1",
                "title": "Midterm Exam",
                "calendarId": "_98765_1",
                "start": "2026-12-01T09:00:00Z",
                "end": "2026-12-01T11:00:00Z",
            }
        ]
    }
    ann_payload = {
        "results": [
            {
                "id": "_88888_1",
                "title": "Secret announcement text",
                "body": "Hello Alice Wong, session_cookie_xyz",
                "creatorUserId": "prof.lee",
            }
        ]
    }
    grades_payload = {
        "results": [
            {
                "id": "_55555_1",
                "name": "Midterm Exam",
                "score": 92.5,
                "displayGrade": "A-",
                "student2026": "92.5",
                "alice.wong@example.edu": "A-",
                "_98765_1": {"score": 92.5},
            }
        ]
    }

    seen_urls: list[str] = []

    def fake_fetch(url: str) -> tuple[int, str]:
        seen_urls.append(url)
        if url.endswith("/public/v1/users/me/courses"):
            return 200, "while(1);" + json.dumps(courses_payload)
        if url.endswith("/public/v1/calendars/items"):
            return 200, json.dumps(calendar_payload)
        if url.endswith("/public/v1/announcements"):
            return 200, json.dumps(ann_payload)
        if url.endswith("/public/v1/courses/_98765_1/gradebook/columns"):
            return 200, json.dumps(grades_payload)
        if url.endswith("/learn/api/v1/courses/_98765_1/gradebook/columns"):
            return 403, json.dumps({"message": "Denied for Alice Wong secret_token_value"})
        return 401, json.dumps({"error": "Unauthorized session_cookie_xyz"})

    summaries = bb.probe_blackboard(fake_fetch, base_url=BASE, max_requests=10)
    report = bb.format_report(summaries)

    # Every personal value, name, mark, id, cookie, and dynamic key MUST be absent.
    for secret in secrets:
        assert secret not in report, f"Leaked: {secret!r}"
    # Hostname is not printed either.
    assert "lms.example.edu" not in report
    # Safe structural info IS present.
    assert "GET /learn/api/public/v1/users/me/courses | status=200 | rows=2 |" in report
    assert "courseId" in report
    assert "GET /learn/api/public/v1/courses/{id}/gradebook/columns | status=200 | rows=1 |" in report
    assert "{key}" in report  # dynamic unsafe keys replaced
    assert "GET /learn/api/v1/courses/{id}/gradebook/columns | status=403 | rows=0 | fields=-" in report
    # Probed both public/v1 and v1 paths
    assert any("/learn/api/public/v1/" in u for u in seen_urls)
    assert any("/learn/api/v1/" in u for u in seen_urls)


def test_probe_refuses_http_and_caps_requests():
    try:
        bb.probe_blackboard(lambda _u: (200, "[]"), base_url="http://lms.example.edu")
    except ValueError:
        pass
    else:
        raise AssertionError("http base_url must be refused")

    calls = []
    bb.probe_blackboard(lambda u: (calls.append(u) or (200, "[]")), base_url=BASE, max_requests=3)
    assert len(calls) == 3


def test_exception_does_not_leak_message_text():
    def boom(_url: str) -> tuple[int, str]:
        raise RuntimeError("Alice Wong cookie=abc123")

    summaries = bb.probe_blackboard(boom, base_url=BASE, max_requests=1)
    report = bb.format_report(summaries)
    assert "Alice Wong" not in report
    assert "abc123" not in report
    assert "RuntimeError" in report
