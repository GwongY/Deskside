"""Unified synthetic data maker CLI for `agent`, `apps`, `mail`, and `chat` LoRA experts.

Default mode is `--dry-run` (computes exact scenario counts, token estimates, and USD credit
estimates without calling any API). Pass `--send` only when the owner is ready to call the
Adaption Responses API (requires `ADAPTION_API_KEY` and a clean `training/snapshot.json`).

Usage:
    .venv\\Scripts\\python training\\make_examples.py --expert agent --dry-run
    .venv\\Scripts\\python training\\make_examples.py --expert all --dry-run
    .venv\\Scripts\\python training\\make_examples.py --expert agent --send --pilot 300 --concurrency 12 --max-credits 400
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.expert_holdout.fingerprint import compute_fingerprints  # noqa: E402
from eval.expert_holdout.overlap import (  # noqa: E402
    check_no_overlap,
    format_overlap_summary,
    index_candidate_items,
    load_existing_eval_index,
)
from training.adaption_client import (  # noqa: E402
    DEFAULT_MAX_CREDITS,
    DEFAULT_MODEL,
    FALLBACK_MODEL,
    CreditLedger,
    approx_tokens,
    estimate_cost_usd,
)
from training.provenance import assert_synthetic_provenance  # noqa: E402
from training.scenarios.agent import (  # noqa: E402
    AGENT_MAX_EXAMPLES,
    APPS_MAX_EXAMPLES,
    build_agent_examples,
    build_apps_examples,
)

DATA_ROOT = ROOT / "training" / "data_experts"
LEDGER_PATH = DATA_ROOT / "credit_ledger.json"
ALL_EXPERTS = ("agent", "apps", "mail", "chat")


def _build_for_expert(expert: str, *, pilot: int | None = None, seed: int = 20261229) -> list[dict[str, Any]]:
    if expert == "agent":
        return build_agent_examples(count=pilot or AGENT_MAX_EXAMPLES, seed=seed)
    if expert == "apps":
        return build_apps_examples(count=pilot or APPS_MAX_EXAMPLES, seed=seed)
    if expert == "mail":
        from training.scenarios.mail import MAIL_MAX_EXAMPLES, build_mail_examples

        return build_mail_examples(count=pilot or MAIL_MAX_EXAMPLES, seed=seed)
    if expert == "chat":
        from training.scenarios.chat import CHAT_MAX_EXAMPLES, build_chat_examples

        return build_chat_examples(count=pilot or CHAT_MAX_EXAMPLES, seed=seed)
    raise ValueError(f"Unknown expert: {expert}")


def estimate_dry_run(expert: str, examples: list[dict[str, Any]], *, model: str = DEFAULT_MODEL) -> dict[str, Any]:
    in_tok = 0
    out_tok = 0
    for ex in examples:
        for m in ex.get("messages", []):
            in_tok += approx_tokens(str(m.get("content", "")))
        out_tok += approx_tokens(str(ex.get("assistant", "")))
    cost_default = estimate_cost_usd(model, in_tok, out_tok)
    cost_fallback = estimate_cost_usd(FALLBACK_MODEL, in_tok, out_tok)
    by_group = Counter(ex.get("family_group") or ex.get("step") or ex.get("job") or "all" for ex in examples)
    return {
        "expert": expert,
        "count": len(examples),
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "est_usd_default": round(cost_default, 4),
        "est_usd_fallback": round(cost_fallback, 4),
        "default_model": model,
        "fallback_model": FALLBACK_MODEL,
        "by_group": dict(sorted(by_group.items())),
    }


def write_expert_dataset(
    expert: str,
    examples: list[dict[str, Any]],
    *,
    out_root: Path = DATA_ROOT,
    dev_ratio: float = 0.08,
    check_overlap: bool = True,
) -> dict[str, Any]:
    """Write `train.jsonl`, `dev.jsonl`, and `manifest.json` after provenance & overlap checks."""
    out_dir = out_root / expert
    assert_synthetic_provenance(out_dir, {"label": "simulated", "expert": expert})

    if check_overlap:
        ref = load_existing_eval_index(ROOT)
        hits = check_no_overlap(examples, ref, prefix=f"train/{expert}")
        if sum(len(v) for v in hits.values()) > 0:
            raise RuntimeError(f"Overlap between train/{expert} and existing eval:\n{format_overlap_summary(hits)}")
        holdout_file = ROOT / "eval" / "expert_holdout" / "data" / f"{expert}.jsonl"
        if holdout_file.exists():
            h_rows = [json.loads(ln) for ln in holdout_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
            h_idx = index_candidate_items(h_rows, prefix=f"holdout/{expert}")
            h_hits = check_no_overlap(examples, h_idx, prefix=f"train/{expert}")
            if sum(len(v) for v in h_hits.values()) > 0:
                raise RuntimeError(f"Overlap between train/{expert} and holdout/{expert}:\n{format_overlap_summary(h_hits)}")

    n_dev = max(1, int(round(len(examples) * dev_ratio))) if len(examples) >= 10 else 0
    dev_rows = examples[:n_dev]
    train_rows = examples[n_dev:]

    out_dir.mkdir(parents=True, exist_ok=True)
    for fname, rows in (("train.jsonl", train_rows), ("dev.jsonl", dev_rows)):
        with (out_dir / fname).open("w", encoding="utf-8", newline="\n") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    manifest = {
        "label": "simulated",
        "expert": expert,
        "fingerprints": compute_fingerprints(),
        "train_count": len(train_rows),
        "dev_count": len(dev_rows),
        "total_kept": len(examples),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synthetic training data maker for LoRA experts [Simulated]")
    parser.add_argument("--expert", choices=(*ALL_EXPERTS, "all"), default="agent")
    parser.add_argument("--dry-run", action="store_true", default=True, help="Estimate tokens & credits without API calls (default)")
    parser.add_argument("--send", action="store_true", help="Call Adaption Responses API (requires ADAPTION_API_KEY and clean snapshot)")
    parser.add_argument("--pilot", type=int, default=None, help="Cap scenario count for a pilot run (e.g. 300)")
    parser.add_argument("--concurrency", type=int, default=12)
    parser.add_argument("--max-credits", type=float, default=DEFAULT_MAX_CREDITS)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--write-local", action="store_true", help="Write local scripted datasets without external API calls")
    parser.add_argument("--out", type=Path, default=DATA_ROOT)
    args = parser.parse_args(argv)

    experts = list(ALL_EXPERTS) if args.expert == "all" else [args.expert]
    if args.send:
        from training.snapshot import verify_snapshot_for_live_run

        verify_snapshot_for_live_run()
        ledger = CreditLedger(LEDGER_PATH, max_credits=args.max_credits)
        ledger.load()
        ledger.check_budget(0.0)

    report: list[dict[str, Any]] = []
    total_usd_default = 0.0
    total_usd_fallback = 0.0
    for exp in experts:
        examples = _build_for_expert(exp, pilot=args.pilot)
        est = estimate_dry_run(exp, examples)
        total_usd_default += est["est_usd_default"]
        total_usd_fallback += est["est_usd_fallback"]
        if args.write_local:
            est["manifest"] = write_expert_dataset(exp, examples, out_root=args.out)
        report.append(est)

    print(
        json.dumps(
            {
                "mode": "send" if args.send else "dry_run",
                "max_credits": args.max_credits,
                "concurrency": args.concurrency,
                "total_est_usd_default": round(total_usd_default, 4),
                "total_est_usd_fallback": round(total_usd_fallback, 4),
                "experts": report,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
