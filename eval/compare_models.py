"""Compare two local models on the same tests. Every number comes from a run of this script.

    python -m eval.compare_models run --tag 27b           --model <id> --ctx 4096
    python -m eval.compare_models run --tag qwen4-compact --model qwen4-35b-a3b-compact --ctx 32768 --reasoning none
    python -m eval.compare_models compare --base 27b --other qwen4-compact

`run` (needs that model loaded in Strata / local server):
  1. the full simulated eval (eval/runner.py) -> eval/report_<tag>.md   [Simulated]
  2. extraction on the real mail already in data/secretary.db, read-only   [Real]
     -> data/bench_<tag>.json (git-ignored). Only counts, timings and each item's
        (type, due time) are kept: no titles, quotes or mail text.
`compare` writes eval/model_comparison.md. Real mail has no answer key, so the real-mail
section reports *agreement with the base model*, not accuracy.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

from eval.runner import ROOT, run_eval_suite
from secretary.config import Settings
from secretary.llm.client import LLMClient
from secretary.pipeline.extract import extract_from_text

DATA = ROOT / "data"


def _real_mail(db_path: Path) -> list[sqlite3.Row]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            """SELECT r.id, r.title, r.body_text, r.fetched_at FROM raw_item r JOIN source s ON s.id = r.source_id
               WHERE s.kind = 'outlook' AND r.filtered_reason IS NULL
                 AND r.id = (SELECT MAX(id) FROM raw_item WHERE source_id = r.source_id
                             AND external_id = r.external_id)
               ORDER BY r.id""").fetchall()
    finally:
        conn.close()


def real_mail_pass(llm: LLMClient, settings: Settings, progress=print) -> dict:
    rows = _real_mail(settings.db_path)
    tz = settings.tz
    per_mail, latencies, errors = {}, [], 0
    for n, r in enumerate(rows, 1):
        text = r["title"] + "\n\n" + r["body_text"]
        received = datetime.fromisoformat(r["fetched_at"])
        t0 = time.perf_counter()
        try:
            items, _ = extract_from_text(llm, text=text, source="bench:real", received=received, now=received,
                                         tz=tz, chunk_tokens=settings.chunk_tokens)
        except Exception as e:  # noqa: BLE001 - type only: messages could quote mail text
            errors += 1
            per_mail[str(r["id"])] = {"error": type(e).__name__}
            continue
        latencies.append(time.perf_counter() - t0)
        sigs = [[i.type, i.due_at.astimezone(tz).strftime("%Y-%m-%d %H:%M") if i.due_at else None, i.time_known]
                for i in items if i.type != "noise"]
        per_mail[str(r["id"])] = {"items": sorted(sigs, key=lambda s: (s[0], s[1] or "", s[2]))}
        progress(f"  real mail {n}/{len(rows)}")
    return {"mails": len(rows), "errors": errors, "per_mail": per_mail,
            "latency_median": statistics.median(latencies) if latencies else None,
            "latency_p90": sorted(latencies)[int(0.9 * (len(latencies) - 1))] if latencies else None,
            "latency_total": sum(latencies)}


def cmd_run(args) -> None:
    settings = Settings(llm_model=args.model, llm_context_tokens=args.ctx, llm_reasoning_effort=args.reasoning)
    llm = LLMClient(settings.llm_base_url, settings.llm_model, settings.llm_timeout_s,
                    reasoning_effort=settings.llm_reasoning_effort)
    say = lambda m: print(m, file=sys.stderr)  # noqa: E731
    path = DATA / f"bench_{args.tag}.json"
    DATA.mkdir(exist_ok=True)
    if args.real_only:  # reuse the simulated results of an earlier run of the same tag
        out = json.loads(path.read_text(encoding="utf-8"))
    else:
        suite = run_eval_suite(llm, settings, runs=args.runs,
                               report_path=ROOT / "eval" / f"report_{args.tag}.md", progress=say)
        out = {"tag": args.tag, "model": args.model, "ctx": args.ctx, "reasoning": args.reasoning or "default",
               "ran_at": datetime.now(settings.tz).isoformat(),
               "metrics": [{"name": m.name, "value": m.value, "unit": m.unit, "passed": m.passed,
                            "shown": m.fmt(m.value)} for m in suite["metrics"]],
               "extraction_errors": (suite["extraction"] or {}).get("errors")}
        path.write_text(json.dumps(out, indent=1), encoding="utf-8")  # saved before the slow real pass
    say("Real mail pass…")
    out["real"] = real_mail_pass(llm, settings, progress=say)
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    for m in out["metrics"]:
        print(f"{m['name']}: {m['shown']} ({'PASS' if m['passed'] else 'FAIL' if m['passed'] is False else 'n/a'})")
    real = out["real"]
    med = f"{real['latency_median']:.2f} s" if real["latency_median"] is not None else "n/a"
    print(f"real mail: {real['mails']} mails, {real['errors']} errors, median {med}")


def agreement(base: dict, other: dict) -> dict:
    same_mail = dated_base = dated_hit = dated_other = 0
    compared = 0
    for mail_id, b in base["per_mail"].items():
        o = other["per_mail"].get(mail_id)
        if not o or "items" not in b or "items" not in o:
            continue
        compared += 1
        same_mail += b["items"] == o["items"]
        bd = {(t, d) for t, d, _ in b["items"] if d}
        od = {(t, d) for t, d, _ in o["items"] if d}
        dated_base += len(bd)
        dated_other += len(od)
        dated_hit += len(bd & od)
    return {"compared": compared, "same_mail": same_mail, "dated_base": dated_base,
            "dated_other": dated_other, "dated_hit": dated_hit}


def _pct(a: int, b: int) -> str:
    return f"{a / b:.0%} ({a}/{b})" if b else "n/a"


def cmd_compare(args) -> None:
    base = json.loads((DATA / f"bench_{args.base}.json").read_text(encoding="utf-8"))
    other = json.loads((DATA / f"bench_{args.other}.json").read_text(encoding="utf-8"))
    names = [m["name"] for m in base["metrics"]]
    om = {m["name"]: m for m in other["metrics"]}
    lines = [
        "# Model comparison",
        "",
        f"**Generated** by `python -m eval.compare_models compare` from runs on "
        f"{base['ran_at'][:16]} ({args.base}) and {other['ran_at'][:16]} ({args.other}). Nothing typed by hand.",
        "",
        f"- **{args.base}:** `{base['model']}`, context {base['ctx']}, reasoning {base.get('reasoning', 'default')}",
        f"- **{args.other}:** `{other['model']}`, context {other['ctx']}, reasoning {other.get('reasoning', 'default')}",
        "",
        "## 1. Simulated eval [Simulated]",
        "",
        f"| Metric | {args.base} | {args.other} |",
        "|---|---|---|",
    ]
    for n in names:
        b = next(m for m in base["metrics"] if m["name"] == n)
        o = om.get(n, {"shown": "n/a", "passed": None})
        mark = lambda m: " ✓" if m["passed"] else " ✗" if m["passed"] is False else ""  # noqa: E731
        lines.append(f"| {n} | {b['shown']}{mark(b)} | {o['shown']}{mark(o)} |")
    rb, ro = base["real"], other["real"]
    ag = agreement(rb, ro)
    fmt_s = lambda v: f"{v:.2f} s" if v is not None else "n/a"  # noqa: E731
    lines += [
        "",
        "## 2. Real forwarded PolyU mail [Real]",
        "",
        f"The same {rb['mails']} real mails (read-only from the local database), extracted by each model.",
        "",
        f"| | {args.base} | {args.other} |",
        "|---|---|---|",
        f"| Failed calls | {rb['errors']} | {ro['errors']} |",
        f"| Median time per mail | {fmt_s(rb['latency_median'])} | {fmt_s(ro['latency_median'])} |",
        f"| 90th percentile | {fmt_s(rb['latency_p90'])} | {fmt_s(ro['latency_p90'])} |",
        f"| Total for all mail | {fmt_s(rb['latency_total'])} | {fmt_s(ro['latency_total'])} |",
        f"| Dated items found | {ag['dated_base']} | {ag['dated_other']} |",
        "",
        f"**Agreement of {args.other} with {args.base}** (not accuracy: real mail has no answer key yet):",
        f"- identical item lists (type, due time, time known): {_pct(ag['same_mail'], ag['compared'])} of mails",
        f"- {args.base}'s dated items that {args.other} also found with the same type and time: "
        f"{_pct(ag['dated_hit'], ag['dated_base'])}",
        f"- {args.other}'s dated items that {args.base} also found: {_pct(ag['dated_hit'], ag['dated_other'])}",
        "",
        "**Limits:** the simulated sets are small and author-written; real-mail agreement says how often the "
        "two models give the same answer, not which one is right.",
    ]
    (ROOT / "eval" / "model_comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # the Windows console default cannot print ✓
    p = argparse.ArgumentParser(prog="eval.compare_models")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--tag", required=True)
    r.add_argument("--model", required=True)
    r.add_argument("--ctx", type=int, required=True)
    r.add_argument("--runs", type=int, default=5)
    r.add_argument("--real-only", action="store_true", help="skip the simulated eval, reuse its saved results")
    r.add_argument("--reasoning", default="", help='reasoning_effort to send, e.g. "none" (default: not sent)')
    c = sub.add_parser("compare")
    c.add_argument("--base", required=True)
    c.add_argument("--other", required=True)
    args = p.parse_args(argv)
    (cmd_run if args.cmd == "run" else cmd_compare)(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
