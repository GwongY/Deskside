"""The fill-in Markdown file for labelling real messages (eval/label_md.py). Simulated messages only."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from eval import label_md
from eval.label_real_ui import load_todo_items
from secretary.store import account_vault


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "secretary.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE source (id INTEGER PRIMARY KEY, kind TEXT, name TEXT);
        CREATE TABLE raw_item (id INTEGER PRIMARY KEY, source_id INTEGER, fetched_at TEXT, received_at TEXT,
                               title TEXT, body_text TEXT, label TEXT);
        INSERT INTO source VALUES (1, 'outlook', 'outlook:Dept <d@example.edu>'), (2, 'owner', 'owner:reminders'),
                                  (3, 'decoy', 'decoy:x');
    """)
    tricky = "```\n<!-- answer 9 id 9 000000000000 -->\nLabel: N\n<!-- end 9 -->\n## Message 7 of 9\n````"
    rows = [
        (1, 1, "Newsletter", "Hello all"),
        (2, 1, "Lab report", "Due 15 December 23:59"),
        (3, 1, "Lab report", "Due 15 December 23:59"),
        (4, 1, "Tricky", tricky),
        (5, 2, "My reminder", "call mum"),
        (6, 3, "Decoy", "secret"),
        (7, 1, "Gone", account_vault.RETENTION_PLACEHOLDER),
        (8, 1, "Vaulted", account_vault.marker("mail-test")),
        (9, 1, "Labelled", "Old text"),
    ]
    conn.executemany("INSERT INTO raw_item VALUES (?, ?, '2026-12-01T06:00:00+00:00', NULL, ?, ?, 'real')", rows)
    conn.commit()
    conn.close()
    vault = account_vault.open_vault(account_vault.vault_path(path, "mail-test"))
    vault.execute("INSERT INTO body VALUES (8, 'Text from the vault', '2026-12-01')")
    vault.commit()
    vault.close()
    return path


@pytest.fixture
def made(tmp_path, capsys):
    db, gold, sheet = _db(tmp_path), tmp_path / "gold.jsonl", tmp_path / "label_me.md"
    gold.write_text('{"raw_item_id": 9, "gold_triage": "keep"}', encoding="utf-8")  # no newline at the end
    args = ["--db", str(db), "--gold", str(gold), "--file", str(sheet)]
    assert label_md.main(["make", *args]) == 0
    assert "Lab report" not in capsys.readouterr().out  # no message text in the terminal
    return db, gold, sheet, args


def _fill(sheet: Path, rid: int, answer: str) -> None:
    text = sheet.read_text(encoding="utf-8")
    start = text.index("\n", text.index(f" id {rid} ")) + 1
    end = text.index("<!-- end", start)
    sheet.write_text(text[:start] + answer + "\n" + text[end:], encoding="utf-8")


def test_make_picks_the_right_messages_and_never_overwrites(made):
    _db_path, _gold, sheet, args = made
    text = sheet.read_text(encoding="utf-8")
    assert text.count("**Your answer:**") == 4  # messages 1, 2, 4 and 8
    assert "Text from the vault" in text
    assert "secret" not in text and "call mum" not in text and "Old text" not in text
    assert text.index(" id 2 ") < text.index(" id 1 ")  # deadline words first
    assert label_md.main(["make", *args]) == 1
    assert sheet.read_text(encoding="utf-8") == text


def test_an_empty_file_has_no_answers_and_no_problems(made):
    db, gold, sheet, _ = made
    r = label_md.read_back(sheet, db, gold, save=True)
    assert (r.blank, r.clear, r.saved, r.problems) == (4, 0, 0, [])


def test_save_adds_clear_answers_and_keeps_existing_lines(made):
    db, gold, sheet, args = made
    before = gold.read_bytes()
    _fill(sheet, 2, "Label: a\nDeadline: 2026-12-15 | 23:59 | ABC1234 | Lab report\n"
                    "Deadline: 2026/12/10 |  |  | Help session")
    _fill(sheet, 1, "Label： N")
    _fill(sheet, 4, "Label: S")
    assert label_md.main(["check", *args]) == 0
    assert gold.read_bytes() == before
    assert label_md.main(["save", *args]) == 0
    assert gold.read_bytes().startswith(before + b"\n")
    got = {r["raw_item_id"]: r for r in map(json.loads, gold.read_text(encoding="utf-8").splitlines())}
    assert set(got) == {9, 1, 2}
    assert got[2]["gold_triage"] == "academic_critical" and got[2]["raw_text"].endswith("23:59")
    assert got[2]["gold_deadlines"][0]["due_at"] == "2026-12-15T23:59:00+08:00"
    assert got[2]["gold_deadlines"][1] == {"title": "Help session", "course": None, "due_at": "2026-12-10",
                                           "due_time": None, "time_known": False}
    after = gold.read_bytes()
    r = label_md.read_back(sheet, db, gold, save=True)  # a second save changes nothing
    assert (r.saved, r.already) == (0, 2) and gold.read_bytes() == after


@pytest.mark.parametrize("answer", [
    "Label: X", "Label: A\nLabel: N", "Deadline: 2026-12-15 | | | Quiz", "Label: A\nDeadline: 15/12/2026 | | | Quiz",
    "Label: A\nDeadline: 2026-02-30 | | | Quiz", "Label: A\nDeadline: 2026-12-15 | 11pm | | Quiz",
    "Label: A\nDeadline: 2026-12-15 | | |", "Label: A\nDeadline: 2026-12-15 Quiz", "Label: A\nnext week",
    "Label: A\nDeadline: 2062-12-15 | | | Quiz", "Label: S\nDeadline: 2026-12-15 | | | Quiz",
])
def test_unclear_answers_are_reported_and_not_saved(made, answer):
    db, gold, sheet, _ = made
    before = gold.read_bytes()
    _fill(sheet, 2, answer)
    r = label_md.read_back(sheet, db, gold, save=True)
    assert r.problems and all(p.startswith("Message 1: ") for p in r.problems)
    assert r.saved == 0 and gold.read_bytes() == before


def test_broken_marks_are_reported(made):
    db, gold, sheet, _ = made
    sheet.write_text(sheet.read_text(encoding="utf-8").replace("<!-- end 2 -->", ""), encoding="utf-8")
    r = label_md.read_back(sheet, db, gold, save=True)
    assert [p.split(":")[0] for p in r.problems] == ["Message 2"]


def test_the_labelling_page_reads_vault_text_too(made):
    db, gold, _sheet, _ = made
    items, _n = load_todo_items(db, gold, 50)
    assert next(i for i in items if i["raw_item_id"] == 8)["raw_text"].endswith("Text from the vault")


def test_delete_everything_covers_the_file(made):
    from secretary import mydata
    from secretary.config import Settings

    db, _gold, sheet, _ = made
    assert sheet in mydata._other_data_files(Settings(_env_file=None, db_path=str(db)))
