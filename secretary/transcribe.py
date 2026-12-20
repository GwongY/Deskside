"""Lecture transcripts from recordings (docs/LOYAL_UPGRADES_SPEC.md C2). Local only: no network, no cloud.

`secretary transcribe` finds audio files in the notes folder, transcribes each on this PC with a Whisper model the
student downloaded once (WHISPER_MODEL_DIR), and saves `<name>.transcript.md` beside the recording, one line per
segment with its timestamp. The next collect indexes the transcript as note passages, so an answer that uses it
shows the time, like "[00:12:41]".

Rules:
- It runs only when the student runs the command. Collect and indexing never write to the notes folder.
- The model is loaded from a local folder with Hugging Face offline mode on; a missing folder is an error, never a
  download.
- A recording whose transcript is newer than it is skipped. A transcript is never overwritten unless --force.
- Runtime: faster-whisper (MIT) with a CTranslate2 conversion of Whisper large-v3-turbo (MIT). Optional extra
  `pip install -e ".[audio]"`.
"""
from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

AUDIO_SUFFIXES = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".webm", ".mp4"}
TRANSCRIPT_SUFFIX = ".transcript.md"
MAX_AUDIO_BYTES = 2 * 1024 ** 3


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str


def stamp(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def transcript_path(audio: Path) -> Path:
    return audio.with_name(audio.name + TRANSCRIPT_SUFFIX)


def find_audio(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES
                  and not any(part.startswith(".") for part in p.relative_to(folder).parts))


def needs_transcript(audio: Path, *, force: bool = False) -> bool:
    t = transcript_path(audio)
    return force or not t.exists() or t.stat().st_mtime < audio.stat().st_mtime


def render(audio_name: str, segments: Iterable[Segment], *, language: str | None, model: str) -> str:
    lines = [f"# Transcript: {audio_name}", "",
             f"Transcribed on this PC with {model}" + (f", language {language}" if language else "") + ". "
             "Machine transcript: check names, numbers and dates against the recording.", ""]
    for seg in segments:
        text = " ".join(seg.text.split())
        if text:
            lines.append(f"[{stamp(seg.start)}] {text}")
    return "\n".join(lines) + "\n"


Transcriber = Callable[[Path, str | None], tuple[Iterator[Segment], str | None]]


def load_faster_whisper(model_dir: Path, *, device: str = "auto") -> Transcriber:
    """A transcriber over a LOCAL CTranslate2 Whisper model. Raises if the folder or the package is missing."""
    if not model_dir.is_dir():
        raise FileNotFoundError("WHISPER_MODEL_DIR is not a folder on this PC")
    os.environ["HF_HUB_OFFLINE"] = "1"  # never fetch: the model must already be on disk
    from faster_whisper import WhisperModel  # type: ignore[import-not-found]

    model = WhisperModel(str(model_dir), device=device, compute_type="default")

    def run(audio: Path, language: str | None) -> tuple[Iterator[Segment], str | None]:
        segments, info = model.transcribe(str(audio), language=language, vad_filter=True)
        return (Segment(float(s.start), float(s.end), str(s.text)) for s in segments), getattr(info, "language", None)

    return run


def transcribe_folder(folder: Path, transcriber: Transcriber, *, model_name: str, language: str | None = None,
                      force: bool = False, progress: Callable[[str], Any] = print) -> dict[str, int]:
    """Transcribe every recording that needs it. Prints file NAMES only. Returns counts."""
    done = skipped = failed = 0
    for audio in find_audio(folder):
        try:
            if audio.stat().st_size > MAX_AUDIO_BYTES or not needs_transcript(audio, force=force):
                skipped += 1
                continue
            segs, lang = transcriber(audio, language)
            text = render(audio.name, segs, language=lang or language, model=model_name)
            out = transcript_path(audio)
            tmp = out.with_name(out.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, out)
            done += 1
            progress(f"Transcribed {audio.name} -> {out.name}")
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the rest
            failed += 1
            progress(f"Could not transcribe {audio.name}: {type(e).__name__}")
    return {"transcribed": done, "skipped": skipped, "failed": failed}


def run_for_settings(settings, *, language: str | None = None, force: bool = False) -> tuple[int, str]:  # noqa: ANN001
    """Transcribe new recordings in the notes folder. Returns (exit code: 0 ok, 1 some failed, 2 not set up,
    message for the owner). Shared by
    `secretary transcribe` and the dashboard button; nothing leaves this PC."""
    if settings.notes_dir is None or not Path(settings.notes_dir).is_dir():
        return 2, "Set your notes folder in Settings -> Email sending and notes folder (where your recordings are)."
    if settings.whisper_model_dir is None:
        return 2, ("Set the speech model folder in Settings -> Lecture transcripts to the folder of a downloaded "
                       "faster-whisper model (see docs/LECTURE_TRANSCRIPTS.md).")
    try:
        run = load_faster_whisper(Path(settings.whisper_model_dir))
    except ImportError:
        return 2, 'faster-whisper is not installed: .venv\\Scripts\\python -m pip install -e ".[audio]"'
    except FileNotFoundError as exc:
        return 2, str(exc)
    counts = transcribe_folder(Path(settings.notes_dir), run, model_name=Path(settings.whisper_model_dir).name,
                               language=language, force=force)
    msg = (f"Transcribed {counts['transcribed']}, skipped {counts['skipped']}, failed {counts['failed']}. "
           "The next collect indexes the transcripts as notes.")
    return (1 if counts["failed"] else 0), msg
