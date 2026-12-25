"""Panopto recording page add-on: reads event/transcript rows and `<track>` captions."""
from __future__ import annotations

from secretary.lectures.hosts import url_host_and_path
from secretary.lectures.players.base import (
    BaseMediaHTMLParser,
    PlayerParseResult,
    extract_vtt_refs_from_html,
    parse_timestamp_seconds,
)
from secretary.lectures.transcript import LectureSegment, merge_repeated_segments


def matches_panopto(url: str, html: str) -> bool:
    host, _ = url_host_and_path(url)
    if host and ("panopto.com" in host or "panopto.eu" in host or "panopto.com.au" in host or "panopto.co.uk" in host):
        return True
    low = (html or "").lower()
    return ("index-event-row" in low or "transcripttabpane" in low or "event-tab-list" in low)


class _PanoptoParser(BaseMediaHTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.segments: list[LectureSegment] = []
        self._row: dict | None = None
        self._row_depth = 0
        self._capture: str | None = None  # "time" | "text" | "speaker"
        self._capture_depth = 0
        self.scroll_selector: str | None = None

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        super().handle_starttag(tag, attrs)
        if self._skip:
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        cls = a.get("class", "").lower()
        elem_id = a.get("id", "").lower()

        if self.scroll_selector is None and (elem_id == "transcripttabpane" or "event-tab-scroll-pane" in cls):
            self.scroll_selector = f"#{a.get('id')}" if elem_id == "transcripttabpane" else ".event-tab-scroll-pane"

        if self._row is None and ("index-event-row" in cls or "event-row" in cls or "transcript-event" in cls):
            ts_attr = a.get("data-time") or a.get("data-timestamp") or ""
            self._row = {
                "time": parse_timestamp_seconds(ts_attr) if ts_attr else None,
                "text": [],
                "speaker": [],
            }
            self._row_depth = 1
            return

        if self._row is not None:
            self._row_depth += 1
            if self._capture is None:
                if "event-time" in cls or "index-event-time" in cls:
                    self._capture = "time"
                    self._capture_depth = 1
                elif "event-text" in cls or "index-event-text" in cls:
                    self._capture = "text"
                    self._capture_depth = 1
                elif "event-speaker" in cls:
                    self._capture = "speaker"
                    self._capture_depth = 1
            else:
                self._capture_depth += 1

    def handle_endtag(self, tag: str) -> None:
        super().handle_endtag(tag)
        if self._skip or self._row is None:
            return
        if self._capture is not None:
            self._capture_depth -= 1
            if self._capture_depth <= 0:
                self._capture = None
        self._row_depth -= 1
        if self._row_depth <= 0:
            text = " ".join(" ".join(self._row["text"]).split()).strip()
            speaker = " ".join(" ".join(self._row["speaker"]).split()).strip() or None
            if text:
                self.segments.append(
                    LectureSegment(start=self._row["time"], end=None, text=text, speaker=speaker)
                )
            self._row = None

    def handle_data(self, data: str) -> None:
        super().handle_data(data)
        if self._skip or self._row is None or not data:
            return
        if self._capture == "time":
            ts = parse_timestamp_seconds(data)
            if ts is not None:
                self._row["time"] = ts
        elif self._capture == "text":
            self._row["text"].append(data)
        elif self._capture == "speaker":
            self._row["speaker"].append(data)


def parse_panopto_page(url: str, html: str) -> PlayerParseResult:  # noqa: ARG001
    """Parse a Panopto viewer page's transcript event rows and caption tracks."""
    parser = _PanoptoParser()
    parser.feed(html or "")
    parser.close()
    return PlayerParseResult(
        player="panopto",
        segments=tuple(merge_repeated_segments(parser.segments)),
        tracks=tuple(extract_vtt_refs_from_html(html or "")),
        duration_s=parser.duration_s,
        has_more=parser.has_more,
        scroll_selector=parser.scroll_selector or "#transcriptTabPane",
        buttons=tuple(parser.buttons),
    )
