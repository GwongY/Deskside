"""Lecture recordings: transcript parsing, saving, exam tips, following courses, and discovery."""
from __future__ import annotations

from secretary.lectures.notify import (
    build_lecture_ready_message,
    collect_pending_notifications,
    send_ready_notifications,
)
from secretary.lectures.password_gate import (
    RecordingPassword,
    check_recording_password_allowed,
    extract_recording_password,
    is_password_refused,
    is_signin_or_login_page,
)
from secretary.lectures.players import (
    NO_TRANSCRIPT_MESSAGE,
    check_coverage,
    detect_player,
    is_allowed_player_control,
    parse_player_page,
)
from secretary.lectures.reader import (
    PageReadResult,
    build_recording_signin_card,
    is_video_download_url,
    open_muted_recording_tab,
    process_recording_page,
    read_recording_page,
)
from secretary.lectures.tips import (
    TIP_KINDS,
    ExtractedTipsResult,
    RawTip,
    TipList,
    TranscriptChunk,
    VerifiedTip,
    chunk_segments,
    dedupe_tips,
    extract_tips_resumable,
    process_recording_file,
    process_transcript_file,
    process_transcript_text,
    state_path_for,
    verify_tip,
)
from secretary.lectures.transcript import (
    MACHINE_TRANSCRIPT_NOTE,
    LectureSegment,
    lectures_dir,
    merge_repeated_segments,
    parse_plain,
    parse_srt,
    parse_transcript,
    parse_vtt,
    read_transcript_file,
    render_transcript,
    safe_filename,
    save_transcript,
)

__all__ = [
    "ExtractedTipsResult",
    "LectureSegment",
    "MACHINE_TRANSCRIPT_NOTE",
    "RawTip",
    "TIP_KINDS",
    "TipList",
    "TranscriptChunk",
    "VerifiedTip",
    "chunk_segments",
    "dedupe_tips",
    "extract_tips_resumable",
    "lectures_dir",
    "merge_repeated_segments",
    "parse_plain",
    "parse_srt",
    "parse_transcript",
    "parse_vtt",
    "process_recording_file",
    "process_transcript_file",
    "process_transcript_text",
    "read_transcript_file",
    "render_transcript",
    "safe_filename",
    "save_transcript",
    "state_path_for",
    "verify_tip",
]
