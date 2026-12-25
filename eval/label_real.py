"""Fast local terminal CLI to build a git-ignored real-mail gold answer key.

Reads data/secretary.db read-only and writes eval/real_gold.jsonl (git-ignored). Run by the
owner only: the labels are the [Real] answer key, so they must come from a person.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from secretary.store import account_vault


def load_labeled_ids(gold_path: Path) -> set[int]:
    if not gold_path.exists():
        return set()
    seen: set[int] = set()
    with gold_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            seen.add(int(json.loads(line)["raw_item_id"]))
    return seen


def open_readonly(db_path: Path) -> sqlite3.Connection:
    """The app's database, read-only, with vault_body() so that text kept in the account vaults can be read."""
    conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    account_vault.register(conn, db_path)
    return conn


def main() -> None:
    p = argparse.ArgumentParser(description="Label real PolyU emails from local SQLite for honest [Real] eval")
    p.add_argument("--db", required=True)
    p.add_argument("--out", default="eval/real_gold.jsonl")
    p.add_argument("--limit", type=int, default=40)
    args = p.parse_args()

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    seen = load_labeled_ids(out_path)

    conn = open_readonly(Path(args.db))
    rows = conn.execute(
        "SELECT id, fetched_at, title, vault_body(id, body_text) AS body_text FROM raw_item"
        " WHERE label = 'real' ORDER BY id DESC"
    ).fetchall()
    conn.close()

    todo = [r for r in rows if int(r["id"]) not in seen][: args.limit]
    if not todo:
        print(f"[label] Nothing left to label ({len(seen)} already in {out_path}).")
        return

    print(f"[label] {len(todo)} unlabeled real messages queued (already labeled: {len(seen)}). Type 'q' to quit.\n")
    labeled_now = 0

    for row in todo:
        rid = int(row["id"])
        title = (row["title"] or "").strip()
        body = (row["body_text"] or "").strip()
        raw_text = f"Subject: {title}\n\n{body}"

        print("=" * 80)
        print(f"raw_item.id={rid} | fetched_at={row['fetched_at']}")
        print(raw_text[:1800] + ("\n...[truncated preview]..." if len(raw_text) > 1800 else ""))
        print("-" * 80)

        triage = input("Triage [a=academic_critical / o=opportunity / k=keep / n=noise / s=skip / q=quit]: ").strip().lower()
        if triage == "q":
            break
        if triage == "s":
            continue
        triage_map = {"a": "academic_critical", "o": "opportunity", "k": "keep", "n": "noise"}
        decision = triage_map.get(triage, "keep")

        gold_deadlines: list[dict] = []
        while True:
            due = input("Add dated deadline/event? Enter ISO date (e.g. 2026-12-15T23:59:00+08:00 or 2026-12-15), or Enter to finish: ").strip()
            if not due:
                break
            course = input("  Course code (optional, e.g. ABCT2326): ").strip() or None
            time_known = ("T" in due) and (input("  Explicit clock time stated in mail? [y/N]: ").strip().lower() == "y")
            d_title = input("  Short task title: ").strip() or title[:80]
            gold_deadlines.append(
                {"title": d_title, "course": course, "due_at": due, "time_known": time_known}
            )

        record = {
            "raw_item_id": rid,
            "sent_at": row["fetched_at"],
            "raw_text": raw_text,
            "gold_triage": decision,
            "gold_deadlines": gold_deadlines,
        }
        with out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        labeled_now += 1
        print(f"[saved] id={rid} triage={decision} deadlines={len(gold_deadlines)}\n")

    print(f"[done] Labeled {labeled_now} items. Total gold set: {len(seen) + labeled_now} ({out_path})")


if __name__ == "__main__":
    main()
