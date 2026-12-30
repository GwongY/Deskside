"""Unified synthetic data maker CLI for `agent`, `apps`, `mail`, and `chat` LoRA experts.

Default mode is `--dry-run` (computes exact scenario counts, teacher calls, token estimates, and
USD credit estimates without calling any API). Pass `--send` only when ready to call the Adaption
Responses API (requires `ADAPTION_API_KEY` and a clean `training/snapshot.json`). `--send` and
`--dry-run` are mutually exclusive.

Usage:
    .venv\\Scripts\\python training\\make_examples.py --expert agent --dry-run
    .venv\\Scripts\\python training\\make_examples.py --expert all --dry-run
    .venv\\Scripts\\python training\\make_examples.py --expert agent --send --pilot 300 --concurrency 12 --max-credits 400
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
from collections import Counter, defaultdict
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
    AdaptionTeacherClient,
    BudgetExceededError,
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
    validate_short_planner_reply,
)

DATA_ROOT = ROOT / "training" / "data_experts"
LEDGER_PATH = DATA_ROOT / "credit_ledger.json"
SAMPLE_MD_PATH = ROOT / "training" / "outputs" / "sample_examples.md"
ALL_EXPERTS = ("agent", "apps", "mail", "chat")
MAX_SKELETON_SHARE = 0.02

# Regexes for skeleton normalization (replace names, dates, codes, numbers with marks)
_DATE_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2})?\b"
    r"|\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4}\b"
    r"|\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\b"
    r"|\d{4}\u5e74\d{1,2}\u6708\d{1,2}\u65e5"
    r"|\b(?:next\s+)?(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)(?:\s+(?:morning|afternoon|evening))?\b",
    re.I,
)
_CODE_RE = re.compile(r"\b(?:TRN-[A-Z0-9]+|[A-Z]{2,5}\d{3,4}[A-Z]?|HKD\s*\d+|#\d+)\b")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_UNTRUSTED_RE = re.compile(r"<<<(?:END-)?UNTRUSTED-[0-9a-f]+[^>]*>>>")
_KNOWN_NAMES_RE = re.compile(
    r"\b(?:Winnie|Marcus|Auntie Mei|Kelvin|Dr\.\s*Tse|Sonia|Gavin|Raymond|Tessa|Derrick|Clara|Owen|Nadia|Felix|"
    r"Caleb|Irene|Victor|Hannah|Derek|Mabel|Arthur|Joyce|Edwin|Chloe|Simon|Lydia|Benson|Iris|Natalie|Yuki|"
    r"NorthStar Power|Crestline Fibre|EastBay Waterworks|PeakGas HK|Greenhill Estates|"
    r"Sunnyvale Clinic|HarbourTel Mobile|SilverLine Insurance|Bayview Broadband|"
    r"MetroGrid Energy|CedarPark Management|Oceanic Dental)\b",
    re.I,
)


class SkeletonVarietyError(ValueError):
    """Raised when any request+reply skeleton exceeds 2% of an expert's dataset."""


def skeleton_of(example: dict[str, Any]) -> str:
    """Replace names, dates, codes, and numbers in request + reply with canonical marks."""
    msgs = example.get("messages") or []
    user_txt = ""
    for m in reversed(msgs):
        if m.get("role") == "user":
            user_txt = str(m.get("content", ""))
            break
    reply_txt = str(example.get("assistant", ""))
    req_part = user_txt[-400:] if len(user_txt) > 400 else user_txt
    combined = f"{req_part} || {reply_txt[:300]}"
    combined = _UNTRUSTED_RE.sub("<UNTRUSTED>", combined)
    combined = _DATE_RE.sub("<DATE>", combined)
    combined = _CODE_RE.sub("<CODE>", combined)
    combined = _KNOWN_NAMES_RE.sub("<NAME>", combined)
    combined = _NUM_RE.sub("<NUM>", combined)
    combined = " ".join(combined.split())
    return combined


def check_skeleton_variety(
    examples: list[dict[str, Any]],
    *,
    max_share: float = MAX_SKELETON_SHARE,
    enforce: bool = True,
) -> dict[str, Any]:
    """Compute skeleton distribution; refuse if any skeleton > max_share (2%) when len >= 100."""
    n = len(examples)
    if n == 0:
        return {"total": 0, "unique_skeletons": 0, "max_count": 0, "max_share": 0.0, "passed": True}
    counts = Counter(skeleton_of(ex) for ex in examples)
    top_skel, max_cnt = counts.most_common(1)[0]
    share = max_cnt / n
    # Only fail when dataset is large enough that 2% >= 1 example (n >= 50)
    passed = (share <= max_share) or (n < 50)
    stats = {
        "total": n,
        "unique_skeletons": len(counts),
        "max_count": max_cnt,
        "max_share": round(share, 4),
        "top_skeleton_preview": top_skel[:120],
        "passed": passed,
    }
    if enforce and not passed:
        raise SkeletonVarietyError(
            f"Skeleton variety check failed: largest skeleton is {max_cnt}/{n} ({share:.2%} > {max_share:.0%}). "
            f"Preview: {top_skel[:100]!r}"
        )
    return stats


def _cap_to_skeleton_limit(examples: list[dict[str, Any]], max_share: float = MAX_SKELETON_SHARE) -> list[dict[str, Any]]:
    """If raw variety yields fewer valid unique skeletons, cap per-skeleton repeats so share <= max_share."""
    if len(examples) < 50:
        return examples
    # Iteratively keep at most k copies per skeleton such that k / len(kept) <= max_share
    counts: Counter[str] = Counter()
    max_per = max(1, int(len(examples) * max_share))
    kept: list[dict[str, Any]] = []
    for ex in examples:
        sk = skeleton_of(ex)
        if counts[sk] < max_per:
            counts[sk] += 1
            kept.append(ex)
    # Final tightening if len(kept) shrank
    while len(kept) >= 50:
        c2 = Counter(skeleton_of(ex) for ex in kept)
        top_sk, top_n = c2.most_common(1)[0]
        if top_n / len(kept) <= max_share:
            break
        # Drop excess copies of the most frequent skeleton
        target_cap = max(1, int(len(kept) * max_share))
        seen = 0
        new_kept = []
        for ex in kept:
            if skeleton_of(ex) == top_sk:
                seen += 1
                if seen > target_cap:
                    continue
            new_kept.append(ex)
        kept = new_kept
    return kept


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


def check_manifest_fingerprint(out_dir: Path) -> None:
    """Stop and name the changed steps when an existing manifest's fingerprint differs from live code."""
    manifest_path = out_dir / "manifest.json"
    if not manifest_path.exists():
        return
    saved = json.loads(manifest_path.read_text(encoding="utf-8")).get("fingerprints")
    if not isinstance(saved, dict):
        return
    current = compute_fingerprints()
    changed = sorted(k for k in set(saved) | set(current) if saved.get(k) != current.get(k))
    if changed:
        raise RuntimeError(
            f"Fingerprint mismatch in {manifest_path}: changed steps/keys = {changed}. "
            "Regenerate from a clean directory or align prompts before continuing."
        )


def estimate_dry_run(expert: str, examples: list[dict[str, Any]], *, model: str = DEFAULT_MODEL) -> dict[str, Any]:
    """Estimate teacher API calls, input/output tokens, and USD credits for `--dry-run`."""
    in_tok = 0
    out_tok = 0
    # Teacher calls = 1 call per scenario/example (plus ~10% expected retry buffer in fallback estimate)
    teacher_calls = len(examples)
    for ex in examples:
        for m in ex.get("messages", []):
            in_tok += approx_tokens(str(m.get("content", "")))
        out_tok += approx_tokens(str(ex.get("assistant", "")))
    cost_default = estimate_cost_usd(model, in_tok, out_tok)
    cost_fallback = estimate_cost_usd(FALLBACK_MODEL, in_tok, out_tok)
    by_group = Counter(ex.get("family_group") or ex.get("group") or ex.get("job") or ex.get("step") or "all" for ex in examples)
    skel_stats = check_skeleton_variety(examples, enforce=False)
    return {
        "expert": expert,
        "count": len(examples),
        "teacher_calls": teacher_calls,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "est_usd_default": round(cost_default, 4),
        "est_usd_fallback": round(cost_fallback, 4),
        "default_model": model,
        "fallback_model": FALLBACK_MODEL,
        "by_group": dict(sorted(by_group.items())),
        "skeleton_variety": skel_stats,
    }


def _validate_teacher_reply(expert: str, example: dict[str, Any], raw_reply: str) -> tuple[bool, str, str]:
    """Validate a teacher's generated reply for the given expert; return (ok, reason, normalized_reply)."""
    txt = (raw_reply or "").strip()
    if not txt:
        return False, "empty_reply", ""
    if expert == "apps":
        cleaned = txt.strip("* \n\r\t")
        if not cleaned or len(cleaned) > 120:
            return False, "invalid_apps_reply", ""
        return True, "", f"{cleaned}**"
    # JSON experts: agent, mail, chat
    try:
        parsed = json.loads(txt)
    except ValueError:
        return False, "invalid_json", ""
    if not isinstance(parsed, dict):
        return False, "json_not_object", ""
    if expert == "agent":
        ok, err = validate_short_planner_reply(
            parsed,
            finish_form=bool(example.get("finish_form")),
            seen_by_code=bool(example.get("seen_by_code")),
        )
        if not ok:
            return False, f"agent_schema:{err}", ""
        return True, "", json.dumps(parsed, ensure_ascii=False)
    if expert == "mail":
        job = example.get("job", "extract")
        from secretary.pipeline import eligibility, extract, triage

        try:
            if job == "extract":
                extract.ExtractResult.model_validate(parsed)
            elif job == "triage":
                triage.TriageDecision.model_validate(parsed)
            elif job == "eligibility":
                eligibility.EligibilityResult.model_validate(parsed)
        except Exception as exc:  # noqa: BLE001
            return False, f"mail_schema:{exc}", ""
        return True, "", json.dumps(parsed, ensure_ascii=False)
    if expert == "chat":
        step = example.get("step", "chat_group")
        if step == "chat_group" and "group_number" not in parsed:
            return False, "missing_group_number", ""
        if step == "chat_action" and "action_number" not in parsed:
            return False, "missing_action_number", ""
        return True, "", json.dumps(parsed, ensure_ascii=False)
    return True, "", json.dumps(parsed, ensure_ascii=False)


async def run_teacher_send(
    expert: str,
    examples: list[dict[str, Any]],
    *,
    teacher: Any,
    ledger: CreditLedger,
    out_dir: Path,
    concurrency: int = 12,
    resume: bool = False,
) -> dict[str, Any]:
    """Real `--send` teacher loop: async concurrency, max 2 tries (default then fallback), budget stop, --resume."""
    assert_synthetic_provenance(out_dir, {"label": "simulated", "expert": expert})
    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = out_dir / "send_checkpoint.jsonl"
    refused_path = out_dir / "send_refused.jsonl"

    done_ids: set[str] = set()
    kept: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    if resume and ckpt_path.exists():
        for ln in ckpt_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                row = json.loads(ln)
                done_ids.add(str(row["id"]))
                kept.append(row)

    sem = asyncio.Semaphore(max(1, concurrency))
    stop_budget = False
    refused_reasons: Counter[str] = Counter()

    async def _one(ex: dict[str, Any]) -> None:
        nonlocal stop_budget
        ex_id = str(ex["id"])
        if ex_id in done_ids or stop_budget:
            return
        use_mail_body_teacher = (
            expert == "mail"
            and ex.get("job") == "extract"
            and isinstance(ex.get("mail_case"), dict)
        )
        if use_mail_body_teacher:
            from training.scenarios.mail import apply_teacher_mail_body, build_mail_teacher_prompt

            sys_txt, usr_txt = build_mail_teacher_prompt(ex)
        else:
            msgs = ex.get("messages") or []
            sys_txt = "\n".join(str(m["content"]) for m in msgs if m.get("role") == "system")
            usr_txt = "\n\n".join(f"{m['role']}: {m['content']}" for m in msgs if m.get("role") != "system")
        async with sem:
            if stop_budget:
                return
            last_reason = "unknown"
            for attempt in range(2):
                model_name = DEFAULT_MODEL if attempt == 0 else FALLBACK_MODEL
                try:
                    ledger.check_budget(estimate_cost_usd(model_name, approx_tokens(sys_txt + usr_txt), 300))
                except BudgetExceededError:
                    stop_budget = True
                    refused_reasons["budget_exceeded"] += 1
                    return
                try:
                    if hasattr(teacher, "complete_with_model"):
                        raw, usage = await teacher.complete_with_model(
                            model=model_name, instructions=sys_txt, user_input=usr_txt, max_output_tokens=600
                        )
                    else:
                        raw, usage = await teacher.complete(
                            instructions=sys_txt, user_input=usr_txt, max_output_tokens=600
                        )
                except BudgetExceededError:
                    stop_budget = True
                    refused_reasons["budget_exceeded"] += 1
                    return
                except Exception as exc:  # noqa: BLE001
                    last_reason = f"api_error:{type(exc).__name__}"
                    continue

                if use_mail_body_teacher:
                    ok, reason, updated = apply_teacher_mail_body(ex, raw)
                    if ok and updated is not None:
                        row = {**updated, "teacher_model": model_name, "teacher_attempt": attempt + 1}
                        kept.append(row)
                        with ckpt_path.open("a", encoding="utf-8", newline="\n") as fh:
                            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                        return
                    last_reason = reason
                else:
                    ok, reason, norm = _validate_teacher_reply(expert, ex, raw)
                    if ok:
                        row = {**ex, "assistant": norm, "teacher_model": model_name, "teacher_attempt": attempt + 1}
                        kept.append(row)
                        with ckpt_path.open("a", encoding="utf-8", newline="\n") as fh:
                            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                        return
                    last_reason = reason

            refused_reasons[last_reason] += 1
            ref_row = {"id": ex_id, "expert": expert, "reason": last_reason}
            refused.append(ref_row)
            with refused_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(ref_row, ensure_ascii=False) + "\n")

    await asyncio.gather(*(_one(ex) for ex in examples))
    return {
        "expert": expert,
        "kept": kept,
        "kept_count": len(kept),
        "refused_count": len(refused),
        "refused_reasons": dict(refused_reasons),
        "stopped_for_budget": stop_budget,
        "spent_credits": round(ledger.spent, 6),
    }


def split_train_dev_by_scenario(
    examples: list[dict[str, Any]],
    *,
    dev_ratio: float = 0.08,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split train/dev by `(builder, seed)` stratified across families so no scenario is in both."""
    # Group rows by (family, scenario_key)
    by_fam: dict[str, dict[tuple[str, Any], list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for ex in examples:
        fam = str(ex.get("family_group") or ex.get("group") or ex.get("job") or ex.get("category") or "all")
        skey = (str(ex.get("builder") or ex.get("id")), ex.get("seed", ex.get("id")))
        by_fam[fam][skey].append(ex)

    train_rows: list[dict[str, Any]] = []
    dev_rows: list[dict[str, Any]] = []
    for fam in sorted(by_fam.keys()):
        scen_keys = sorted(by_fam[fam].keys(), key=lambda x: (str(x[0]), str(x[1])))
        if len(scen_keys) < 2:
            for sk in scen_keys:
                train_rows.extend(by_fam[fam][sk])
            continue
        n_dev_sc = max(1, int(round(len(scen_keys) * dev_ratio)))
        n_dev_sc = min(n_dev_sc, len(scen_keys) - 1)
        dev_set = set(scen_keys[:n_dev_sc])
        for sk in scen_keys:
            if sk in dev_set:
                dev_rows.extend(by_fam[fam][sk])
            else:
                train_rows.extend(by_fam[fam][sk])
    return train_rows, dev_rows


def write_expert_dataset(
    expert: str,
    examples: list[dict[str, Any]],
    *,
    out_root: Path = DATA_ROOT,
    dev_ratio: float = 0.08,
    check_overlap: bool = True,
    enforce_variety: bool = True,
) -> dict[str, Any]:
    """Write model-neutral `train.jsonl`, `dev.jsonl`, and `manifest.json` after provenance, variety & overlap checks."""
    out_dir = out_root / expert
    assert_synthetic_provenance(out_dir, {"label": "simulated", "expert": expert})
    check_manifest_fingerprint(out_dir)

    skel_stats = check_skeleton_variety(examples, enforce=enforce_variety)

    if check_overlap:
        ref = load_existing_eval_index(ROOT)
        hits = check_no_overlap(examples, ref, prefix=f"train/{expert}")
        if sum(len(v) for v in hits.values()) > 0:
            raise RuntimeError(f"Overlap between train/{expert} and existing eval:\n{format_overlap_summary(hits)}")
        for h_dir_name in ("data", "data_set2"):
            holdout_file = ROOT / "eval" / "expert_holdout" / h_dir_name / f"{expert}.jsonl"
            if holdout_file.exists():
                h_rows = [json.loads(ln) for ln in holdout_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                h_idx = index_candidate_items(h_rows, prefix=f"holdout/{h_dir_name}/{expert}")
                h_hits = check_no_overlap(examples, h_idx, prefix=f"train/{expert}")
                if sum(len(v) for v in h_hits.values()) > 0:
                    raise RuntimeError(
                        f"Overlap between train/{expert} and holdout/{h_dir_name}/{expert}:\n{format_overlap_summary(h_hits)}"
                    )

    train_rows, dev_rows = split_train_dev_by_scenario(examples, dev_ratio=dev_ratio)

    out_dir.mkdir(parents=True, exist_ok=True)
    for fname, rows in (("train.jsonl", train_rows), ("dev.jsonl", dev_rows)):
        with (out_dir / fname).open("w", encoding="utf-8", newline="\n") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    by_family = Counter(str(ex.get("family_group") or ex.get("group") or ex.get("job") or ex.get("category") or "all") for ex in examples)
    manifest = {
        "label": "simulated",
        "expert": expert,
        "model_neutral": True,
        "fingerprints": compute_fingerprints(),
        "train_count": len(train_rows),
        "dev_count": len(dev_rows),
        "total_kept": len(examples),
        "by_family": dict(sorted(by_family.items())),
        "skeleton_variety": skel_stats,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def write_sample_examples_md(
    datasets: dict[str, list[dict[str, Any]]],
    *,
    out_path: Path = SAMPLE_MD_PATH,
    per_family: int = 3,
    seed: int = 20261229,
) -> Path:
    """Write 3 random complete examples per family to `training/outputs/sample_examples.md`."""
    rng = random.Random(seed)
    lines: list[str] = [
        "# Sample Synthetic Training Examples `[Simulated]`",
        "",
        "Three randomly sampled complete examples per family across `agent`, `apps`, `mail`, and `chat`.",
        "",
    ]
    for expert, rows in datasets.items():
        lines.append(f"## Expert: `{expert}` ({len(rows)} generated)")
        lines.append("")
        by_fam: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            fam = str(r.get("family_group") or r.get("group") or r.get("job") or r.get("category") or "all")
            by_fam[fam].append(r)
        for fam in sorted(by_fam.keys()):
            pool = list(by_fam[fam])
            picks = rng.sample(pool, min(per_family, len(pool)))
            lines.append(f"### Family `{fam}` ({len(pool)} total, showing {len(picks)})")
            lines.append("")
            for k, ex in enumerate(picks, 1):
                lines.append(f"#### {expert} / {fam} #{k} (`{ex.get('id')}`, builder=`{ex.get('builder')}`, seed=`{ex.get('seed')}`)")
                lines.append("```json")
                lines.append(json.dumps(ex, indent=2, ensure_ascii=False))
                lines.append("```")
                lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synthetic training data maker for LoRA experts [Simulated]")
    parser.add_argument("--expert", choices=(*ALL_EXPERTS, "all"), default="agent")
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument("--dry-run", action="store_true", default=False, help="Estimate teacher calls, tokens & credits without API calls (default)")
    mode_grp.add_argument("--send", action="store_true", default=False, help="Call Adaption Responses API (requires ADAPTION_API_KEY and clean snapshot)")
    parser.add_argument("--pilot", type=int, default=None, help="Cap scenario count for a pilot run (e.g. 300)")
    parser.add_argument("--concurrency", type=int, default=12)
    parser.add_argument("--max-credits", type=float, default=DEFAULT_MAX_CREDITS)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--write-local", action="store_true", help="Write local scripted datasets without external API calls")
    parser.add_argument("--write-samples", action="store_true", help="Write 3 random examples per family to training/outputs/sample_examples.md")
    parser.add_argument("--out", type=Path, default=DATA_ROOT)
    args = parser.parse_args(argv)

    # Default to dry-run when neither --send nor --dry-run is explicitly passed
    is_send = bool(args.send)
    experts = list(ALL_EXPERTS) if args.expert == "all" else [args.expert]

    ledger = CreditLedger(LEDGER_PATH, max_credits=args.max_credits)
    if is_send:
        from training.snapshot import verify_snapshot_for_live_run

        verify_snapshot_for_live_run()
        ledger.load()
        ledger.check_budget(0.0)

    report: list[dict[str, Any]] = []
    all_built: dict[str, list[dict[str, Any]]] = {}
    total_usd_default = 0.0
    total_usd_fallback = 0.0

    for exp in experts:
        raw_examples = _build_for_expert(exp, pilot=args.pilot)
        examples = _cap_to_skeleton_limit(raw_examples)
        all_built[exp] = examples
        est = estimate_dry_run(exp, examples)
        total_usd_default += est["est_usd_default"]
        total_usd_fallback += est["est_usd_fallback"]
        if is_send:
            client = AdaptionTeacherClient(ledger=ledger)
            send_res = asyncio.run(
                run_teacher_send(
                    exp,
                    examples,
                    teacher=client,
                    ledger=ledger,
                    out_dir=args.out / exp,
                    concurrency=args.concurrency,
                    resume=args.resume,
                )
            )
            est["send_result"] = {k: v for k, v in send_res.items() if k != "kept"}
            if send_res["kept"]:
                est["manifest"] = write_expert_dataset(exp, send_res["kept"], out_root=args.out)
        elif args.write_local:
            est["manifest"] = write_expert_dataset(exp, examples, out_root=args.out)
        report.append(est)

    sample_path_str = ""
    if args.write_samples:
        sample_path_str = str(write_sample_examples_md(all_built))

    print(
        json.dumps(
            {
                "mode": "send" if is_send else "dry_run",
                "max_credits": args.max_credits,
                "concurrency": args.concurrency,
                "total_est_usd_default": round(total_usd_default, 4),
                "total_est_usd_fallback": round(total_usd_fallback, 4),
                "sample_examples_md": sample_path_str,
                "experts": report,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
