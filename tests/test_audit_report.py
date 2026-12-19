"""A1 of docs/LOYAL_UPGRADES_SPEC.md: the test report comes from a fresh run and says who ran it."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from audit_report import main  # noqa: E402


def test_report_is_generated_and_labelled(tmp_path):
    out = tmp_path / "TEST_REPORT.md"
    assert main(["--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "[Simulated]" in text and "not an independent audit" in text
    assert "Run by the entrant" in text
    assert text.count("\n| ") >= 18  # header + one row per category


def test_rerun_by_takes_initials_only(tmp_path):
    out = tmp_path / "r.md"
    assert main(["--out", str(out), "--rerun-by", "K.L."]) == 0
    assert "second person (K.L.)" in out.read_text(encoding="utf-8")
    try:
        main(["--out", str(out), "--rerun-by", "A Full Person Name"])
    except SystemExit as exc:
        assert "Initials" in str(exc)
    else:
        raise AssertionError("a full name must be refused")
