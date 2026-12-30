"""Local screenshot scam check: read text from an image in memory, then run scam_check.

Zero cloud calls, zero disk writes: uploaded PNG/JPEG/BMP/WEBP bytes stay in memory only,
are decoded via PyMuPDF (fitz) into BGRA pixels, read locally via Windows.Media.Ocr
(English + HK Traditional Chinese) or an optional loopback-only OCR server, and passed
directly to `scam_check.check_pasted_text` (which also catches .bat/.exe/.apk filenames
and links deterministically).
"""
from __future__ import annotations

import base64
from typing import Any

from secretary.llm.client import JsonLLM, complete_image_ocr
from secretary.pipeline import scam_check
from secretary.pipeline.scam_check import ScamCheckResult

MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB

_MAGIC = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/bmp": (b"BM",),
    "image/webp": (b"RIFF",),
}


class ScreenshotError(ValueError):
    """Raised when an uploaded screenshot is invalid, too large, or unreadable."""


def decode_base64_image(image_b64: str, mime: str = "image/png") -> bytes:
    """Decode base64 image payload (stripping optional data-URI prefix) and verify magic bytes."""
    s = (image_b64 or "").strip()
    if s.startswith("data:") and "," in s:
        s = s.split(",", 1)[1].strip()
    try:
        raw = base64.b64decode(s, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ScreenshotError("Invalid screenshot image data.") from exc
    if not raw:
        raise ScreenshotError("Screenshot image is empty.")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ScreenshotError("Screenshot is larger than 10 MB.")
    allowed_magics = _MAGIC.get(mime) or tuple(m for vals in _MAGIC.values() for m in vals)
    if not any(raw.startswith(sig) for sig in allowed_magics):
        raise ScreenshotError("Unsupported or corrupted image file. Use PNG, JPEG, WEBP, or BMP.")
    return raw


def decode_image_to_bgra(raw: bytes) -> tuple[int, int, bytes]:
    """Decode PNG/JPEG/BMP/WEBP bytes in memory into (width, height, top-down BGRA bytes)."""
    import fitz  # noqa: PLC0415

    try:
        pix = fitz.Pixmap(raw)
        if pix.n != 4 or pix.colorspace is None or pix.colorspace.n != 3:
            pix = fitz.Pixmap(fitz.csRGB, pix)
        if not pix.alpha:
            pix = fitz.Pixmap(pix, 1)  # add opaque alpha channel -> RGBA
        w, h = int(pix.width), int(pix.height)
        rgba = pix.samples
    except Exception as exc:  # noqa: BLE001
        raise ScreenshotError("Could not decode that screenshot image.") from exc

    # Convert RGBA -> BGRA in memory for Windows.Media.Ocr (SoftwareBitmap BGRA8)
    bgra = bytearray(rgba)
    bgra[0::4], bgra[2::4] = rgba[2::4], rgba[0::4]
    return w, h, bytes(bgra)


def extract_text_from_image(
    raw: bytes,
    *,
    mime: str = "image/png",
    ocr_base_url: str = "",
    reader: Any = None,
) -> str:
    """Read visible text from screenshot bytes locally (never leaves this PC, never saved)."""
    base = (ocr_base_url or "").strip().rstrip("/")
    if base:
        b64 = base64.b64encode(raw).decode("ascii")
        prompt = (
            "Transcribe ALL visible text in this screenshot verbatim, including sender names, "
            "URLs, links, and any attached file names and extensions (such as .bat, .exe, .pdf, .apk)."
        )
        return (complete_image_ocr(base, b64, mime, prompt) or "").strip()

    w, h, bgra = decode_image_to_bgra(raw)
    if reader is None:
        from secretary.collectors.desktop.screen_read import ScreenReader  # noqa: PLC0415

        reader = ScreenReader()
    if not getattr(reader, "available", True):
        return ""
    pieces = reader.read(w, h, bgra)
    return "\n".join(p.text for p in pieces if getattr(p, "text", "").strip()).strip()


def check_screenshot(
    llm: JsonLLM | None,
    raw: bytes,
    *,
    mime: str = "image/png",
    ocr_base_url: str = "",
    reader: Any = None,
) -> tuple[ScamCheckResult, str]:
    """Extract text from a screenshot locally and run the scam check (including .bat/file catches)."""
    text = extract_text_from_image(raw, mime=mime, ocr_base_url=ocr_base_url, reader=reader)
    if not text:
        raise ScreenshotError(
            "Could not read any text from that screenshot. Try a clearer crop or paste the text directly."
        )
    result = scam_check.check_pasted_text(llm, text)
    return result, text
