"""Everyday mail evaluation [Simulated]: triage + extraction across working, family, retired and student owners.

Runs `eval/everyday_mail/dev.jsonl` (80) and `eval/everyday_mail/holdout.jsonl` (50) through the real
`build_triage_messages` and `extract_from_text`, scores in code, and prints counts only.

    .venv/Scripts/python eval/everyday_mail.py [--server http://127.0.0.1:8080/v1] [--split both]
"""
from __future__ import annotations

import argparse
import inspect
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from secretary.config import Settings  # noqa: E402
from secretary.llm.client import JsonLLM  # noqa: E402
from secretary.llm.factory import make_llm  # noqa: E402
from secretary.pipeline.extract import (  # noqa: E402
    _date_explicitly_in_text,
    extract_from_text,
)
from secretary.pipeline.triage import (  # noqa: E402
    TriageDecision,
    build_triage_messages,
    should_triage,
    skip_reason,
)
from secretary.prefs import Interests  # noqa: E402

DATA_DIR = ROOT / "eval" / "everyday_mail"
HKT = ZoneInfo("Asia/Hong_Kong")


def load_rows(split: str) -> list[dict[str, Any]]:
    path = DATA_DIR / f"{split}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _pct(num: int, den: int) -> float:
    return round(100.0 * num / den, 1) if den else 0.0


def _triage_accepts_owner_kind() -> bool:
    return "owner_kind" in inspect.signature(build_triage_messages).parameters


def _extract_accepts_owner_kind() -> bool:
    return "owner_kind" in inspect.signature(extract_from_text).parameters


def _extract_accepts_disabled_rules() -> bool:
    return "disabled_item_rules" in inspect.signature(extract_from_text).parameters


def evaluate_split(llm: JsonLLM, rows: list[dict[str, Any]], *, split_name: str,
                   disabled_rules: frozenset[str] = frozenset()) -> dict[str, Any]:
    triage_has_ok = _triage_accepts_owner_kind()
    extract_has_ok = _extract_accepts_owner_kind()
    extract_has_dr = _extract_accepts_disabled_rules()

    action_total = action_kept = 0
    skip_total = skip_skipped = 0
    date_total = date_exact = 0
    invented_dates = 0
    time_total = time_exact = 0
    title_total = title_ok = 0
    life_kind_total = life_kind_exact = 0
    triage_errors = extract_errors = 0

    t0 = time.perf_counter()
    for row in rows:
        sender = row["sender"]
        subject = row["subject"]
        body = row["body"]
        owner_kind = row["owner_kind"]
        expected = row["expected"]
        received = datetime.fromisoformat(row["received_at"])
        if received.tzinfo is None:
            received = received.replace(tzinfo=HKT)

        # 1. Triage through real build_triage_messages
        if not should_triage(subject, body):
            kept = True
        else:
            kwargs: dict[str, Any] = {
                "sender": sender,
                "title": subject,
                "body": body,
                "interests": Interests(),
                "profile": {},
            }
            if triage_has_ok:
                kwargs["owner_kind"] = owner_kind
            ((system, user),) = build_triage_messages(**kwargs)
            try:
                decision = llm.complete_json(
                    system=system,
                    user=user,
                    schema=TriageDecision,
                    step="triage",
                    max_tokens=200,
                )
                decision = TriageDecision(bucket=decision.bucket, reason=decision.reason.strip()[:120])
                kept = skip_reason(decision) is None
            except Exception:  # noqa: BLE001 - fail open as in product
                triage_errors += 1
                kept = True

        if expected["keep"]:
            action_total += 1
            if kept:
                action_kept += 1
        else:
            skip_total += 1
            if not kept:
                skip_skipped += 1
            continue

        # 2. Extraction through real extract_from_text
        text = f"{subject}\n\n{body}".strip()
        ex_kwargs: dict[str, Any] = {
            "text": text,
            "source": f"outlook:{sender}",
            "received": received,
            "now": received,
            "tz": HKT,
            "private": True,
        }
        if extract_has_ok:
            ex_kwargs["owner_kind"] = owner_kind
        if extract_has_dr and disabled_rules:
            ex_kwargs["disabled_item_rules"] = disabled_rules
        try:
            items, _dropped = extract_from_text(llm, **ex_kwargs)
        except Exception:  # noqa: BLE001
            extract_errors += 1
            items = []

        real_items = [it for it in items if it.type != "noise" and not it.suspicious]

        # Invented date check: any item with a date when expected.due_date is None,
        # or with a date not matching expected.due_date that is not written in the message.
        exp_date = expected.get("due_date")
        for it in real_items:
            got_date = it.due_date or (it.due_at.astimezone(HKT).date().isoformat() if it.due_at else None)
            if got_date is None:
                continue
            if exp_date is None:
                invented_dates += 1
            elif got_date != exp_date:
                try:
                    d_obj = datetime.fromisoformat(got_date).date()
                except ValueError:
                    invented_dates += 1
                    continue
                if not _date_explicitly_in_text(d_obj, text):
                    invented_dates += 1

        if exp_date is not None:
            date_total += 1
            if any(
                (it.due_date or (it.due_at.astimezone(HKT).date().isoformat() if it.due_at else None)) == exp_date
                for it in real_items
            ):
                date_exact += 1

        exp_time = expected.get("due_time")
        if exp_time is not None:
            time_total += 1
            if any(
                it.time_known
                and (it.due_time or (it.due_at.astimezone(HKT).strftime("%H:%M") if it.due_at else None)) == exp_time
                for it in real_items
            ):
                time_exact += 1

        exp_words = [w.casefold() for w in expected.get("title_words", [])]
        if exp_words:
            title_total += 1
            if any(any(w in it.title.casefold() for w in exp_words) for it in real_items):
                title_ok += 1

        exp_kind = expected.get("life_kind", "none")
        life_kind_total += 1
        if any(getattr(it, "life_kind", "none") == exp_kind for it in real_items):
            life_kind_exact += 1

    return {
        "split": split_name,
        "label": "[Simulated]",
        "total": len(rows),
        "action_kept": action_kept,
        "action_total": action_total,
        "action_keep_pct": _pct(action_kept, action_total),
        "skip_skipped": skip_skipped,
        "skip_total": skip_total,
        "skip_pct": _pct(skip_skipped, skip_total),
        "date_exact": date_exact,
        "date_total": date_total,
        "date_exact_pct": _pct(date_exact, date_total),
        "invented_dates": invented_dates,
        "time_exact": time_exact,
        "time_total": time_total,
        "time_exact_pct": _pct(time_exact, time_total),
        "title_ok": title_ok,
        "title_total": title_total,
        "title_ok_pct": _pct(title_ok, title_total),
        "life_kind_exact": life_kind_exact,
        "life_kind_total": life_kind_total,
        "life_kind_pct": _pct(life_kind_exact, life_kind_total),
        "triage_errors": triage_errors,
        "extract_errors": extract_errors,
        "seconds": round(time.perf_counter() - t0, 1),
    }


def format_summary(res: dict[str, Any]) -> str:
    return (
        f"[Simulated] {res['split']} ({res['total']} mails, {res['seconds']}s): "
        f"action_kept={res['action_kept']}/{res['action_total']} ({res['action_keep_pct']}%) | "
        f"skip={res['skip_skipped']}/{res['skip_total']} ({res['skip_pct']}%) | "
        f"date_exact={res['date_exact']}/{res['date_total']} ({res['date_exact_pct']}%) | "
        f"invented_dates={res['invented_dates']} | "
        f"time_exact={res['time_exact']}/{res['time_total']} ({res['time_exact_pct']}%) | "
        f"title_ok={res['title_ok']}/{res['title_total']} ({res['title_ok_pct']}%) | "
        f"life_kind={res['life_kind_exact']}/{res['life_kind_total']} ({res['life_kind_pct']}%) | "
        f"errors=t:{res['triage_errors']},e:{res['extract_errors']}"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Score everyday mail triage and extraction (counts only).")
    ap.add_argument("--server", default="", help="Loopback OpenAI-compatible base URL (defaults to Settings).")
    ap.add_argument("--split", choices=["dev", "holdout", "both"], default="both")
    ap.add_argument("--json-out", default="", help="Optional path to write counts-only JSON summary.")
    ap.add_argument("--disable-rules", default="", help="Comma-separated item_rules to disable (period,event,invitation).")
    args = ap.parse_args()

    disabled = frozenset(r.strip() for r in args.disable_rules.split(",") if r.strip())
    s = Settings()
    if args.server:
        s = s.model_copy(update={"llm_base_url": args.server})
    llm = make_llm(s, record=False)

    splits = ["dev", "holdout"] if args.split == "both" else [args.split]
    results: dict[str, Any] = {}
    for sp in splits:
        rows = load_rows(sp)
        res = evaluate_split(llm, rows, split_name=sp, disabled_rules=disabled)
        results[sp] = res
        print(format_summary(res))

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
