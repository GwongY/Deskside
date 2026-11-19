"""T2 Action handlers: calendar ICS export and email draft generator."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from secretary.safety.tiers import assert_tier_allowed


def generate_ics_export(
    *,
    title: str,
    start_dt: datetime,
    end_dt: datetime | None = None,
    description: str = "",
    url: str | None = None,
) -> str:
    """Generate an RFC 5545 iCalendar (.ics) string for an action item or deadline."""
    uid = str(uuid.uuid4())
    now_utc = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    start_str = start_dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    end_str = (
        end_dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if end_dt
        else start_str
    )

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Campus Secretary Agent//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{now_utc}",
        f"DTSTART:{start_str}",
        f"DTEND:{end_str}",
        f"SUMMARY:{title}",
    ]

    if description:
        clean_desc = description.replace("\n", "\\n")
        lines.append(f"DESCRIPTION:{clean_desc}")
    if url:
        lines.append(f"URL:{url}")

    lines.extend([
        "STATUS:CONFIRMED",
        "END:VEVENT",
        "END:VCALENDAR",
    ])

    return "\r\n".join(lines) + "\r\n"


def generate_draft_email(
    *,
    recipient: str,
    subject: str,
    body_bullet_points: list[str],
    sender_name: str,
) -> dict[str, str]:
    """Generate an email draft ready for human approval and manual sending."""
    bullets = "\n".join(f"- {point}" for point in body_bullet_points)
    body = (
        f"Dear Organising Team,\n\n"
        f"I am writing to submit our application/inquiry regarding {subject}.\n\n"
        f"Key details:\n{bullets}\n\n"
        f"Best regards,\n{sender_name}\n"
    )

    return {
        "recipient": recipient,
        "subject": subject,
        "body": body,
    }


def execute_approved_action(action: dict[str, Any], *, approved: bool = False) -> dict[str, Any]:
    """Execute a T2 action once human approval has been verified."""
    assert_tier_allowed("T2", approved=approved)
    return {
        "status": "ok",
        "action_id": action.get("id"),
        "kind": action.get("kind"),
    }
