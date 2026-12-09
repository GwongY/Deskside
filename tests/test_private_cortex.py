"""Offline tests for the Local Private Cortex (dev + notes)."""
from __future__ import annotations

import os
import shutil
import socket
import sqlite3
import subprocess

import pytest

from secretary.collectors import dev_cortex, notes_cortex

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network/socket use is forbidden in the cortex")
    monkeypatch.setattr(socket, "socket", boom)


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "-c", "commit.gpgsign=false", *args],
                   cwd=cwd, check=True, capture_output=True)


@needs_git
def test_dev_scan_repo(tmp_path):
    _git(tmp_path, "init", "-b", "main")
    (tmp_path / "a.py").write_text("x = 1\n# TODO: fix this later\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "b.js").write_text("// TODO ignored\n", encoding="utf-8")
    (tmp_path / "bin.dat").write_bytes(b"\x00\x01TODO")
    _git(tmp_path, "add", "a.py")
    _git(tmp_path, "commit", "-m", "first commit")
    (tmp_path / "dirty.txt").write_text("hi", encoding="utf-8")
    pc = tmp_path / ".pytest_cache" / "v" / "cache"
    pc.mkdir(parents=True)
    (pc / "lastfailed").write_text('{"tests/x.py::t": true, "tests/y.py::u": true}', encoding="utf-8")

    before = subprocess.run(["git", "status", "--porcelain"], cwd=tmp_path,
                            capture_output=True, text=True).stdout
    snap = dev_cortex.scan_repo(tmp_path)
    after = subprocess.run(["git", "status", "--porcelain"], cwd=tmp_path,
                           capture_output=True, text=True).stdout

    assert snap.error is None and snap.is_git_repo
    assert snap.branch == "main"
    assert snap.commits[0].subject == "first commit"
    assert len(snap.commits[0].hash) >= 4 and "T" in snap.commits[0].date
    assert snap.dirty_files >= 1
    assert [(t.file, t.line) for t in snap.todos] == [("a.py", 2)]
    assert "TODO" in snap.todos[0].text
    assert snap.last_failed_tests == 2
    assert before == after


def test_dev_scan_non_repo(tmp_path):
    snap = dev_cortex.scan_repo(tmp_path)
    assert not snap.is_git_repo and snap.error
    assert dev_cortex.scan_repo(tmp_path / "missing").error


def test_todo_truncated(tmp_path):
    (tmp_path / "f.txt").write_text("# FIXME " + "z" * 500 + "\n", encoding="utf-8")
    hits = dev_cortex.find_todos(tmp_path)
    assert len(hits[0].text) == 120


def test_notes_index_search_update_delete(tmp_path):
    notes = tmp_path / "vault"
    notes.mkdir()
    (notes / ".obsidian").mkdir()
    (notes / ".obsidian" / "hidden.md").write_text("# Hidden\nzebrahidden", encoding="utf-8")
    (notes / "one.md").write_text("---\ntags: frontmattertag\n---\n# Anatomy Notes\nThe femur is long.\n",
                                  encoding="utf-8")
    (notes / "two.markdown").write_text("no heading, mentions radiograph\n", encoding="utf-8")
    (notes / "skip.txt").write_text("femur", encoding="utf-8")
    snapshot = {p: p.read_bytes() for p in notes.rglob("*") if p.is_file()}

    conn = sqlite3.connect(":memory:")
    s = notes_cortex.index_notes(conn, notes)
    assert s.added == 2

    hits = notes_cortex.search_notes(conn, "femur")
    assert [h.path for h in hits] == ["one.md"]
    assert hits[0].title == "Anatomy Notes" and "femur" in hits[0].snippet
    assert notes_cortex.search_notes(conn, "radiograph")[0].title == "two"
    assert notes_cortex.search_notes(conn, "frontmattertag") == []
    assert notes_cortex.search_notes(conn, "zebrahidden") == []
    assert notes_cortex.search_notes(conn, "   ") == []

    s = notes_cortex.index_notes(conn, notes)
    assert s.unchanged == 2 and s.added == s.updated == s.removed == 0

    p = notes / "one.md"
    p.write_text("# Anatomy Notes\nNow about the humerus.\n", encoding="utf-8")
    os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 10))
    s = notes_cortex.index_notes(conn, notes)
    assert s.updated == 1
    assert notes_cortex.search_notes(conn, "femur") == []
    assert notes_cortex.search_notes(conn, "humerus")[0].path == "one.md"

    (notes / "two.markdown").unlink()
    s = notes_cortex.index_notes(conn, notes)
    assert s.removed == 1
    assert notes_cortex.search_notes(conn, "radiograph") == []

    # the indexer never touched the notes folder (other than the test's own edits)
    for fp, data in snapshot.items():
        if fp.name not in ("one.md", "two.markdown") and fp.exists():
            assert fp.read_bytes() == data


def test_notes_size_cap(tmp_path):
    (tmp_path / "big.md").write_bytes(b"a" * (notes_cortex.MAX_NOTE_BYTES + 1))
    conn = sqlite3.connect(":memory:")
    s = notes_cortex.index_notes(conn, tmp_path)
    assert s.skipped == 1 and s.added == 0
