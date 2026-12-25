"""Label real messages in one Markdown file instead of the labelling page.

    python -m eval.label_md make          writes data/label_me.md with every unlabelled message and blanks
    python -m eval.label_md check         reads the filled file and reports problems, saves nothing
    python -m eval.label_md save          also adds the clear answers to eval/real_gold.jsonl

Everything stays on this PC: the database is opened read-only, the file is written under data/ (git-ignored), and
the terminal shows only message numbers and counts, never message text. The labels are the [Real] answer key, so the
file never suggests an answer. A label that is already saved is never changed, and an unclear answer is reported,
never guessed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from eval.label_real import load_labeled_ids, open_readonly
from eval.label_real_ui import build_gold_record, clean_email_preview
from secretary.store.account_vault import MARKER_PREFIX, RETENTION_PLACEHOLDER

DB = Path("data/secretary.db")
GOLD = Path("eval/real_gold.jsonl")
SHEET = Path("data/label_me.md")
HKT = timezone(timedelta(hours=8))
BLANK_DEADLINES = 2

LABELS = {"a": "academic_critical", "o": "opportunity", "k": "keep", "n": "noise", "s": "skip"}
_DEADLINE_WORDS = re.compile(
    r"\bdue\b|deadline|submi[ts]|\bregist|\bappl(?:y|ication)|closing date|no later than|on or before|\bbefore\b"
    r"|\bby \d|截止|限期|到期|報名|提交|之前", re.I)
_DATE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_ANSWER = re.compile(r"^<!-- answer (\d+) id (\d+) ([0-9a-f]{12}) -->[ \t]*$(.*?)^<!-- end \1 -->[ \t]*$", re.M | re.S)
_HEADING = re.compile(r"^## Message (\d+) of \d+[ \t]*$", re.M)

GUIDE = """# Label my messages

For each message, fill in the lines under **Your answer**. Leave everything else as it is, then save the file.
You can stop at any time: messages you leave blank are ignored.

**Label:** write one letter.

| Letter | Meaning |
|---|---|
| A | Must do (school work, or something required) |
| O | Optional opportunity (a talk, job, competition or scholarship you could join) |
| K | Keep (useful to know, nothing to do) |
| N | Noise (promotion you do not want) |
| S | Skip (not sure) |

**Deadline:** one line for each deadline or event, in this order: `date | time | course | short title`

- Date as year-month-day, such as `2026-12-15`.
- Time in 24 hours, such as `23:59`. Leave it empty if the message gives no time.
- Leave course empty if there is none.
- No deadline or event? Leave the lines empty. More than two? Copy the line.

**Made-up example, already filled in:**

```
Message: "ABC1234 Lab report 2 is due on 15 December at 11:59 pm. There is a help session on 10 December."

Label: A
Deadline: 2026-12-15 | 23:59 | ABC1234 | Lab report 2
Deadline: 2026-12-10 |  | ABC1234 | Lab report help session
```

These messages have no sent date saved by the app, unless one is shown. "Read by the app" is only the day the app
collected the message, so check the message text for the real dates.

This file holds your real messages. It stays on this PC and is not uploaded to GitHub.
"""


@dataclass
class Report:
    saved: int = 0
    clear: int = 0
    deadlines: int = 0
    skipped: int = 0
    blank: int = 0
    already: int = 0
    problems: list[str] = field(default_factory=list)


def _digest(raw_text: str) -> str:
    return hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:12]


def load_messages(db_path: Path, *, exclude: set[int] = frozenset()) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """(messages, counts left out). Exact copies, the owner's own reminders and messages whose text is gone are left
    out; an exact copy of an already labelled message counts as a copy too."""
    conn = open_readonly(db_path)
    try:
        rows = conn.execute(
            """SELECT r.id, r.fetched_at, r.received_at, r.title, vault_body(r.id, r.body_text) AS body_text,
                      s.kind, s.name
               FROM raw_item r JOIN source s ON s.id = r.source_id
               WHERE r.label = 'real' AND s.kind != 'decoy' ORDER BY r.id""").fetchall()
    finally:
        conn.close()
    left_out = {"copies": 0, "own_reminders": 0, "no_text": 0}
    texts = {}
    for r in rows:
        texts[int(r["id"])] = f"Subject: {(r['title'] or '').strip()}\n\n{(r['body_text'] or '').strip()}"
    seen = {texts[i] for i in exclude if i in texts}
    out: list[dict[str, Any]] = []
    for r in rows:
        rid, body = int(r["id"]), (r["body_text"] or "").strip()
        if rid in exclude:
            continue
        if r["kind"] == "owner":
            left_out["own_reminders"] += 1
        elif not body or body == RETENTION_PLACEHOLDER or body.startswith(MARKER_PREFIX):
            left_out["no_text"] += 1
        elif texts[rid] in seen:
            left_out["copies"] += 1
        else:
            seen.add(texts[rid])
            out.append({"raw_item_id": rid, "fetched_at": r["received_at"] or r["fetched_at"] or "",
                        "has_sent_date": bool(r["received_at"]), "title": (r["title"] or "").strip() or "(no subject)",
                        "sender": r["name"].split(":", 1)[-1], "kind": r["kind"], "raw_text": texts[rid],
                        "deadline_words": bool(_DEADLINE_WORDS.search(texts[rid]))})
    return out, left_out


def _day(iso: str) -> str:
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return "unknown"
    return f"{(d.astimezone(HKT) if d.tzinfo else d):%Y-%m-%d (%A)}"


def _inline(text: str) -> str:
    return " ".join(text.split()).replace("<", "&lt;")


def render(messages: list[dict[str, Any]]) -> str:
    """The whole file. Message text can't look like an answer block: its comment openers are broken up, and its fence
    is longer than any run of backticks in it."""
    ordered = sorted(messages, key=lambda m: (not m["deadline_words"], m["raw_item_id"]))
    parts = [GUIDE]
    for n, m in enumerate(ordered, 1):
        text = clean_email_preview(m["raw_text"]).replace("<!--", "<! --")
        text = re.sub(r"(?m)^## Message ", " ## Message ", text)  # never read as one of our headings
        fence = "`" * max(3, 1 + max((len(x) for x in re.findall(r"`+", text)), default=0))
        when = "Sent" if m["has_sent_date"] else "Read by the app"
        parts.append(
            f"---\n\n## Message {n} of {len(ordered)}\n\n"
            f"From: {_inline(m['sender'])}  \n{when}: {_day(m['fetched_at'])}\n\n"
            f"{fence}text\n{text}\n{fence}\n\n**Your answer:**\n\n"
            f"<!-- answer {n} id {m['raw_item_id']} {_digest(m['raw_text'])} -->\nLabel: \n" + "Deadline: \n" * BLANK_DEADLINES
            + f"<!-- end {n} -->\n")
    return "\n".join(parts)


def _parse_deadline(value: str, message_day: date | None) -> dict[str, Any] | str:
    """The four fields, or a sentence saying what is unclear."""
    fields = [f.strip() for f in value.replace("｜", "|").split("|", 3)]
    if len(fields) != 4:
        return "a deadline needs four parts: date | time | course | title"
    day, clock, course, title = fields
    m = _DATE.match(day)
    if not m:
        return "the date must look like 2026-12-15"
    try:
        d = date(*(int(x) for x in m.groups()))
    except ValueError:
        return "that date does not exist"
    if message_day and abs((d - message_day).days) > 400:
        return "the date is more than a year from the message, please check the year"
    clock = clock.replace("：", ":")
    t = _TIME.match(clock)
    if clock and not t:
        return "the time must look like 23:59, or be empty"
    if not title:
        return "the short title is missing"
    return {"date": d.isoformat(), "time": f"{int(t[1]):02d}:{t[2]}" if t else "", "course": course, "title": title}


def parse_answer(block: str, message_day: date | None = None) -> tuple[str | None, list[dict[str, Any]], list[str]]:
    """(label or None when blank, deadlines, problems) for the text between one pair of answer marks."""
    label, deadlines, problems, labels_seen = None, [], [], 0
    for line in block.splitlines():
        line = line.strip().lstrip("-* ").strip()
        if not line:
            continue
        key, sep, value = line.replace("：", ":", 1).partition(":")
        key, value = key.strip().casefold(), value.strip()
        if sep and key == "label":
            if not value:
                continue
            labels_seen += 1
            label = LABELS.get(value.casefold())
            if label is None:
                problems.append("the label must be one letter: A, O, K, N or S")
        elif sep and key == "deadline":
            if not value.strip("|｜ "):
                continue
            got = _parse_deadline(value, message_day)
            problems.append(got) if isinstance(got, str) else deadlines.append(got)
        else:
            problems.append("a line does not start with Label: or Deadline:")
    if labels_seen > 1:
        problems.append("there is more than one label")
    if not labels_seen and (deadlines or problems):
        problems.append("the label is missing")
    if label == "skip" and deadlines:
        problems.append("it is marked Skip but has a deadline")
    return label, deadlines, problems


def read_back(sheet: Path, db_path: Path, gold: Path, *, save: bool) -> Report:
    """Check the filled file and, with save, add the clear answers to the gold file. Existing lines stay as they are."""
    text = sheet.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    messages = {m["raw_item_id"]: m for m in load_messages(db_path)[0]}
    labelled = load_labeled_ids(gold)
    report, records, done = Report(), [], set()
    blocks = [(int(m[1]), int(m[2]), m[3], m[4]) for m in _ANSWER.finditer(text)]
    headings = {int(n) for n in _HEADING.findall(text)}
    for n in sorted(headings - {b[0] for b in blocks}):
        report.problems.append(f"Message {n}: its hidden answer marks were changed, so it can't be read")
    for n, rid, digest, block in blocks:
        where = f"Message {n}"
        if rid in done:
            report.problems.append(f"{where}: it is in the file twice, only the first one was read")
            continue
        done.add(rid)
        item = messages.get(rid)
        day = None
        if item:
            try:
                day = datetime.fromisoformat(item["fetched_at"].replace("Z", "+00:00")).date()
            except ValueError:
                pass
        label, deadlines, problems = parse_answer(block, day)
        if label is None and not problems:
            report.blank += 1
        elif rid in labelled:
            report.already += 1
        elif problems:
            report.problems += [f"{where}: {p}" for p in problems]
        elif label == "skip":
            report.skipped += 1
        elif item is None or _digest(item["raw_text"]) != digest:
            report.problems.append(f"{where}: the app no longer has this message")
        else:
            report.clear += 1
            report.deadlines += len(deadlines)
            records.append(build_gold_record(item, label, deadlines))
    if not blocks and not headings:
        report.problems.append("No messages were found in the file")
    if save and records:
        old = gold.read_bytes() if gold.exists() else b""
        gold.parent.mkdir(parents=True, exist_ok=True)
        with gold.open("ab") as fh:
            lead = b"\n" if old and not old.endswith(b"\n") else b""
            fh.write(lead + "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode("utf-8"))
        report.saved = len(records)
    return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Label real messages in one Markdown file (stays on this PC)")
    p.add_argument("action", choices=("make", "check", "save"))
    p.add_argument("--db", type=Path, default=DB)
    p.add_argument("--gold", type=Path, default=GOLD)
    p.add_argument("--file", type=Path, default=SHEET)
    args = p.parse_args(argv)
    if args.action == "make":
        messages, left_out = load_messages(args.db, exclude=load_labeled_ids(args.gold))
        if not messages:
            print("Nothing left to label.")
            return 0
        try:
            with args.file.open("x", encoding="utf-8", newline="\n") as fh:  # never over a file with answers in it
                fh.write(render(messages))
        except FileExistsError:
            print(f"{args.file} already exists, so it was left alone. Rename or delete it first.")
            return 1
        print(f"Wrote {len(messages)} messages to {args.file} "
              f"({sum(m['deadline_words'] for m in messages)} with deadline words, first).")
        print(f"Left out: {left_out['copies']} exact copies, {left_out['own_reminders']} of your own reminders, "
              f"{left_out['no_text']} with no text left.")
        return 0
    if not args.file.exists():
        print(f"{args.file} does not exist. Run: python -m eval.label_md make")
        return 1
    r = read_back(args.file, args.db, args.gold, save=args.action == "save")
    print(f"Clear answers: {r.clear} ({r.deadlines} deadlines). Skipped: {r.skipped}. Blank: {r.blank}. "
          f"Already labelled, not changed: {r.already}.")
    for line in r.problems:
        print(f"  Unclear: {line}")
    print(f"Saved {r.saved} to {args.gold}." if args.action == "save" else "Nothing was saved (check only).")
    return 1 if r.problems else 0


if __name__ == "__main__":
    sys.exit(main())
