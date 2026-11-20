"""Interactive terminal review for real Outlook mails -> git-ignored eval/real_review.csv.

Opens the SQLite database read-only, reviews only the latest version of each real Outlook mail,
labels extracted items individually (y/n) plus missed items, and stores counts only (no titles or text).
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from secretary.store import repo

ROOT = Path(__file__).resolve().parent.parent
REAL_REVIEW_PATH = ROOT / "eval" / "real_review.csv"
TZ = ZoneInfo("Asia/Hong_Kong")

CSV_FIELDS = (
    "raw_item_id",
    "reviewed_at",
    "was_skipped",
    "skip_reason",
    "items_total",
    "items_correct",
    "items_missed",
    "skip_correct",
)


def load_reviewed_ids(path: Path = REAL_REVIEW_PATH) -> set[int]:
    if not path.exists():
        return set()
    with path.open("r", encoding="utf-8", newline="") as f:
        return {int(r["raw_item_id"]) for r in csv.DictReader(f) if r.get("raw_item_id")}


def append_review_row(path: Path, row: dict[str, object]) -> bool:
    """Append one review row unless `raw_item_id` was already recorded. Never writes titles/text."""
    raw_id = int(row["raw_item_id"])
    if raw_id in load_reviewed_ids(path):
        return False
    clean = {k: row.get(k, "") for k in CSV_FIELDS}
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow(clean)
    return True


def summarize_real_review(path: Path = REAL_REVIEW_PATH) -> dict[str, float | int | None] | None:
    """Compute item-level precision/recall/F1 and skip accuracy from eval/real_review.csv.

    Any rate with a zero denominator is None (never 1.0). Returns None if missing or empty.
    """
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return None

    items_total = 0
    items_correct = 0
    items_missed = 0
    skipped_total = 0
    wrongly_skipped = 0

    for r in rows:
        t = int(r.get("items_total") or 0)
        c = int(r.get("items_correct") or 0)
        m = int(r.get("items_missed") or 0)
        items_total += t
        items_correct += c
        items_missed += m

        was_skipped = str(r.get("was_skipped") or "").strip().lower() in ("1", "true", "y", "yes")
        if was_skipped:
            skipped_total += 1
            sc = str(r.get("skip_correct") or "").strip().lower()
            if sc == "n" or m > 0:
                wrongly_skipped += 1

    precision = (items_correct / items_total) if items_total > 0 else None
    denom_recall = items_correct + items_missed
    recall = (items_correct / denom_recall) if denom_recall > 0 else None
    if precision is not None and recall is not None and (precision + recall) > 0:
        f1: float | None = 2 * precision * recall / (precision + recall)
    else:
        f1 = None
    skip_precision = ((skipped_total - wrongly_skipped) / skipped_total) if skipped_total > 0 else None

    return {
        "mails_reviewed": len(rows),
        "items_total": items_total,
        "items_correct": items_correct,
        "items_missed": items_missed,
        "item_precision": precision,
        "item_recall": recall,
        "item_f1": f1,
        "skipped_total": skipped_total,
        "wrongly_skipped": wrongly_skipped,
        "skip_precision": skip_precision,
    }


def _ask_yn(prompt: str, input_fn=input) -> str:
    while True:
        ans = input_fn(prompt).strip().lower()
        if ans in ("y", "n", "s", "q"):
            return ans


def _ask_nonneg_int(prompt: str, input_fn=input) -> int | str:
    while True:
        ans = input_fn(prompt).strip().lower()
        if ans == "":
            return 0
        if ans in ("s", "q"):
            return ans
        if ans.isdigit():
            return int(ans)


def _fmt_due(row: sqlite3.Row, tz: ZoneInfo) -> str:
    if not row["due_at"]:
        return "no due date"
    local = datetime.fromisoformat(row["due_at"]).astimezone(tz)
    return local.strftime("%Y-%m-%d %H:%M") if row["time_known"] else local.strftime("%Y-%m-%d")


def run_cli(db_path: Path, out_path: Path = REAL_REVIEW_PATH, *, limit: int = 30,
            tz: ZoneInfo = TZ, input_fn=input, print_fn=print, since: datetime | None = None) -> int:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    saved = 0
    try:
        reviewed = load_reviewed_ids(out_path)
        mails = repo.latest_real_outlook_raw_items(conn, exclude_ids=reviewed, limit=limit, since=since)
        print_fn(f"{len(mails)} unreviewed real Outlook mail(s) ({len(reviewed)} already in {out_path}).")
        for idx, m in enumerate(mails, 1):
            sender = m["name"].split(":", 1)[-1]
            preview = " ".join((m["body_text"] or "").split())[:300]
            print_fn(f"\n[{idx}/{len(mails)}] raw#{m['id']} | From: {sender}")
            print_fn(f"Subject: {m['title']}")
            print_fn(f"Preview: {preview}")

            was_skipped = bool(m["filtered_reason"])
            items_total = 0
            items_correct = 0
            skip_correct = ""
            quit_now = False
            skip_mail = False

            if was_skipped:
                print_fn(f"SKIPPED ({m['filtered_reason']})")
                ans = _ask_yn("Was skipping right? [y/n/s=skip/q=quit]: ", input_fn)
                if ans == "q":
                    break
                if ans == "s":
                    continue
                skip_correct = ans
            else:
                items = repo.non_noise_items_for_raw(conn, int(m["id"]))
                items_total = len(items)
                if not items:
                    print_fn("EXTRACTED: (no non-noise items)")
                for n, it in enumerate(items, 1):
                    course = f"[{it['course']}] " if it["course"] else ""
                    print_fn(f"  {n}. [{it['type']}] {course}{it['title']} ({_fmt_due(it, tz)})")
                    ans = _ask_yn(f"     Item {n} correct? [y/n/s=skip/q=quit]: ", input_fn)
                    if ans == "q":
                        quit_now = True
                        break
                    if ans == "s":
                        skip_mail = True
                        break
                    if ans == "y":
                        items_correct += 1
                if quit_now:
                    break
                if skip_mail:
                    continue

            missed = _ask_nonneg_int("How many deadlines/events/opportunities did it MISS in this mail? [0]: ", input_fn)
            if missed == "q":
                break
            if missed == "s":
                continue

            if append_review_row(out_path, {
                "raw_item_id": int(m["id"]),
                "reviewed_at": repo.utc_iso(datetime.now(timezone.utc)),
                "was_skipped": 1 if was_skipped else 0,
                "skip_reason": m["filtered_reason"] or "",
                "items_total": items_total,
                "items_correct": items_correct,
                "items_missed": int(missed),
                "skip_correct": skip_correct,
            }):
                saved += 1

        summary = summarize_real_review(out_path)
        if summary:
            print_fn(f"\nSaved {saved} review(s). Total reviewed: {summary['mails_reviewed']}.")
    finally:
        conn.close()
    return saved


def main() -> None:
    p = argparse.ArgumentParser(description="Review real Outlook mails for honest [Real] eval metrics.")
    p.add_argument("--db", type=Path, default=ROOT / "data" / "secretary.db")
    p.add_argument("--out", type=Path, default=REAL_REVIEW_PATH)
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--since", help="only mail fetched on/after this local date, e.g. 2026-11-21 "
                                   "(the 9B became the model on 20 Nov; older mail was read by the 27B)")
    args = p.parse_args()
    since = datetime.fromisoformat(args.since).replace(tzinfo=TZ) if args.since else None
    run_cli(args.db, args.out, limit=args.limit, since=since)


if __name__ == "__main__":
    main()
