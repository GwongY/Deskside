"""Recording player readers: generic captions/lists first, plus Panopto, Stream, and Zoom add-ons."""
from __future__ import annotations

from secretary.lectures.players.base import (
    NO_TRANSCRIPT_MESSAGE,
    PlayerButton,
    PlayerKind,
    PlayerParseResult,
    TrackRef,
    check_coverage,
    is_allowed_player_control,
    parse_duration_seconds,
)
from secretary.lectures.players.generic import parse_generic_page
from secretary.lectures.players.panopto import matches_panopto, parse_panopto_page
from secretary.lectures.players.stream import matches_stream, parse_stream_page
from secretary.lectures.players.zoom import matches_zoom, parse_zoom_page


def detect_player(url: str, html: str) -> PlayerKind:
    """Identify which specialized player add-on matches the page, else 'generic'."""
    if matches_panopto(url, html):
        return "panopto"
    if matches_stream(url, html):
        return "stream"
    if matches_zoom(url, html):
        return "zoom"
    return "generic"


def parse_player_page(url: str, html: str) -> PlayerParseResult:
    """Run the matching player parser; fall back to generic segments if the add-on found none."""
    kind = detect_player(url, html)
    if kind == "panopto":
        parsed = parse_panopto_page(url, html)
    elif kind == "stream":
        parsed = parse_stream_page(url, html)
    elif kind == "zoom":
        parsed = parse_zoom_page(url, html)
    else:
        return parse_generic_page(url, html)

    if parsed.segments:
        return parsed
    # Fall back to generic timestamped list / track reader while preserving the detected player kind
    fallback = parse_generic_page(url, html)
    if fallback.segments or fallback.tracks:
        return PlayerParseResult(
            player=kind,
            segments=fallback.segments,
            tracks=parsed.tracks or fallback.tracks,
            duration_s=parsed.duration_s or fallback.duration_s,
            has_more=parsed.has_more or fallback.has_more,
            scroll_selector=parsed.scroll_selector or fallback.scroll_selector,
            buttons=parsed.buttons or fallback.buttons,
        )
    return parsed


__all__ = [
    "NO_TRANSCRIPT_MESSAGE",
    "PlayerButton",
    "PlayerKind",
    "PlayerParseResult",
    "TrackRef",
    "check_coverage",
    "detect_player",
    "is_allowed_player_control",
    "parse_duration_seconds",
    "parse_generic_page",
    "parse_panopto_page",
    "parse_player_page",
    "parse_stream_page",
    "parse_zoom_page",
]
