"""Offline tests for read-only WhatsApp Web collector, screenshot scam check, and .bat malware detection."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone

import fitz
import pytest

from secretary.collectors.cdp import SessionExpired
from secretary.collectors.portal.whatsapp_web import (
    chat_rows,
    is_whatsapp_signed_out,
    parse_chat_pane,
)
from secretary.collectors.sites import detect_kind, new_site, school_portals
from secretary.pipeline import collect as collect_mod
from secretary.pipeline import scam_check, scam_image
from secretary.safety.message_facts import collect_facts

NOW = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)


def _tiny_png_bytes() -> bytes:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 80, 40), False)
    pix.clear_with(255)
    return pix.tobytes("png")


@dataclass(frozen=True)
class _Piece:
    text: str


class _FakeReader:
    available = True

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    def read(self, width: int, height: int, bgra: bytes) -> list[_Piece]:
        assert width == 80 and height == 40 and len(bgra) == width * height * 4
        return [_Piece(t) for t in self._lines]


# ---- 1. .bat / risky executable detection in text, auto-read, and offline mode


@pytest.mark.parametrize(
    "msg,expected_file",
    [
        ("Hi, please run invoice_2026.bat to confirm your parcel", "invoice_2026.bat"),
        ("唔該開呢個檔案 receipt.pdf.bat 睇下", "receipt.pdf.bat"),
        ("Send you the update: 賬單.bat (4 KB)", "賬單.bat"),
        ("Install delivery_track.apk now", "delivery_track.apk"),
        ("Open Statement_Dec.cmd", "Statement_Dec.cmd"),
    ],
)
def test_bat_and_risky_files_caught_in_text_and_offline_scam_check(msg: str, expected_file: str) -> None:
    facts = collect_facts(body=msg)
    assert facts.has_program_attachment is True
    assert any(a.name.casefold() == expected_file.casefold() for a in facts.attachments)

    # Caught deterministically even when the local LLM is turned off
    res = scam_check.check_pasted_text(None, msg)
    assert res.status == "checked"
    assert res.verdict == "scam"
    assert res.wants == "open a file"
    assert "program_attachment" in res.raised_by
    assert expected_file.casefold() in res.quote.casefold()


def test_normal_urls_and_pdfs_do_not_false_positive_as_program_attachment() -> None:
    msg = "See https://www.cyberport.hk/index.html or open syllabus.pdf before Friday."
    facts = collect_facts(body=msg)
    assert facts.has_program_attachment is False


# ---- 2. WhatsApp Web site kind, QR sign-out, chat parsing, .bat catch, OTP masking


def test_whatsapp_site_kind_preset_and_registry() -> None:
    assert detect_kind("https://web.whatsapp.com/") == "whatsapp"
    s = new_site(name="WhatsApp", start_url="https://web.whatsapp.com/")
    assert s.kind == "whatsapp"
    assert any(p["kind"] == "whatsapp" for p in school_portals())
    assert "whatsapp" in collect_mod.site_registry().supported_kinds()
    assert "whatsapp" in collect_mod.MAIL_KINDS


def test_whatsapp_qr_screen_detected_as_signed_out() -> None:
    qr_html = '<div data-ref="abc123">Log in to WhatsApp. Scan the QR code.</div>'
    assert is_whatsapp_signed_out(qr_html) is True
    signed_in_html = '<div id="pane-side"><div role="listitem"><span title="Family">Family</span></div></div>'
    assert is_whatsapp_signed_out(signed_in_html) is False


def test_whatsapp_chat_rows_and_bat_attachment_caught_on_auto_read() -> None:
    sidebar = """
    <div id="pane-side">
      <div role="listitem">
        <span dir="auto" title="+852 9123 4567">+852 9123 4567</span>
        <span aria-label="1 unread message">1</span>
        <span>SF_Express_Invoice.bat</span>
      </div>
      <div role="listitem">
        <span dir="auto" title="Family">Family</span>
        <span>Dinner Friday 7pm</span>
      </div>
    </div>
    """
    rows = chat_rows(sidebar)
    assert [r["title"] for r in rows] == ["+852 9123 4567", "Family"]
    assert rows[0]["unread"] is True

    pane_html = """
    <div class="message-in" data-pre-plain-text="[14:22, 30/12/2026] +852 9123 4567: ">
      <span>你的順豐快遞未完成，請打開附件確認</span>
      <div data-testid="document-thumb" title="SF_Express_Invoice.bat">
        <span>SF_Express_Invoice.bat</span><span>BAT · 4 KB</span>
      </div>
    </div>
    <div class="message-in" data-pre-plain-text="[14:23, 30/12/2026] Bank: ">
      <span>Your one-time verification code is 849201. Do not share.</span>
    </div>
    """
    fp = parse_chat_pane(pane_html, chat_title="+852 9123 4567", url="https://web.whatsapp.com/", now=NOW)
    assert fp is not None
    assert fp.kind == "whatsapp"
    assert fp.source_name == "whatsapp:+852 9123 4567"
    assert any(a["name"] == "SF_Express_Invoice.bat" for a in fp.meta["attachments"])
    # OTP/verification code must be redacted before entering SQLite
    assert "849201" not in fp.body_text

    # Passing the auto-read WhatsApp FetchedPage into scam_check catches the .bat file
    res = scam_check.check_message(None, sender=fp.source_name, subject=fp.title, body=fp.body_text, meta=fp.meta)
    assert res.verdict == "scam"
    assert res.wants == "open a file"
    assert "program_attachment" in res.raised_by


# ---- 3. Screenshot scam check (local in-memory OCR + .bat catch + FastAPI route)


def test_screenshot_scam_check_catches_whatsapp_bat_file() -> None:
    png = _tiny_png_bytes()
    reader = _FakeReader([
        "+852 6000 1234",
        "請打開確認訂單",
        "Order_Confirm.pdf.bat",
        "BAT · 6 KB",
    ])
    res, text = scam_image.check_screenshot(None, png, mime="image/png", reader=reader)
    assert "Order_Confirm.pdf.bat" in text
    assert res.status == "checked"
    assert res.verdict == "scam"
    assert res.wants == "open a file"
    assert "program_attachment" in res.raised_by


def test_screenshot_rejects_invalid_bytes() -> None:
    bad = base64.b64encode(b"not a real image").decode("ascii")
    with pytest.raises(scam_image.ScreenshotError):
        scam_image.decode_base64_image(bad, "image/png")


def test_api_scam_check_image_endpoint(tmp_path, monkeypatch) -> None:
    from fastapi.testclient import TestClient
    from secretary.config import Settings
    from secretary.dashboard.app import create_dashboard_app

    png = _tiny_png_bytes()
    b64 = "data:image/png;base64," + base64.b64encode(png).decode("ascii")

    def _fake_extract(raw: bytes, **kwargs) -> str:
        assert raw.startswith(b"\x89PNG")
        return "WhatsApp from Unknown: 請下載並打開 invoice.bat"

    monkeypatch.setattr(scam_image, "extract_text_from_image", _fake_extract)
    db_path = tmp_path / "test.db"
    settings = Settings(_env_file=None, db_path=db_path)
    client = TestClient(create_dashboard_app(db_path, settings=settings))
    r = client.post(
        "/api/scam-check-image",
        json={"image_b64": b64, "mime": "image/png", "lang": "en"},
        headers={"X-Secretary-Request": "1"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["verdict"] == "scam"
    assert "program_attachment" in data["raised_by"]
    assert "invoice.bat" in data["extracted_text"]
