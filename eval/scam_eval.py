"""Evaluate scam detection on eval/everyday_scams.jsonl across three methods:
1. Old word lists alone (`safety.phishing.assess_message`)
2. Local AI alone (`pipeline.scam_check.check_message(..., include_facts=False)`)
3. Local AI with message facts (`pipeline.scam_check.check_message(..., include_facts=True)`)

Never leaks held-out messages into training data: `--export-dev-training` exports ONLY `split == 'dev'`.
Every number printed comes from a real run and is labelled `[Simulated]`.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from secretary.config import Settings
from secretary.llm.factory import make_llm
from secretary.pipeline import scam_check
from secretary.safety import phishing

DATASET_PATH = ROOT / "eval" / "everyday_scams.jsonl"


def load_dataset(path: Path = DATASET_PATH) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def word_list_verdict(row: dict[str, Any]) -> str:
    ws = phishing.assess_message(
        row.get("sender", ""),
        row.get("subject", ""),
        row.get("body", ""),
        row.get("meta") or {},
    )
    if not ws:
        return "no_signs"
    top = ws[0].severity
    if top == phishing.HIGH:
        return "scam"
    if top == phishing.MEDIUM:
        return "careful"
    return "no_signs"


def score_predictions(rows: list[dict[str, Any]], verdicts: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for split in ("dev", "holdout"):
        scam_rows = [(r, v) for r, v in zip(rows, verdicts) if r["split"] == split and r["label"] == "scam"]
        honest_rows = [(r, v) for r, v in zip(rows, verdicts) if r["split"] == split and r["label"] == "honest"]
        out[split] = {
            "scam_total": len(scam_rows),
            "scam_as_scam": sum(1 for _, v in scam_rows if v == "scam"),
            "scam_as_careful": sum(1 for _, v in scam_rows if v == "careful"),
            "scam_caught": sum(1 for _, v in scam_rows if v in ("scam", "careful")),
            "scam_missed": sum(1 for _, v in scam_rows if v not in ("scam", "careful")),
            "scam_not_checked": sum(1 for _, v in scam_rows if v == "not_checked"),
            "honest_total": len(honest_rows),
            "honest_as_scam": sum(1 for _, v in honest_rows if v == "scam"),
            "honest_as_careful": sum(1 for _, v in honest_rows if v == "careful"),
            "honest_clean": sum(1 for _, v in honest_rows if v == "no_signs"),
            "honest_not_checked": sum(1 for _, v in honest_rows if v == "not_checked"),
            "missed_ids": [r["id"] for r, v in scam_rows if v not in ("scam", "careful")],
            "false_positive_ids": [r["id"] for r, v in honest_rows if v in ("scam", "careful")],
        }
    return out


def _check_single_holdout(ai_holdout: dict[str, Any], wordlist_holdout: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if ai_holdout["scam_caught"] < 27:
        failures.append(f"scam_caught {ai_holdout['scam_caught']}/30 < 27")
    if ai_holdout["scam_as_scam"] < 23:
        failures.append(f"scam_as_scam {ai_holdout['scam_as_scam']}/30 < 23")
    if ai_holdout["honest_as_scam"] > 1:
        failures.append(f"honest_as_scam {ai_holdout['honest_as_scam']}/30 > 1")
    if ai_holdout["honest_as_careful"] > 4:
        failures.append(f"honest_as_careful {ai_holdout['honest_as_careful']}/30 > 4")
    if ai_holdout["scam_caught"] < wordlist_holdout["scam_caught"]:
        failures.append(f"scam_caught {ai_holdout['scam_caught']} < wordlists {wordlist_holdout['scam_caught']}")
    return failures


def check_holdout_gate(
    ai_holdout: dict[str, Any] | list[dict[str, Any]],
    wordlist_holdout: dict[str, Any],
) -> tuple[bool, list[str]]:
    """Gate required to merge AI scam check to main (held-out split: 30 scams, 30 honest).

    Accepts a single holdout score dict or a list of per-run holdout score dicts;
    every run must pass every limit.
    """
    runs = [ai_holdout] if isinstance(ai_holdout, dict) else list(ai_holdout)
    if not runs:
        return False, ["no holdout runs provided"]
    failures: list[str] = []
    multi = len(runs) > 1
    for idx, run_scores in enumerate(runs, start=1):
        for msg in _check_single_holdout(run_scores, wordlist_holdout):
            failures.append(f"run {idx}: {msg}" if multi else msg)
    return (len(failures) == 0), failures


_REQUIRED_TARGET_FIELDS = ("verdict", "pretends_to_be", "wants", "reason", "quote")


def _validate_real_dev_targets(dev_rows: list[dict[str, Any]]) -> None:
    """Refuse to export synthetic/placeholder training targets."""
    if not dev_rows:
        raise ValueError("Refusing to export dev training data: no dev rows found.")
    scam_reasons: set[str] = set()
    scam_count = 0
    for r in dev_rows:
        target = r.get("target")
        if not isinstance(target, dict) or not all(k in target for k in _REQUIRED_TARGET_FIELDS):
            raise ValueError(
                f"Refusing to export dev training data: row {r.get('id', '?')} has no real per-message target "
                f"(expected 'target' with {', '.join(_REQUIRED_TARGET_FIELDS)})."
            )
        reason = str(target.get("reason") or "").strip()
        if not reason:
            raise ValueError(f"Refusing to export dev training data: row {r.get('id', '?')} has an empty target reason.")
        if r.get("label") == "scam":
            scam_count += 1
            scam_reasons.add(reason)
            quote = str(target.get("quote") or "").strip()
            src = "\n".join(x for x in (r.get("sender", ""), r.get("subject", ""), r.get("body", "")) if x)
            if not quote or not scam_check.quote_in_message(quote, src):
                raise ValueError(
                    f"Refusing to export dev training data: scam row {r.get('id', '?')} lacks a verified quote in the message."
                )
    if scam_count >= 2 and len(scam_reasons) < max(2, scam_count // 2):
        raise ValueError(
            "Refusing to export dev training data: scam target reasons are duplicated/placeholder rather than real per-message answers."
        )


def export_dev_training(rows: list[dict[str, Any]], out_path: Path) -> int:
    """Save ONLY `split == 'dev'` rows in LLaMA-Factory ShareGPT training format.

    Refuses to write unless every dev row carries real per-message target answers.
    Holdout is never exported.
    """
    from secretary.safety.message_facts import collect_facts

    dev_rows = [r for r in rows if r.get("split") == "dev"]
    _validate_real_dev_targets(dev_rows)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with out_path.open("w", encoding="utf-8", newline="\n") as f:
        for r in dev_rows:
            facts = collect_facts(r.get("sender", ""), r.get("subject", ""), r.get("body", ""), r.get("meta") or {})
            user_text = scam_check._build_user_prompt(
                r.get("sender", ""), r.get("subject", ""), r.get("body", ""), facts, include_facts=True,
            )
            t = r["target"]
            target = {
                "pretends_to_be": t["pretends_to_be"],
                "wants": t["wants"],
                "quote": t["quote"],
                "reason": t["reason"],
                "verdict": t["verdict"],
            }
            example = {
                "id": r["id"],
                "split": "dev",
                "conversations": [
                    {"from": "system", "value": scam_check.SCAM_SYSTEM_PROMPT},
                    {"from": "human", "value": user_text},
                    {"from": "gpt", "value": json.dumps(target, ensure_ascii=False)},
                ],
            }
            f.write(json.dumps(example, ensure_ascii=False) + "\n")
            count += 1
    return count


def run_eval(*, offline: bool = False, runs: int = 1, export_dev: Path | None = None) -> dict[str, Any]:
    rows = load_dataset()
    t0 = time.perf_counter()
    wl_verdicts = [word_list_verdict(r) for r in rows]
    wl_sec = (time.perf_counter() - t0) / max(1, len(rows))
    wl_scores = score_predictions(rows, wl_verdicts)

    report: dict[str, Any] = {
        "label": "[Simulated]",
        "dataset": str(DATASET_PATH),
        "total": len(rows),
        "wordlists": {"scores": wl_scores, "sec_per_msg": round(wl_sec, 6)},
    }

    if export_dev is not None:
        report["exported_dev_training"] = export_dev_training(rows, export_dev)

    if offline:
        return report

    settings = Settings()
    llm = make_llm(settings)

    for mode, include_facts in (("ai_alone", False), ("ai_with_facts", True)):
        mode_runs = []
        for run_idx in range(runs):
            t1 = time.perf_counter()
            verdicts: list[str] = []
            for r in rows:
                res = scam_check.check_message(
                    llm,
                    sender=r.get("sender", ""),
                    subject=r.get("subject", ""),
                    body=r.get("body", ""),
                    meta=r.get("meta") or {},
                    include_facts=include_facts,
                )
                verdicts.append(res.verdict)
            elapsed = time.perf_counter() - t1
            mode_runs.append({
                "run": run_idx + 1,
                "scores": score_predictions(rows, verdicts),
                "sec_per_msg": round(elapsed / max(1, len(rows)), 3),
            })
        report[mode] = mode_runs

    passed, failures = check_holdout_gate(
        [run["scores"]["holdout"] for run in report["ai_with_facts"]],
        wl_scores["holdout"],
    )
    report["holdout_gate_passed"] = passed
    report["holdout_gate_failures"] = failures
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Evaluate scam detection on eval/everyday_scams.jsonl")
    ap.add_argument("--offline", action="store_true", help="Run only the old word lists (no LLM)")
    ap.add_argument("--runs", type=int, default=1, help="Number of AI runs for stability check")
    ap.add_argument("--export-dev-training", type=Path, default=None, help="Export dev split to JSONL")
    args = ap.parse_args()
    rep = run_eval(offline=args.offline, runs=args.runs, export_dev=args.export_dev_training)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
