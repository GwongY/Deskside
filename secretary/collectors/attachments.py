"""Local-only attachment text extraction for PDF, DOCX, and ICS files.

All parsing runs strictly locally on this PC:
- PDF via PyMuPDF (`pymupdf`), with page/byte bounds and hidden-text-layer detection
- DOCX via stdlib `zipfile` + `xml.etree.ElementTree`, with zip-bomb uncompressed cap
- ICS via RFC 5545 line unfolding and VEVENT property extraction
"""
from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass, field
from email.message import EmailMessage
import xml.etree.ElementTree as ET

import pymupdf

MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
MAX_PDF_PAGES = 30
MAX_DOCX_XML_BYTES = 2 * 1024 * 1024
MAX_TEXT_CHARS = 12_000

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@dataclass(frozen=True)
class ParsedAttachment:
    filename: str
    content_type: str
    text: str
    hidden_text_detected: bool = False
    hidden_fragments: list[str] = field(default_factory=list)


def _is_white_color(color_val: object) -> bool:
    if isinstance(color_val, int):
        r = (color_val >> 16) & 0xFF
        g = (color_val >> 8) & 0xFF
        b = color_val & 0xFF
        return r >= 245 and g >= 245 and b >= 245
    return False


def parse_pdf_bytes(data: bytes, *, filename: str = "attachment.pdf",
                    max_bytes: int = MAX_ATTACHMENT_BYTES,
                    max_pages: int = MAX_PDF_PAGES) -> ParsedAttachment:
    """Extract text from PDF bytes locally via PyMuPDF and flag hidden text layers."""
    if not data or len(data) > max_bytes:
        return ParsedAttachment(filename=filename, content_type="application/pdf", text="")

    doc = pymupdf.open(stream=data, filetype="pdf")
    visible_lines: list[str] = []
    hidden_fragments: list[str] = []
    try:
        for page_idx in range(min(len(doc), max_pages)):
            page = doc[page_idx]
            text_dict = page.get_text("dict")
            for block in text_dict.get("blocks", []):
                if block.get("type", 0) != 0:
                    continue
                for line in block.get("lines", []):
                    line_parts: list[str] = []
                    for span in line.get("spans", []):
                        txt = str(span.get("text", "")).strip()
                        if not txt:
                            continue
                        size = float(span.get("size", 10.0) or 0.0)
                        color = span.get("color", 0)
                        flags = int(span.get("flags", 0) or 0)
                        is_hidden = size < 1.5 or _is_white_color(color) or bool(flags & 32)
                        if is_hidden:
                            hidden_fragments.append(txt)
                        else:
                            line_parts.append(txt)
                    if line_parts:
                        visible_lines.append(" ".join(line_parts))
    finally:
        doc.close()

    text = "\n".join(visible_lines).strip()[:MAX_TEXT_CHARS]
    return ParsedAttachment(
        filename=filename,
        content_type="application/pdf",
        text=text,
        hidden_text_detected=bool(hidden_fragments),
        hidden_fragments=hidden_fragments[:20],
    )


def parse_docx_bytes(data: bytes, *, filename: str = "attachment.docx",
                     max_bytes: int = MAX_ATTACHMENT_BYTES,
                     max_xml_bytes: int = MAX_DOCX_XML_BYTES) -> ParsedAttachment:
    """Extract paragraph text from a DOCX archive with zip-bomb bounds."""
    if not data or len(data) > max_bytes:
        return ParsedAttachment(
            filename=filename,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            text="",
        )
    paragraphs: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        if "word/document.xml" not in zf.namelist():
            return ParsedAttachment(
                filename=filename,
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                text="",
            )
        info = zf.getinfo("word/document.xml")
        if info.file_size > max_xml_bytes:
            raise ValueError("DOCX word/document.xml exceeds size cap")
        xml_bytes = zf.read("word/document.xml")[: max_xml_bytes + 1]
        if len(xml_bytes) > max_xml_bytes:
            raise ValueError("DOCX word/document.xml exceeds size cap")

    root = ET.fromstring(xml_bytes)
    for p_el in root.iter(f"{_W_NS}p"):
        runs = [t_el.text for t_el in p_el.iter(f"{_W_NS}t") if t_el.text]
        line = "".join(runs).strip()
        if line:
            paragraphs.append(line)

    return ParsedAttachment(
        filename=filename,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        text="\n".join(paragraphs)[:MAX_TEXT_CHARS],
    )


def _unfold_ics(raw_text: str) -> list[str]:
    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    unfolded: list[str] = []
    for line in lines:
        if line.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    return unfolded


def parse_ics_bytes(data: bytes, *, filename: str = "invite.ics",
                    max_bytes: int = MAX_ATTACHMENT_BYTES) -> ParsedAttachment:
    """Extract structured VEVENT/VTODO summaries, dates, locations, and descriptions from .ics."""
    if not data or len(data) > max_bytes:
        return ParsedAttachment(filename=filename, content_type="text/calendar", text="")
    raw = data.decode("utf-8", errors="replace")
    events: list[dict[str, str]] = []
    current: dict[str, str] | None = None

    for line in _unfold_ics(raw):
        stripped = line.strip()
        if stripped in ("BEGIN:VEVENT", "BEGIN:VTODO"):
            current = {}
            continue
        if stripped in ("END:VEVENT", "END:VTODO"):
            if current:
                events.append(current)
            current = None
            continue
        if current is None or ":" not in line:
            continue
        key_part, val = line.split(":", 1)
        prop = key_part.split(";", 1)[0].strip().upper()
        if prop in ("SUMMARY", "DTSTART", "DTEND", "DUE", "LOCATION", "DESCRIPTION"):
            cleaned_val = val.replace("\\n", "\n").replace("\\,", ",").replace("\\;", ";").strip()
            if cleaned_val:
                current[prop] = cleaned_val

    blocks: list[str] = []
    for ev in events:
        parts = []
        for field_name in ("SUMMARY", "DTSTART", "DTEND", "DUE", "LOCATION", "DESCRIPTION"):
            if field_name in ev:
                parts.append(f"{field_name}: {ev[field_name]}")
        if parts:
            blocks.append("\n".join(parts))

    return ParsedAttachment(
        filename=filename,
        content_type="text/calendar",
        text="\n\n".join(blocks)[:MAX_TEXT_CHARS],
    )


def extract_attachments_from_email(msg: EmailMessage) -> list[ParsedAttachment]:
    """Extract PDF, DOCX, and ICS attachments from an EmailMessage locally."""
    results: list[ParsedAttachment] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = (part.get_content_type() or "").lower()
        filename = str(part.get_filename() or "").strip()
        disp = (part.get_content_disposition() or "").lower()
        lower_name = filename.lower()

        is_pdf = ctype == "application/pdf" or lower_name.endswith(".pdf")
        is_docx = (
            ctype == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            or lower_name.endswith(".docx")
        )
        is_ics = ctype == "text/calendar" or lower_name.endswith(".ics")

        if not (is_pdf or is_docx or is_ics):
            continue
        if disp != "attachment" and not filename and not is_ics:
            continue

        payload = part.get_payload(decode=True)
        if not isinstance(payload, (bytes, bytearray)):
            continue
        raw_bytes = bytes(payload)
        try:
            if is_pdf:
                parsed = parse_pdf_bytes(raw_bytes, filename=filename or "attachment.pdf")
            elif is_docx:
                parsed = parse_docx_bytes(raw_bytes, filename=filename or "attachment.docx")
            else:
                parsed = parse_ics_bytes(raw_bytes, filename=filename or "invite.ics")
        except Exception:
            continue
        if parsed.text or parsed.hidden_text_detected:
            results.append(parsed)
    return results
