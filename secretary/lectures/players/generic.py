"""Generic recording page reader: `<track>` / `.vtt` captions and timestamped transcript lists."""
from __future__ import annotations

import re

from secretary.lectures.players.base import (
    BaseMediaHTMLParser,
    PlayerParseResult,
    extract_vtt_refs_from_html,
    parse_timestamp_seconds,
)
from secretary.lectures.transcript import LectureSegment, merge_repeated_segments

_ROW_TAGS = frozenset(("li", "tr", "div", "p"))
_LINE_WITH_TIME_RE = re.compile(
    r"^\s*[\[(]?\s*(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?\s*[\])]?"
    r"(?:\s*[-–—:|]\s*|\s+)(.+)$"
)
_SPEAKER_RE = re.compile(r"^([A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff .'\-_]{0,36}):\s+(.+)$")


class _GenericTranscriptParser(BaseMediaHTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.segments: list[LectureSegment] = []
        self.scroll_selector: str | None = None
        self._stack: list[dict | None] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        super().handle_starttag(tag, attrs)
        t = tag.lower()
        if self._skip:
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        cls = a.get("class", "").lower()
        elem_id = a.get("id", "")
        if self.scroll_selector is None and (
            "transcript" in cls or "caption-list" in cls or "transcript" in elem_id.lower()
        ):
            if elem_id and re.fullmatch(r"[A-Za-z0-9_\-]+", elem_id):
                self.scroll_selector = f"#{elem_id}"
            elif cls:
                first = cls.split()[0]
                if re.fullmatch(r"[A-Za-z0-9_\-]+", first):
                    self.scroll_selector = f".{first}"

        time_attr = a.get("data-timestamp") or a.get("data-time") or a.get("data-start") or ""
        if t in _ROW_TAGS and (time_attr or "transcript-line" in cls or "caption-line" in cls or "cue" in cls):
            self._stack.append({
                "tag": t,
                "time": parse_timestamp_seconds(time_attr) if time_attr else None,
                "speaker": a.get("data-speaker", "").strip() or None,
                "text": [],
            })
        else:
            self._stack.append(None)

    def handle_endtag(self, tag: str) -> None:
        super().handle_endtag(tag)
        if self._skip or not self._stack:
            return
        entry = self._stack.pop()
        if entry is None:
            return
        raw_text = " ".join(" ".join(entry["text"]).split()).strip()
        if not raw_text:
            return
        ts = entry["time"]
        speaker = entry["speaker"]
        body = raw_text
        if ts is None:
            m = _LINE_WITH_TIME_RE.match(raw_text)
            if not m:
                return
            ts = parse_timestamp_seconds(raw_text)
            body = m.group(5).strip()
        else:
            # Remove leading duplicate clock stamp from text if present
            m = _LINE_WITH_TIME_RE.match(raw_text)
            if m and m.group(5).strip():
                body = m.group(5).strip()
        if not speaker:
            sm = _SPEAKER_RE.match(body)
            if sm and not sm.group(1).strip().isdigit():
                speaker = sm.group(1).strip()
                body = sm.group(2).strip()
        if body:
            self.segments.append(LectureSegment(start=ts, end=None, text=body, speaker=speaker))

    def handle_data(self, data: str) -> None:
        super().handle_data(data)
        if self._skip or not data:
            return
        for entry in self._stack:
            if entry is not None:
                entry["text"].append(data)


def parse_generic_page(url: str, html: str) -> PlayerParseResult:  # noqa: ARG001
    """Parse any recording page for `<track>`/`.vtt` captions and generic timestamped lines."""
    parser = _GenericTranscriptParser()
    parser.feed(html or "")
    parser.close()
    tracks = tuple(extract_vtt_refs_from_html(html or ""))
    return PlayerParseResult(
        player="generic",
        segments=tuple(merge_repeated_segments(parser.segments)),
        tracks=tracks,
        duration_s=parser.duration_s,
        has_more=parser.has_more,
        scroll_selector=parser.scroll_selector,
        buttons=tuple(parser.buttons),
    )
