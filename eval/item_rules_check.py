"""Does the date reading in pipeline/extract.py leave true deadlines alone? No model: each gold deadline is given to it as if the
model had read it correctly, and must come back unchanged. Prints [Simulated] counts; writes nothing.

    python -m eval.item_rules_check [file.jsonl]     # rows with raw_text and gold_deadlines"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from secretary.pipeline import extract, item_rules

TZ = ZoneInfo("Asia/Hong_Kong")
DEFAULT = Path(__file__).parent / "campus_bench" / "deadlines.jsonl"


def check(path: Path) -> tuple[int, list[str]]:
    total, changed = 0, []
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line) if line.strip() else {}
        text = row.get("raw_text") or ""
        for gold in row.get("gold_deadlines") or []:
            if not gold.get("due_at"):
                continue
            total += 1
            due = datetime.fromisoformat(gold["due_at"])
            due = due if due.tzinfo else due.replace(tzinfo=TZ)
            lines = [x for x in text.splitlines() if x.strip()]
            dated = [x for x in lines if any(re.search(p, x, re.I) for p in item_rules.date_patterns(due.astimezone(TZ).date()))]
            quote = next((x for x in dated if not x.startswith("Subject")), (dated or lines or [""])[-1])
            item = extract.ExtractedItem(type="deadline", title=gold.get("title") or "?", evidence_quote=quote)
            _, got, _ = extract._date_of_period(item, due, True, text=text, received=due - timedelta(days=7), tz=TZ)
            if got != due:
                changed.append(str(row.get("id") or total))
    return total, changed


if __name__ == "__main__":
    n, bad = check(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT)
    print(f"[Simulated] true deadlines: {n}, changed by the rules: {len(bad)} {' '.join(bad)}".rstrip())
