"""A2 of docs/LOYAL_UPGRADES_SPEC.md: the security page for university IT holds no personal data."""
from __future__ import annotations

from datetime import datetime, timezone

from secretary.config import Settings
from secretary.it_sheet import build_it_sheet, render_html, render_markdown
from secretary.store.db import connect

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


def test_it_sheet_sections_and_no_personal_data(tmp_path):
    settings = Settings(_env_file=None, db_path=tmp_path / "data" / "s.db", offline_mode=True,
                        gmail_address="student@example.com", gmail_app_password="abcd efgh ijkl mnop")
    conn = connect(settings.db_path)
    try:
        sheet = build_it_sheet(conn, settings, now=NOW)
    finally:
        conn.close()
    md = render_markdown(sheet)
    for heading in ("What it connects to", "Ports it opens", "What it stores", "What it can never do",
                    "How a student removes it", "Models", "How to verify"):
        assert heading in md
    assert "Offline mode is on" in md
    assert "127.0.0.1:8765" in md
    for private in ("student@example.com", "abcd efgh", str(tmp_path)):
        assert private not in md
    page = render_html(sheet)
    assert "<script" not in page and "http://" not in page.split("<pre>")[0]
