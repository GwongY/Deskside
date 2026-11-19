"""Gmail collector for forwarded Outlook messages."""
from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
from datetime import datetime, timezone
from typing import Callable
from dateutil import parser as dt_parser

from secretary.collectors.base import FetchedPage


def _clean_html_text(html: str) -> str:
    """Strip basic HTML tags and normalize whitespace."""
    text = re.sub(r"<style[\s\S]*?</style>", "", html, flags=re.IGNORECASE)
    text = re.sub(r"<script[\s\S]*?</script>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</p>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _decode_body_data(data_str: str) -> str:
    """Decode base64 or urlsafe-base64 email body text."""
    try:
        padded = data_str + "=" * ((4 - len(data_str) % 4) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        return raw.decode("utf-8", errors="replace")
    except Exception:
        return ""


def _extract_body_text(payload: dict, snippet: str = "") -> str:
    """Find text/plain or text/html part from Gmail payload."""
    parts = payload.get("parts")
    if not parts:
        body_data = payload.get("body", {}).get("data", "")
        if body_data:
            text = _decode_body_data(body_data)
            mime = payload.get("mimeType", "")
            return _clean_html_text(text) if "html" in mime else text
        return snippet

    # Look for plain text first
    for part in parts:
        if part.get("mimeType") == "text/plain":
            body_data = part.get("body", {}).get("data", "")
            if body_data:
                return _decode_body_data(body_data)

    # Fallback to HTML part
    for part in parts:
        if part.get("mimeType") == "text/html":
            body_data = part.get("body", {}).get("data", "")
            if body_data:
                return _clean_html_text(_decode_body_data(body_data))

    # Recurse into nested parts
    for part in parts:
        nested = _extract_body_text(part, snippet="")
        if nested:
            return nested

    return snippet


def parse_gmail_message_dict(msg: dict, *, now: datetime) -> FetchedPage:
    """Convert a Gmail REST API message dictionary to a FetchedPage."""
    msg_id = msg.get("id", "unknown")
    payload = msg.get("payload", {})
    headers = {
        h.get("name", "").lower(): h.get("value", "")
        for h in payload.get("headers", [])
        if "name" in h
    }

    subject = headers.get("subject") or "No Subject"
    sender = headers.get("from") or "Unknown"
    date_str = headers.get("date")

    received = now
    if date_str:
        try:
            dt = dt_parser.parse(date_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=now.tzinfo or timezone.utc)
            received = dt
        except Exception:
            received = now

    snippet = msg.get("snippet", "")
    body_text = _extract_body_text(payload, snippet=snippet)

    return FetchedPage(
        kind="outlook",
        source_name=f"outlook:{sender}",
        external_id=f"email_{msg_id}",
        title=subject,
        body_text=body_text,
        url=None,
        received=received,
    )


def _default_cli_runner(cmd: list[str]) -> list[dict]:
    cli = shutil.which("gmail")
    if not cli:
        raise FileNotFoundError("Gmail CLI ('gmail') not found in PATH")
    full_cmd = [cli] + cmd
    res = subprocess.run(full_cmd, capture_output=True, text=True, check=True)
    out = res.stdout.strip()
    return json.loads(out) if out else []


def collect_gmail_messages(
    query: str = "polyu",
    max_results: int = 15,
    *,
    now: datetime,
    runner: Callable[[list[str]], list[dict]] | None = None,
) -> list[FetchedPage]:
    """Collect recent messages using the Gmail CLI."""
    run_func = runner or _default_cli_runner
    cmd = ["readonly", "read", query, "--max", str(max_results), "--json"]
    items = run_func(cmd)
    return [parse_gmail_message_dict(item, now=now) for item in items]
