"""C2 of docs/LOYAL_UPGRADES_SPEC.md: lecture transcripts, with a fake transcriber (no model, no network)."""
from __future__ import annotations

import os
import time

import pytest

from secretary import transcribe as tr
from secretary.collectors.notes_cortex import index_notes
from secretary.store.db import connect


def fake(audio, language):
    return iter([tr.Segment(0.0, 4.2, " Today we cover  X-ray attenuation. "),
                 tr.Segment(761.5, 770.0, "下星期三交 lab report。"), tr.Segment(800, 801, "   ")]), language or "yue"


def test_stamp_and_render():
    assert tr.stamp(0) == "00:00:00" and tr.stamp(3725.9) == "01:02:05"
    text = tr.render("lec1.m4a", fake(None, None)[0], language="yue", model="whisper-turbo")
    assert "[00:00:00] Today we cover X-ray attenuation." in text
    assert "[00:12:41] 下星期三交 lab report。" in text and text.count("[") == 2
    assert "check names, numbers and dates" in text


def test_folder_run_writes_beside_and_skips_up_to_date(tmp_path):
    (tmp_path / "HTI").mkdir()
    a = tmp_path / "HTI" / "lec1.m4a"
    a.write_bytes(b"fake audio")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "x.mp3").write_bytes(b"x")
    (tmp_path / "notes.md").write_text("# notes", encoding="utf-8")
    out = []
    c = tr.transcribe_folder(tmp_path, fake, model_name="m", progress=out.append)
    assert c == {"transcribed": 1, "skipped": 0, "failed": 0}
    t = tmp_path / "HTI" / "lec1.m4a.transcript.md"
    assert t.is_file() and str(tmp_path) not in " ".join(out)
    assert tr.transcribe_folder(tmp_path, fake, model_name="m", progress=out.append)["skipped"] == 1
    later = time.time() + 5
    os.utime(a, (later, later))  # a newer recording gets a new transcript
    assert tr.transcribe_folder(tmp_path, fake, model_name="m", progress=out.append)["transcribed"] == 1


def test_a_failing_file_does_not_stop_the_rest(tmp_path):
    (tmp_path / "a.mp3").write_bytes(b"a")
    (tmp_path / "b.mp3").write_bytes(b"b")

    def flaky(audio, language):
        if audio.name == "a.mp3":
            raise RuntimeError("bad file")
        return fake(audio, language)

    assert tr.transcribe_folder(tmp_path, flaky, model_name="m", progress=lambda _: None) == {
        "transcribed": 1, "skipped": 0, "failed": 1}


def test_transcript_is_indexed_as_a_note_with_its_timestamps(tmp_path):
    (tmp_path / "lec1.mp3").write_bytes(b"x")
    tr.transcribe_folder(tmp_path, fake, model_name="m", progress=lambda _: None)
    conn = connect(tmp_path / "db" / "s.db")
    index_notes(conn, tmp_path)
    rows = [r[0] for r in conn.execute("SELECT text FROM note_chunk")]
    assert any("[00:00:00] Today we cover X-ray attenuation." in r for r in rows)


def test_model_folder_must_exist_and_nothing_downloads(tmp_path):
    with pytest.raises(FileNotFoundError):
        tr.load_faster_whisper(tmp_path / "missing")


def test_cli_explains_missing_settings(tmp_path, monkeypatch, capsys):
    from secretary.__main__ import run_transcribe
    from secretary.config import Settings

    assert run_transcribe(Settings(_env_file=None, db_path=tmp_path / "s.db"), language=None, force=False) == 2
    assert "notes folder" in capsys.readouterr().out
    s = Settings(_env_file=None, db_path=tmp_path / "s.db", notes_dir=tmp_path)
    assert run_transcribe(s, language=None, force=False) == 2
    assert "speech model folder" in capsys.readouterr().out
