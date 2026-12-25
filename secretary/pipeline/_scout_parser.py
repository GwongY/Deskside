"""Isolated subprocess parser for untrusted HTML, PDF, and plain-text payloads in /scout."""
from __future__ import annotations

import re
import sys
from html.parser import HTMLParser

from secretary.collectors.attachments import parse_pdf_bytes
from secretary.safety.untrusted import strip_hidden_content


class _HTMLTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() in ("script", "style", "noscript"):
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style", "noscript") and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            s = data.strip()
            if s:
                self.chunks.append(s)


def parse_payload(raw_bytes: bytes, content_type: str, max_chars: int = 8000) -> str:
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype == "application/pdf":
        parsed = parse_pdf_bytes(raw_bytes, filename="scout.pdf", max_bytes=len(raw_bytes))  # live_scout set the limit
        out = parsed.text
        if parsed.hidden_text_detected and parsed.hidden_fragments:
            hidden_blob = " ".join(parsed.hidden_fragments)[:500]
            # first, so that a long document cannot push the warning sign past the length limit
            out = f"[Attachment Hidden Text: scout.pdf]\n{hidden_blob}\n{out}".strip()
        return out[:max_chars]

    raw_text = raw_bytes.decode("utf-8", errors="replace")
    cleaned, _fragments, _hits = strip_hidden_content(raw_text)
    if ctype == "text/html":
        parser = _HTMLTextParser()
        parser.feed(cleaned)
        return re.sub(r"\s+", " ", " ".join(parser.chunks)).strip()[:max_chars]
    if ctype == "text/plain":
        return cleaned[:max_chars]
    raise ValueError(f"unsupported content-type: {ctype or 'unknown'}")


def main(argv: list[str]) -> int:
    ctype = argv[1] if len(argv) > 1 else "text/plain"
    max_chars = int(argv[2]) if len(argv) > 2 else 8000
    raw = sys.stdin.buffer.read()
    text = parse_payload(raw, ctype, max_chars=max_chars)
    sys.stdout.buffer.write(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
