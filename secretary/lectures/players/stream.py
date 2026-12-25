"""Microsoft Stream / SharePoint recording page add-on."""
from __future__ import annotations

from secretary.lectures.hosts import url_host_and_path
from secretary.lectures.players.base import (
    BaseMediaHTMLParser,
    PlayerParseResult,
    extract_vtt_refs_from_html,
    parse_timestamp_seconds,
)
from secretary.lectures.transcript import LectureSegment, merge_repeated_segments


def matches_stream(url: str, html: str) -> bool:
    host, _ = url_host_and_path(url)
    if host and ("microsoftstream.com" in host or host == "sharepoint.com" or host.endswith(".sharepoint.com")):
        return True
    low = (html or "").lower()
    return ('data-automationid="transcript' in low or "ms-transcript" in low or "stream-transcript" in low)


class _StreamParser(BaseMediaHTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.segments: list[LectureSegment] = []
        self._item: dict | None = None
        self._item_depth = 0
        self._capture: str | None = None
        self._capture_depth = 0
        self.scroll_selector: str | None = None

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        super().handle_starttag(tag, attrs)
        if self._skip:
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        cls = a.get("class", "").lower()
        auto_id = a.get("data-automationid", "").lower()

        if self.scroll_selector is None and (auto_id == "transcript-list" or "ms-transcript-list" in cls or "stream-transcript" in cls):
            self.scroll_selector = f"[data-automationid='{a.get('data-automationid')}']" if auto_id == "transcript-list" else ".ms-transcript-list"

        if self._item is None and (
            auto_id == "transcript-entry"
            or "ms-transcript-item" in cls
            or "transcript-entry" in cls
            or "entrytext" in cls
        ):
            ts_attr = a.get("data-timestamp") or a.get("data-start") or ""
            self._item = {
                "time": parse_timestamp_seconds(ts_attr) if ts_attr else None,
                "speaker": a.get("data-speaker", "").strip() or None,
                "text": [],
            }
            self._item_depth = 1
            return

        if self._item is not None:
            self._item_depth += 1
            if self._capture is None:
                if "timestamp" in cls or "entrytimestamp" in cls or auto_id == "transcript-timestamp":
                    self._capture = "time"
                    self._capture_depth = 1
                elif "speaker" in cls or "entryspeaker" in cls or auto_id == "transcript-speaker":
                    self._capture = "speaker"
                    self._capture_depth = 1
                elif "entrytext" in cls or "utterance" in cls or auto_id == "transcript-text":
                    self._capture = "text"
                    self._capture_depth = 1
            else:
                self._capture_depth += 1

    def handle_endtag(self, tag: str) -> None:
        super().handle_endtag(tag)
        if self._skip or self._item is None:
            return
        if self._capture is not None:
            self._capture_depth -= 1
            if self._capture_depth <= 0:
                self._capture = None
        self._item_depth -= 1
        if self._item_depth <= 0:
            text = " ".join(" ".join(self._item["text"]).split()).strip()
            if text:
                self.segments.append(
                    LectureSegment(start=self._item["time"], end=None, text=text, speaker=self._item["speaker"])
                )
            self._item = None

    def handle_data(self, data: str) -> None:
        super().handle_data(data)
        if self._skip or self._item is None or not data:
            return
        if self._capture == "time":
            ts = parse_timestamp_seconds(data)
            if ts is not None:
                self._item["time"] = ts
        elif self._capture == "speaker":
            sp = " ".join(data.split()).strip()
            if sp:
                self._item["speaker"] = sp
        elif self._capture == "text":
            self._item["text"].append(data)


def parse_stream_page(url: str, html: str) -> PlayerParseResult:  # noqa: ARG001
    """Parse a Microsoft Stream / SharePoint transcript panel and caption tracks."""
    parser = _StreamParser()
    parser.feed(html or "")
    parser.close()
    return PlayerParseResult(
        player="stream",
        segments=tuple(merge_repeated_segments(parser.segments)),
        tracks=tuple(extract_vtt_refs_from_html(html or "")),
        duration_s=parser.duration_s,
        has_more=parser.has_more,
        scroll_selector=parser.scroll_selector or ".ms-transcript-list",
        buttons=tuple(parser.buttons),
    )
