"""Shared types, safe-control policy, duration parsing, and coverage checks for recording players.

Only read what the page shows the student. Never get around a download block, and never download
the video file. Pressing Play, Captions, Transcript, or scrolling is allowed; Edit, Delete, Share,
Comment, and Download video are strictly forbidden.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Literal

from secretary.lectures.transcript import LectureSegment
from secretary.transcribe import stamp

PlayerKind = Literal["generic", "panopto", "stream", "zoom"]

NO_TRANSCRIPT_MESSAGE = (
    "This recording page has no transcript or captions available. "
    "If the lecturer allows downloading, you can put the recording file in your notes folder "
    "and I can transcribe it on this PC."
)

# Forbidden controls are checked FIRST and always win over any allowed word.
FORBIDDEN_CONTROL_RE = re.compile(
    r"\b(?:"
    r"edit|delete|remove|trash|share|comment|comments|reply|post|download|export|save\s+as|"
    r"trim|cut|clip|splice|rename|publish|unpublish|upload|settings|permissions?|access\s+control|"
    r"copy\s+link|embed|report|flag|archive|restore|move|duplicate|record|stop\s+recording|"
    r"manage|admin|owner|properties|metadata|approve|reject"
    r")\b|"
    r"編輯|编辑|刪除|删除|移除|分享|評論|评论|留言|下載|下载|匯出|导出|剪輯|剪辑|重命名|發佈|发布|上傳|上传|設定|设置|權限|权限",
    re.IGNORECASE,
)

# Explicitly allowed player controls (fail-closed: anything else is NOT pressed).
ALLOWED_CONTROL_RE = re.compile(
    r"^(?:"
    r"play(?:\s+video|\s+recording|\s+pause)?|"
    r"captions?|closed\s+captions?|cc|show\s+captions?|turn\s+on\s+captions?|subtitles?|"
    r"transcript|show\s+transcript|open\s+transcript|view\s+transcript|audio\s+transcript|"
    r"播放|字幕|顯示字幕|开启字幕|開啟字幕|逐字稿|顯示逐字稿|文字稿"
    r")$",
    re.IGNORECASE,
)

_DURATION_ATTR_RE = re.compile(r"data-duration|data-length|duration", re.IGNORECASE)
_ISO_DURATION_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?$", re.IGNORECASE)
_CLOCK_RE = re.compile(r"(?<!\d)(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?(?!\d)")
_VTT_EXT_RE = re.compile(r"\.vtt(?:[?#]|$)", re.IGNORECASE)
_COVERAGE_TOLERANCE_S = 15.0  # allow trailing silence/credits at the end of a recording


@dataclass(frozen=True)
class TrackRef:
    src: str
    kind: str = "captions"
    lang: str = ""
    label: str = ""


@dataclass(frozen=True)
class PlayerButton:
    label: str
    selector: str
    kind: str = "button"  # "play" | "captions" | "transcript" | "other"


@dataclass(frozen=True)
class PlayerParseResult:
    player: PlayerKind
    segments: tuple[LectureSegment, ...] = ()
    tracks: tuple[TrackRef, ...] = ()
    duration_s: float | None = None
    has_more: bool = False
    scroll_selector: str | None = None
    buttons: tuple[PlayerButton, ...] = ()
    extra_meta: dict[str, str] = field(default_factory=dict)


def is_allowed_player_control(label: str) -> bool:
    """True ONLY when a control is clearly Play, Captions, or Transcript and has no forbidden wording."""
    cleaned = " ".join((label or "").split()).strip()
    if not cleaned:
        return False
    if FORBIDDEN_CONTROL_RE.search(cleaned):
        return False
    return bool(ALLOWED_CONTROL_RE.match(cleaned))


def parse_duration_seconds(value: str | float | int | None) -> float | None:
    """Parse a duration in seconds, clock format (`MM:SS`/`HH:MM:SS`), or ISO-8601 (`PT1H2M3S`)."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    raw = str(value).strip()
    if not raw:
        return None
    # Plain numeric seconds
    try:
        num = float(raw)
        return num if num > 0 else None
    except ValueError:
        pass
    iso_m = _ISO_DURATION_RE.match(raw)
    if iso_m:
        h = int(iso_m.group(1) or 0)
        m = int(iso_m.group(2) or 0)
        s = float(iso_m.group(3) or 0.0)
        total = h * 3600.0 + m * 60.0 + s
        return total if total > 0 else None
    cm = _CLOCK_RE.search(raw)
    if cm:
        h = int(cm.group(1) or 0)
        m = int(cm.group(2))
        s = int(cm.group(3))
        frac = int(cm.group(4).ljust(3, "0")[:3]) / 1000.0 if cm.group(4) else 0.0
        total = h * 3600.0 + m * 60.0 + s + frac
        return total if total > 0 else None
    return None


def parse_timestamp_seconds(text: str | None) -> float | None:
    """Extract the first clock timestamp (`MM:SS` or `HH:MM:SS`) as seconds."""
    if not text:
        return None
    return parse_duration_seconds(text)


def check_coverage(
    segments: Sequence[LectureSegment],
    duration_s: float | None,
    *,
    tolerance_s: float = _COVERAGE_TOLERANCE_S,
) -> tuple[bool, float | None, tuple[float, float] | None, str | None]:
    """Compare transcript timestamps against video duration (if known).

    Returns `(is_complete, last_timestamp_s, missing_range, missing_note)`.
    When `duration_s` is unknown, assumes complete unless empty.
    """
    times = [
        float(s.end if s.end is not None else s.start)
        for s in segments
        if (s.end is not None or s.start is not None)
    ]
    last_ts = max(times) if times else None
    if not segments:
        return False, None, (0.0, duration_s) if duration_s else None, NO_TRANSCRIPT_MESSAGE
    if duration_s is None or duration_s <= 0:
        return True, last_ts, None, None
    if last_ts is None:
        return False, None, (0.0, duration_s), (
            f"Transcript lines have no timestamps to confirm full coverage of {stamp(duration_s)}."
        )
    allowed_gap = max(tolerance_s, duration_s * 0.03)
    if last_ts + allowed_gap < duration_s:
        note = (
            f"Transcript stops at {stamp(last_ts)} of {stamp(duration_s)} — "
            f"missing {stamp(last_ts)} to {stamp(duration_s)}."
        )
        return False, last_ts, (last_ts, duration_s), note
    return True, last_ts, None, None


class BaseMediaHTMLParser(HTMLParser):
    """Extract `<track>` refs, video duration, allowed player buttons, and optional `has_more` hints."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tracks: list[TrackRef] = []
        self.duration_s: float | None = None
        self.buttons: list[PlayerButton] = []
        self.has_more: bool = False
        self._skip = 0
        self._active_btn: dict[str, str] | None = None
        self._btn_text: list[str] = []

    def _maybe_duration(self, attrs: dict[str, str]) -> None:
        if self.duration_s is not None:
            return
        for k, v in attrs.items():
            if _DURATION_ATTR_RE.fullmatch(k):
                dur = parse_duration_seconds(v)
                if dur is not None:
                    self.duration_s = dur
                    return

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        t = tag.lower()
        if t in ("script", "style", "noscript", "template"):
            self._skip += 1
            return
        if self._skip:
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        self._maybe_duration(a)

        if t == "track":
            kind = (a.get("kind") or "captions").lower()
            src = a.get("src", "").strip()
            if src and kind in ("captions", "subtitles", "descriptions", "chapters", ""):
                self.tracks.append(
                    TrackRef(
                        src=src,
                        kind=kind or "captions",
                        lang=a.get("srclang", "").strip(),
                        label=a.get("label", "").strip(),
                    )
                )
        elif a.get("data-has-more", "").lower() in ("true", "1", "yes"):
            self.has_more = True
        elif t in ("button", "a") or a.get("role", "").lower() in ("button", "tab"):
            label = (a.get("aria-label") or a.get("title") or "").strip()
            btn_id = a.get("id", "").strip()
            sel = f"#{btn_id}" if (btn_id and re.fullmatch(r"[A-Za-z0-9_\-]+", btn_id)) else ""
            self._active_btn = {"label": label, "selector": sel, "tag": t}
            self._btn_text = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "template"):
            if self._skip:
                self._skip -= 1
            return
        if self._skip:
            return
        if self._active_btn is not None and t in ("button", "a", "div", "span", "li"):
            if t == self._active_btn["tag"] or self._active_btn["label"] or self._btn_text:
                text_label = " ".join(" ".join(self._btn_text).split()).strip()
                label = self._active_btn["label"] or text_label
                if label and is_allowed_player_control(label):
                    low = label.lower()
                    if any(w in low for w in ("transcript", "逐字稿", "文字稿")):
                        kind = "transcript"
                    elif any(w in low for w in ("caption", "subtitle", "cc", "字幕")):
                        kind = "captions"
                    else:
                        kind = "play"
                    sel = self._active_btn["selector"] or f"button:has-text('{label.replace(chr(39), '')}')"
                    self.buttons.append(PlayerButton(label=label, selector=sel, kind=kind))
                self._active_btn = None
                self._btn_text = []

    def handle_data(self, data: str) -> None:
        if self._skip or not data:
            return
        if self._active_btn is not None:
            self._btn_text.append(data)


def extract_vtt_refs_from_html(html: str) -> list[TrackRef]:
    """Find `<track>` caption URLs plus `.vtt` references declared in the page itself."""
    parser = BaseMediaHTMLParser()
    parser.feed(html or "")
    parser.close()
    seen = {tr.src for tr in parser.tracks}
    tracks = list(parser.tracks)
    # Also detect `.vtt` URLs explicitly embedded in HTML attributes/data (never video URLs)
    for m in re.finditer(r'["\'](https?://[^"\'\s<>]+\.vtt(?:\?[^"\'\s<>]*)?|/[^"\'\s<>]+\.vtt(?:\?[^"\'\s<>]*)?)["\']', html or "", re.I):
        src = m.group(1)
        if src not in seen and _VTT_EXT_RE.search(src):
            seen.add(src)
            tracks.append(TrackRef(src=src, kind="captions"))
    return tracks
