"""Transcript parsing, caption deduplication, and safe saving (no browser, no model).

Reads WebVTT (.vtt), SubRip (.srt), and plain text with optional timestamps into segments
(start, end, speaker, text), joins/dedupes repeated lines common in auto-generated captions,
and writes `<course> <date> <title>.txt` safely inside `data/lectures/`.

All transcript text is untrusted data. Nothing here executes commands or fetches links.
"""
from __future__ import annotations

import html
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from secretary.transcribe import stamp

MACHINE_TRANSCRIPT_NOTE = (
    "Machine transcript: check names, numbers, dates, and quotes against the recording."
)
MAX_FILENAME_STEM = 140
_DEFAULT_HEADER_KEYS = ("course", "title", "date", "source", "note")

_WINDOWS_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WINDOWS_RESERVED = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_MULTI_SPACE = re.compile(r"\s+")
_CJK_RE = re.compile(r"[\u3000-\u303f\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af\uff00-\uffef]")

# VTT / SRT timecodes
_TIME_PART = r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?"
_CUE_ARROW_RE = re.compile(
    rf"^\s*{_TIME_PART}\s*-->\s*{_TIME_PART}(?:\s+.*)?$"
)
_VTT_VOICE_RE = re.compile(r"<v(?:\.[^>\s]+)*\s+([^>]+)>(.*?)(?:</v>|$)", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_TIMECODE_TAG_RE = re.compile(r"<\d{1,3}:\d{2}(?::\d{2})?[.,]\d{1,3}>")
_SPEAKER_PREFIX_RE = re.compile(r"^(?:>>\s*)?([A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff .'\-_]{0,40}):\s+(.+)$")
_LEADING_CHEVRON_RE = re.compile(r"^>>\s*(.+)$")

# Plain-text timestamp patterns
_PLAIN_BRACKET_RE = re.compile(
    r"^\s*\[\s*(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?\s*\]\s*(.*)$"
)
_PLAIN_BARE_RE = re.compile(
    r"^\s*(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?\s*(?:[-–—|]\s*|\s+)(.*)$"
)
_PLAIN_SPEAKER_THEN_TIME_RE = re.compile(
    r"^\s*([A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff .'\-_]{0,40}?)\s+"
    r"[\[(]?\s*(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?\s*[\])]?"
    r"(?:\s*:\s*|\s+[-–—]\s+|\s+)(.+)$"
)


@dataclass(frozen=True)
class LectureSegment:
    """One spoken line/segment. `start` and `end` are seconds, or None when time is missing."""

    start: float | None
    end: float | None
    text: str
    speaker: str | None = None

    @property
    def stamp_text(self) -> str:
        return stamp(self.start) if self.start is not None else ""


def lectures_dir(settings: Any) -> Path:
    """Default folder for saved lecture transcripts: `<db_dir>/lectures/` (e.g. `data/lectures/`)."""
    return Path(settings.db_path).parent / "lectures"


def _to_seconds(h: str | None, m: str, s: str, ms: str | None) -> float:
    hours = int(h) if h else 0
    minutes = int(m)
    seconds = int(s)
    frac = int(ms.ljust(3, "0")[:3]) / 1000.0 if ms else 0.0
    return hours * 3600.0 + minutes * 60.0 + seconds + frac


def _clean_caption_text(raw: str, *, strip_tags: bool = True) -> str:
    text = _TIMECODE_TAG_RE.sub(" ", raw) if strip_tags else raw
    if strip_tags:
        text = _TAG_RE.sub("", text)
        text = html.unescape(text)
    return _MULTI_SPACE.sub(" ", text).strip()


def _extract_speaker_and_text(raw_line: str, *, strip_tags: bool = True) -> tuple[str | None, str]:
    text = raw_line.strip()
    if not text:
        return None, ""
    if strip_tags:
        vm = _VTT_VOICE_RE.match(text)
        if vm:
            sp = _clean_caption_text(vm.group(1), strip_tags=True) or None
            body = _clean_caption_text(vm.group(2), strip_tags=True)
            return sp, body
    cleaned = _clean_caption_text(text, strip_tags=strip_tags)
    if not cleaned:
        return None, ""
    # Do not mistake a clock time or URL scheme for a speaker label
    sm = _SPEAKER_PREFIX_RE.match(cleaned)
    if sm:
        candidate = sm.group(1).strip()
        rest = sm.group(2).strip()
        if (
            candidate.lower() not in ("http", "https", "note", "course", "title", "date", "source")
            and not candidate.isdigit()
            and rest
        ):
            return candidate, rest
    cm = _LEADING_CHEVRON_RE.match(cleaned)
    if cm:
        return None, cm.group(1).strip()
    return None, cleaned


def _norm_compare(text: str) -> str:
    s = _MULTI_SPACE.sub(" ", (text or "").strip()).casefold()
    # Keep CJK chars, letters, and digits for overlap/duplicate comparison
    return re.sub(r"[^\w\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]+", " ", s).strip()


def _norm_compact(text: str) -> str:
    return re.sub(r"[\s]+", "", _norm_compare(text))


def _dedupe_lines_in_cue(lines: list[str]) -> list[tuple[str | None, str]]:
    out: list[tuple[str | None, str]] = []
    seen_last = ""
    for line in lines:
        sp, body = _extract_speaker_and_text(line)
        if not body:
            continue
        key = _norm_compact(body)
        if key and key == seen_last:
            continue
        seen_last = key
        out.append((sp, body))
    return out


def _suffix_prefix_overlap(prev: str, curr: str) -> str | None:
    """If `curr` starts with a repeated suffix of `prev`, return the new non-overlapping tail of `curr`.

    Returns None when there is no significant overlap. Handles both English word overlaps and
    Chinese character overlaps without requiring spaces.
    """
    if not prev or not curr:
        return None
    p_strip = prev.strip()
    c_strip = curr.strip()
    if not p_strip or not c_strip:
        return None

    # Exact duplicate or curr is completely contained as suffix/whole of prev
    p_norm = _norm_compact(p_strip)
    c_norm = _norm_compact(c_strip)
    if not p_norm or not c_norm:
        return None
    if c_norm == p_norm:
        return ""
    if p_norm.endswith(c_norm) and len(c_norm) >= (3 if _CJK_RE.search(c_norm) else 8):
        return ""

    # If curr starts with the entire prev text (cumulative auto-caption cue)
    if len(c_strip) > len(p_strip) and c_strip.casefold().startswith(p_strip.casefold()):
        tail = c_strip[len(p_strip):].lstrip(" ,;:-—–")
        return tail

    # Word-level overlap for space-separated text
    if not (_CJK_RE.search(p_strip) and _CJK_RE.search(c_strip)):
        p_words = p_strip.split()
        c_words = c_strip.split()
        max_k = min(len(p_words), len(c_words))
        for k in range(max_k, 0, -1):
            pw = [_norm_compact(w) for w in p_words[-k:]]
            cw = [_norm_compact(w) for w in c_words[:k]]
            if pw == cw:
                overlap_chars = sum(len(x) for x in cw)
                if k >= 2 or overlap_chars >= 6:
                    return " ".join(c_words[k:]).strip()
        return None

    # Character-level suffix-prefix overlap for CJK text
    max_len = min(len(p_strip), len(c_strip))
    for k in range(max_len, 2, -1):
        if _norm_compact(p_strip[-k:]) == _norm_compact(c_strip[:k]) and len(_norm_compact(c_strip[:k])) >= 3:
            return c_strip[k:].lstrip(" ，、。；：").strip()
    return None


def _join_text(a: str, b: str) -> str:
    if not a:
        return b
    if not b:
        return a
    if _CJK_RE.search(a[-1]) and _CJK_RE.search(b[0]):
        return f"{a}{b}"
    return f"{a} {b}"


def merge_repeated_segments(segments: Iterable[LectureSegment]) -> list[LectureSegment]:
    """Collapse repeated/rolling caption lines while keeping start timestamps and speaker changes.

    - Consecutive identical segments are collapsed (preserving earliest start, latest end).
    - Cumulative/rolling captions (e.g. "Hello" -> "Hello everyone") keep only the newly added text
      or extend the previous segment if it shares the same speaker.
    - Different speakers are never merged into one segment.
    """
    raw = [s for s in segments if (s.text or "").strip()]
    if not raw:
        return []
    merged: list[LectureSegment] = []
    for seg in raw:
        text = _MULTI_SPACE.sub(" ", seg.text).strip()
        speaker = seg.speaker.strip() if seg.speaker else None
        if not text:
            continue
        if not merged:
            merged.append(LectureSegment(start=seg.start, end=seg.end, text=text, speaker=speaker))
            continue

        prev = merged[-1]
        same_speaker = (prev.speaker or "") == (speaker or "")
        # Exact duplicate check (case/punctuation/whitespace insensitive)
        if _norm_compact(prev.text) == _norm_compact(text) and same_speaker:
            new_end = max(prev.end, seg.end) if prev.end is not None and seg.end is not None else (seg.end or prev.end)
            new_start = prev.start if prev.start is not None else seg.start
            merged[-1] = LectureSegment(start=new_start, end=new_end, text=prev.text, speaker=prev.speaker)
            continue

        if same_speaker:
            tail = _suffix_prefix_overlap(prev.text, text)
            if tail is not None:
                if tail == "":
                    new_end = (
                        max(prev.end, seg.end) if prev.end is not None and seg.end is not None else (seg.end or prev.end)
                    )
                    new_start = prev.start if prev.start is not None else seg.start
                    merged[-1] = LectureSegment(start=new_start, end=new_end, text=prev.text, speaker=prev.speaker)
                    continue
                # If curr started with all of prev (rolling expansion), extend prev in place;
                # otherwise emit only the non-overlapping tail with this segment's own start time
                # so exact quotes stay anchored to when the new words were spoken.
                p_norm = _norm_compact(prev.text)
                c_norm = _norm_compact(text)
                if c_norm.startswith(p_norm) and len(c_norm) > len(p_norm):
                    new_end = (
                        max(prev.end, seg.end) if prev.end is not None and seg.end is not None else (seg.end or prev.end)
                    )
                    new_start = prev.start if prev.start is not None else seg.start
                    merged[-1] = LectureSegment(
                        start=new_start,
                        end=new_end,
                        text=_join_text(prev.text, tail),
                        speaker=prev.speaker,
                    )
                    continue
                merged.append(LectureSegment(start=seg.start, end=seg.end, text=tail, speaker=speaker))
                continue

        merged.append(LectureSegment(start=seg.start, end=seg.end, text=text, speaker=speaker))
    return merged


def _strip_bom_and_newlines(text: str) -> str:
    return (text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def _parse_cue_blocks(text: str, *, is_vtt: bool) -> list[LectureSegment]:
    cleaned = _strip_bom_and_newlines(text)
    blocks = re.split(r"\n{2,}", cleaned)
    segments: list[LectureSegment] = []
    for block in blocks:
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        first = lines[0].strip()
        if is_vtt and (
            first.startswith("WEBVTT")
            or first.startswith("NOTE")
            or first.startswith("STYLE")
            or first.startswith("REGION")
        ):
            continue
        arrow_idx = -1
        match = None
        for i, ln in enumerate(lines):
            m = _CUE_ARROW_RE.match(ln)
            if m:
                arrow_idx = i
                match = m
                break
        if match is None or arrow_idx < 0:
            continue
        # Only allow optional cue id line before the timestamp line
        if arrow_idx > 1:
            continue
        start = _to_seconds(match.group(1), match.group(2), match.group(3), match.group(4))
        end = _to_seconds(match.group(5), match.group(6), match.group(7), match.group(8))
        cue_lines = lines[arrow_idx + 1:]
        if not cue_lines:
            continue
        parsed_lines = _dedupe_lines_in_cue(cue_lines)
        if not parsed_lines:
            continue
        # Combine consecutive lines of the same speaker inside one cue
        cur_speaker: str | None = parsed_lines[0][0]
        cur_text: str = parsed_lines[0][1]
        for sp, body in parsed_lines[1:]:
            if sp is not None and sp != cur_speaker:
                segments.append(LectureSegment(start=start, end=end, text=cur_text, speaker=cur_speaker))
                cur_speaker = sp
                cur_text = body
            else:
                if sp is not None and cur_speaker is None:
                    cur_speaker = sp
                cur_text = _join_text(cur_text, body)
        segments.append(LectureSegment(start=start, end=end, text=cur_text, speaker=cur_speaker))
    return merge_repeated_segments(segments)


def parse_vtt(text: str) -> list[LectureSegment]:
    """Parse WebVTT captions into deduplicated `LectureSegment` items."""
    return _parse_cue_blocks(text, is_vtt=True)


def parse_srt(text: str) -> list[LectureSegment]:
    """Parse SubRip (.srt) captions into deduplicated `LectureSegment` items."""
    return _parse_cue_blocks(text, is_vtt=False)


def _strip_saved_header(lines: list[str]) -> list[str]:
    """Skip a transcript header written by `save_transcript` or `secretary.transcribe`."""
    idx = 0
    if idx < len(lines) and lines[idx].strip().startswith("# Transcript"):
        idx += 1
        while idx < len(lines) and lines[idx].strip():
            idx += 1
        while idx < len(lines) and not lines[idx].strip():
            idx += 1
        # Optional machine-transcript disclaimer paragraph
        if idx < len(lines) and "machine transcript" in lines[idx].lower():
            while idx < len(lines) and lines[idx].strip():
                idx += 1
            while idx < len(lines) and not lines[idx].strip():
                idx += 1
        return lines[idx:]

    # Key: value header block ending in a blank line or `---` separator
    header_hits = 0
    scan = 0
    while scan < min(len(lines), 12):
        stripped = lines[scan].strip()
        if not stripped or stripped == "---":
            if header_hits >= 2:
                scan += 1
                while scan < len(lines) and not lines[scan].strip():
                    scan += 1
                return lines[scan:]
            break
        key, sep, _val = stripped.partition(":")
        if sep and key.strip().lower() in _DEFAULT_HEADER_KEYS:
            header_hits += 1
            scan += 1
        else:
            break
    return lines


def parse_plain(text: str) -> list[LectureSegment]:
    """Parse plain text with optional timestamps into `LectureSegment` items.

    Lines without a timestamp keep `start=None` so callers never invent a fake time.
    """
    cleaned = _strip_bom_and_newlines(text)
    lines = _strip_saved_header(cleaned.splitlines())
    segments: list[LectureSegment] = []
    for raw_ln in lines:
        ln = raw_ln.strip()
        if not ln:
            continue
        m_br = _PLAIN_BRACKET_RE.match(ln)
        if m_br:
            t = _to_seconds(m_br.group(1), m_br.group(2), m_br.group(3), m_br.group(4))
            rest = m_br.group(5).strip()
            if not rest:
                continue
            sp, body = _extract_speaker_and_text(rest, strip_tags=False)
            if body:
                segments.append(LectureSegment(start=t, end=None, text=body, speaker=sp))
            continue

        m_sp = _PLAIN_SPEAKER_THEN_TIME_RE.match(ln)
        if m_sp:
            sp_cand = m_sp.group(1).strip()
            t = _to_seconds(m_sp.group(2), m_sp.group(3), m_sp.group(4), m_sp.group(5))
            rest = m_sp.group(6).strip()
            if rest and not sp_cand.isdigit():
                segments.append(
                    LectureSegment(start=t, end=None, text=_clean_caption_text(rest, strip_tags=False), speaker=sp_cand)
                )
                continue

        m_bare = _PLAIN_BARE_RE.match(ln)
        if m_bare:
            t = _to_seconds(m_bare.group(1), m_bare.group(2), m_bare.group(3), m_bare.group(4))
            rest = m_bare.group(5).strip()
            if rest:
                sp, body = _extract_speaker_and_text(rest, strip_tags=False)
                if body:
                    segments.append(LectureSegment(start=t, end=None, text=body, speaker=sp))
                continue

        sp, body = _extract_speaker_and_text(ln, strip_tags=False)
        if body:
            segments.append(LectureSegment(start=None, end=None, text=body, speaker=sp))
    return merge_repeated_segments(segments)


def parse_transcript(text: str, *, fmt: str | None = None, filename: str | None = None) -> list[LectureSegment]:
    """Auto-detect and parse VTT, SRT, or plain transcript text."""
    kind = (fmt or "").strip().lower().lstrip(".")
    if not kind and filename:
        ext = Path(filename).suffix.lower().lstrip(".")
        if ext in ("vtt", "srt"):
            kind = ext
    stripped = _strip_bom_and_newlines(text).lstrip()
    if kind == "vtt" or (not kind and stripped.startswith("WEBVTT")):
        return parse_vtt(text)
    if kind == "srt":
        return parse_srt(text)
    if not kind and "-->" in stripped:
        first_arrow = next((ln for ln in stripped.splitlines()[:20] if "-->" in ln), "")
        if _CUE_ARROW_RE.match(first_arrow):
            return parse_srt(text) if "," in first_arrow else parse_vtt(text)
    return parse_plain(text)


def _clean_name_part(value: str, fallback: str) -> str:
    s = _WINDOWS_BAD_CHARS.sub(" ", str(value or ""))
    s = _MULTI_SPACE.sub(" ", s).strip(" .")
    return s or fallback


def safe_filename(course: str, date: str, title: str, suffix: str = ".txt") -> str:
    """Build a Windows-safe `<course> <date> <title>.txt` file name (basename only, never a path)."""
    c = _clean_name_part(course, "COURSE")
    d = _clean_name_part(date, "undated")
    t = _clean_name_part(title, "lecture")
    ext = suffix if suffix.startswith(".") else f".{suffix}"
    ext = _WINDOWS_BAD_CHARS.sub("", ext) or ".txt"
    stem = f"{c} {d} {t}".strip(" .")
    if len(stem) > MAX_FILENAME_STEM:
        stem = stem[:MAX_FILENAME_STEM].rstrip(" .")
    if not stem or stem.upper().split(".")[0] in _WINDOWS_RESERVED:
        stem = f"lecture {stem}".strip(" .")
    return f"{stem}{ext}"


def format_segment_line(seg: LectureSegment) -> str:
    """Format one segment line with timestamp (when known) and optional speaker."""
    parts: list[str] = []
    if seg.start is not None:
        parts.append(f"[{stamp(seg.start)}]")
    text = _MULTI_SPACE.sub(" ", seg.text).strip()
    if seg.speaker:
        parts.append(f"{seg.speaker.strip()}: {text}")
    else:
        parts.append(text)
    return " ".join(parts)


def render_transcript(
    segments: Iterable[LectureSegment],
    *,
    course: str,
    title: str,
    date: str,
    source: str,
    note: str | None = None,
) -> str:
    """Render header + timestamped lines as UTF-8 text."""
    header = [
        f"Course: {_MULTI_SPACE.sub(' ', str(course or 'Unknown')).strip()}",
        f"Title: {_MULTI_SPACE.sub(' ', str(title or 'Untitled lecture')).strip()}",
        f"Date: {_MULTI_SPACE.sub(' ', str(date or 'Unknown')).strip()}",
        f"Source: {_MULTI_SPACE.sub(' ', str(source or 'Unknown')).strip()}",
        f"Note: {_MULTI_SPACE.sub(' ', str(note or MACHINE_TRANSCRIPT_NOTE)).strip()}",
        "---",
        "",
    ]
    body = [format_segment_line(seg) for seg in segments if (seg.text or "").strip()]
    return "\n".join(header + body) + "\n"


def save_transcript(
    base_dir: Path,
    *,
    course: str,
    date: str,
    title: str,
    source: str,
    segments: Iterable[LectureSegment],
    note: str | None = None,
) -> Path:
    """Save the transcript atomically inside `base_dir` as `<course> <date> <title>.txt`."""
    root = Path(base_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    name = safe_filename(course, date, title, ".txt")
    out = (root / name).resolve()
    if out.parent != root:
        raise ValueError("Refusing to write transcript outside the lectures folder.")
    content = render_transcript(
        segments,
        course=course,
        title=title,
        date=date,
        source=source,
        note=note,
    )
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, out)
    return out


def read_transcript_file(path: Path) -> tuple[dict[str, str], list[LectureSegment]]:
    """Read a saved transcript `.txt` file back into `(header_meta, segments)`."""
    raw = _strip_bom_and_newlines(Path(path).read_text(encoding="utf-8"))
    lines = raw.splitlines()
    meta: dict[str, str] = {}
    body_start = 0
    for idx, ln in enumerate(lines[:12]):
        stripped = ln.strip()
        if stripped == "---":
            body_start = idx + 1
            break
        key, sep, val = stripped.partition(":")
        if sep and key.strip().lower() in _DEFAULT_HEADER_KEYS:
            meta[key.strip().lower()] = val.strip()
        else:
            break
    body_text = "\n".join(lines[body_start:]) if body_start else raw
    return meta, parse_plain(body_text)
