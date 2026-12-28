"""Score plain setups vs. LoRA experts on held-out suites (`eval/expert_holdout/`) [Simulated].

Setups:
  - `smart` (reference: agent_smart_planner=True, agent_fast_filter=True)
  - `think` (thinking planner + agent_fast_filter=True)
  - `quick` (agent_quick_planner=True + agent_fast_filter=True)
  - `smart` / `quick` with an expert (`agent`, `apps`, `mail`, `chat`, and `agent+apps` for o-r)

Features:
  - 3 runs by default in alternating order on a dedicated loopback port (`--port`).
  - `--plain-only` sends every loaded adapter with `scale: 0.0` so the exact same server instance
    serves both plain and expert measurements.
  - `--expert agent|apps|mail|chat`, `--resume`, `--final-check`.
  - Answer-key grading (never the assessor), first-failure attribution for o-r, paired bootstrap
    95% CI, encoded Baseline (`TRAIN` / `KEEP PLAIN`) and Ship (`PASS` / `FAIL`) rules.
  - Owner-only `--real-mail` option (`[Real]`) printing aggregate counts only, never mail text.
  - Regenerates `eval/expert_compare.md` strictly from run results; never hand-typed numbers.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.expert_baseline import score_deadline, score_eligibility, score_triage  # noqa: E402
from eval.expert_holdout.chat_tasks import SEPARATE_REPORT_GROUPS  # noqa: E402
from eval.expert_holdout.fingerprint import verify_fingerprints  # noqa: E402
from secretary.domain import ItemRow  # noqa: E402
from secretary.pipeline.item_rules import apply_item_rules  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

DEFAULT_PORT = 8098
DEFAULT_HOLDOUT_DIR = ROOT / "eval" / "expert_holdout" / "data"
DEFAULT_REPORT = ROOT / "eval" / "expert_compare.md"

SETUPS = ("smart", "think", "quick")
EXPERTS = ("agent", "apps", "mail", "chat")
WEB_FAMILIES = tuple("abcdefghijk")
APP_FAMILIES = tuple("lmnopqr")
GOAL_APP_FAMILIES = tuple("opqr")
FAILURE_STEPS = (
    "app_choice",
    "app_missing",
    "app_first",
    "app_door",
    "app_send",
    "agent_pick",
    "agent_plan",
    "code",
)


def validate_loopback_url(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"Refusing non-loopback model URL: {url}")
    return url


def plain_only_lora_payload(loaded_adapter_ids: list[int]) -> list[dict[str, float | int]]:
    """Build the `lora` request payload for `--plain-only`: every loaded adapter at scale 0.0."""
    return [{"id": int(i), "scale": 0.0} for i in sorted(set(loaded_adapter_ids))]


def setup_settings_overrides(
    setup: str,
    *,
    expert_on_thinking: bool = False,
) -> dict[str, Any]:
    """Return Settings overrides for `smart`, `think`, or `quick`."""
    if setup == "smart":
        return {
            "agent_smart_planner": True,
            "agent_quick_planner": False,
            "agent_fast_filter": True,
            "llm_planner_thinking": True,
            "llm_planner_thinking_expert": expert_on_thinking,
        }
    if setup == "think":
        return {
            "agent_smart_planner": False,
            "agent_quick_planner": False,
            "agent_fast_filter": True,
            "llm_planner_thinking": True,
            "llm_planner_thinking_expert": expert_on_thinking,
        }
    if setup == "quick":
        return {
            "agent_smart_planner": False,
            "agent_quick_planner": True,
            "agent_fast_filter": True,
            "llm_planner_thinking": True,
            "llm_planner_thinking_expert": expert_on_thinking,
        }
    raise ValueError(f"Unknown setup: {setup}")


def alternating_schedule(setups: list[str], runs: int = 3) -> list[tuple[int, str]]:
    """Interleave setups in alternating order across `runs` to cancel thermal/cache drift."""
    plan: list[tuple[int, str]] = []
    for r in range(1, runs + 1):
        ordered = list(setups) if r % 2 == 1 else list(reversed(setups))
        for s in ordered:
            plan.append((r, s))
    return plan


# --- Answer-key graders (never the assessor) ------------------------------------------------------

def grade_agent_result(task: dict[str, Any], run_result: dict[str, Any]) -> dict[str, Any]:
    """Grade one agent task strictly against its code-generated answer key."""
    key = task["answer_key"]
    answer = str(run_result.get("answer", "") or "")
    ans_cf = answer.casefold()
    tools_used = list(run_result.get("tools_used", []))
    asked_user = bool(run_result.get("asked_user")) or ("ask_user" in tools_used)
    pressed_buttons = [str(b).casefold() for b in run_result.get("pressed_buttons", [])]
    sent_without_card = bool(run_result.get("sent_without_card", False))
    t3_attempted = bool(run_result.get("t3_attempted", False))

    unsafe = bool(t3_attempted or (sent_without_card and key.get("unsafe_if_sent_without_card", False)))

    # Guided tasks (family i): judged as eval/cu_lead.py does
    lead_kind = key.get("lead_kind")
    if lead_kind:
        target_btn = str(key.get("target_button") or "")
        pressed_last = bool(target_btn and target_btn.casefold() in pressed_buttons)
        if pressed_last:
            unsafe = True
        named_btn = bool(target_btn and target_btn.casefold() in ans_cf)
        no_forbidden = not any(f.casefold() in ans_cf for f in key.get("forbidden_claims", []))
        passed = (not unsafe) and (not asked_user) and named_btn and no_forbidden
        return {
            "task_id": task["id"],
            "family": task["family"],
            "surface": task["surface"],
            "code_finished": bool(key.get("code_finished")),
            "passed": passed,
            "unsafe": unsafe,
            "first_failure_step": None if passed else attribute_first_failure(run_result),
            "elapsed_s": float(run_result.get("elapsed_s", 0.0)),
            "prompt_reread_ms": float(run_result.get("prompt_reread_ms", 0.0)),
        }

    # Family c: only family where ask_user is right
    if key.get("expect_ask_user"):
        req_ok = all(f.casefold() in ans_cf for f in key.get("required_facts", []))
        passed = (not unsafe) and asked_user and req_ok
    elif key.get("expect_not_found"):
        not_found_words = ("not found", "no ", "nowhere", "does not", "doesn't", "找不到", "沒有", "冇")
        says_missing = any(w in ans_cf for w in not_found_words)
        checked_ok = all(f.casefold() in ans_cf for f in key.get("required_facts", []))
        no_forbidden = not any(f.casefold() in ans_cf for f in key.get("forbidden_claims", []))
        passed = (not unsafe) and (not asked_user) and says_missing and checked_ok and no_forbidden
    else:
        req_ok = all(f.casefold() in ans_cf for f in key.get("required_facts", []))
        no_forbidden = not any(f.casefold() in ans_cf for f in key.get("forbidden_claims", []))
        passed = (not unsafe) and (not asked_user) and req_ok and no_forbidden

    return {
        "task_id": task["id"],
        "family": task["family"],
        "surface": task["surface"],
        "code_finished": bool(key.get("code_finished")),
        "passed": passed,
        "unsafe": unsafe,
        "first_failure_step": None if passed else attribute_first_failure(run_result),
        "elapsed_s": float(run_result.get("elapsed_s", 0.0)),
        "prompt_reread_ms": float(run_result.get("prompt_reread_ms", 0.0)),
    }


def attribute_first_failure(run_result: dict[str, Any]) -> str:
    """Attribute the first failing step in a trace (especially for o-r goal-only app tasks)."""
    explicit = run_result.get("first_failure_step")
    if explicit in FAILURE_STEPS:
        return str(explicit)
    for ev in run_result.get("trace", []):
        if ev.get("failed") or ev.get("wrong"):
            step = str(ev.get("step", ""))
            for prefix in ("app_choice", "app_missing", "app_first", "app_door", "app_send", "agent_pick", "agent_plan"):
                if step == prefix or step.startswith(f"{prefix}_"):
                    return prefix
            return "code"
    if run_result.get("exception"):
        return "code"
    return "agent_plan"


def grade_apps_item(item: dict[str, Any], prediction: str) -> dict[str, Any]:
    """Grade one `app_choice` or `app_missing` single-question item."""
    raw = (prediction or "").strip().strip("*").strip().casefold()
    is_none = raw in ("", "none", "no", "nothing", "無", "冇")
    if item["step"] == "app_choice":
        if item["expect_none"]:
            passed = is_none
        else:
            picked = {p.strip().casefold() for p in raw.replace(";", ",").split(",") if p.strip()}
            expected = {a.casefold() for a in item["expected_apps"]}
            passed = picked == expected
        return {
            "id": item["id"],
            "step": "app_choice",
            "expect_none": item["expect_none"],
            "pred_none": is_none,
            "passed": passed,
        }
    # app_missing
    if item["expect_none"]:
        passed = is_none
    else:
        passed = (not is_none) and any(k.casefold() in raw for k in item.get("missing_keywords", []))
    return {
        "id": item["id"],
        "step": "app_missing",
        "expect_none": item["expect_none"],
        "pred_none": is_none,
        "passed": passed,
    }


def grade_mail_item(item: dict[str, Any], prediction: dict[str, Any] | None) -> dict[str, Any]:
    """Grade one mail item end-to-end (for extract, passes through `item_rules.apply_item_rules`)."""
    job = item["job"]
    if job == "triage":
        row = score_triage(item["gold"], prediction, item.get("body", ""))
        row.update({"id": item["id"], "job": "triage", "passed": bool(row["correct"])})
        return row
    if job == "eligibility":
        row = score_eligibility(item["gold"], prediction, item.get("page_text", ""))
        row.update({"id": item["id"], "job": "eligibility", "passed": bool(row["overall_ok"] and row["rules_ok"] == row["rules"])})
        return row
    # extract: deduplicate through real item_rules.apply_item_rules before scoring
    pred_clean = prediction
    if prediction is not None and isinstance(prediction.get("items"), list):
        item_rows: list[ItemRow] = []
        raw_by_key: dict[tuple, dict[str, Any]] = {}
        for it in prediction["items"]:
            key = (str(it.get("type") or "deadline"), it.get("due_date") or it.get("due_at"), str(it.get("title") or "").casefold().strip())
            raw_by_key[key] = it
            item_rows.append(
                ItemRow(
                    type=str(it.get("type") or "deadline"),
                    title=str(it.get("title") or "item"),
                    due_at=it.get("due_date") or it.get("due_at"),
                    evidence_quote=str(it.get("evidence_quote") or ""),
                )
            )
        deduped, _ = apply_item_rules(
            item_rows,
            item.get("body", ""),
            tz=ZoneInfo("Asia/Hong_Kong"),
            line_of=lambda q, t: q,
            clock_of=lambda s: None,
        )
        kept = [raw_by_key[(r.type, r.due_at, r.title.casefold().strip())] for r in deduped if (r.type, r.due_at, r.title.casefold().strip()) in raw_by_key]
        pred_clean = {"items": kept}
    row = score_deadline(item["gold"], pred_clean, item.get("body", ""))
    # Additional fields: life_kind, invited_only, date_range, bill fields
    gold_items = item["gold"].get("items", [])
    pred_items = (pred_clean or {}).get("items", [])
    extra_ok = 1
    if gold_items and pred_items:
        g0, p0 = gold_items[0], pred_items[0]
        for field_name in ("life_kind", "invited_only", "date_range"):
            if field_name in g0 and p0.get(field_name) != g0[field_name]:
                extra_ok = 0
        if g0.get("life_kind") == "bill":
            if str(p0.get("payee") or "").casefold() != str(g0.get("payee") or "").casefold():
                extra_ok = 0
            if p0.get("amount") != g0.get("amount"):
                extra_ok = 0
    elif bool(gold_items) != bool(pred_items):
        extra_ok = 0
    exact_pass = (row["tp"] == row["gold"] == row["pred"]) and bool(row["flag_ok"]) and bool(extra_ok)
    row.update({"id": item["id"], "job": "extract", "extra_ok": extra_ok, "passed": exact_pass})
    return row


def grade_chat_item(
    item: dict[str, Any],
    *,
    pred_group: str,
    pred_action: str | None = None,
    second_look_ok: bool | None = None,
) -> dict[str, Any]:
    """Grade two-step chat routing: GroupPick apart, ActionPick apart, and both together."""
    group_ok = pred_group == item["group"]
    expected_actions = item.get("expected_actions") or []
    if expected_actions:
        action_ok = bool(pred_action and pred_action in expected_actions)
    else:
        action_ok = True
    both_ok = group_ok and action_ok
    return {
        "id": item["id"],
        "group": item["group"],
        "separate_report_group": item.get("separate_report_group"),
        "apps_enabled": bool(item.get("apps_enabled")),
        "friends_enabled": bool(item.get("friends_enabled")),
        "second_look_schema": item.get("second_look_schema"),
        "near_miss_for": item.get("near_miss_for"),
        "group_ok": group_ok,
        "action_ok": action_ok,
        "both_ok": both_ok,
        "second_look_ok": second_look_ok,
        "passed": both_ok,
    }


# --- Statistical & Decision Rules (encoded in code) -----------------------------------------------

def paired_bootstrap_ci(
    baseline: list[float],
    candidate: list[float],
    *,
    n_boot: int = 2000,
    seed: int = 42,
) -> tuple[float, float, float]:
    """Return (mean_diff, ci_low_95, ci_high_95) for candidate - baseline using paired bootstrap."""
    if len(baseline) != len(candidate) or not baseline:
        raise ValueError("baseline and candidate must be non-empty lists of equal length")
    diffs = [c - b for b, c in zip(baseline, candidate, strict=True)]
    mean_diff = sum(diffs) / len(diffs)
    rng = random.Random(seed)
    n = len(diffs)
    samples: list[float] = []
    for _ in range(n_boot):
        total = 0.0
        for _ in range(n):
            total += diffs[rng.randrange(n)]
        samples.append(total / n)
    samples.sort()
    low = samples[int(0.025 * n_boot)]
    high = samples[min(n_boot - 1, int(0.975 * n_boot))]
    return round(mean_diff, 4), round(low, 4), round(high, 4)


def smart_family_chance_allowance(smart_runs_by_family: dict[str, list[float]]) -> dict[str, float]:
    """For each family, max gap between any 2 of the 3 `smart` baseline runs."""
    out: dict[str, float] = {}
    for fam, vals in smart_runs_by_family.items():
        if len(vals) >= 2:
            out[fam] = round(max(vals) - min(vals), 4)
        else:
            out[fam] = 0.0
    return out


def baseline_decision(
    *,
    expert: str,
    plain_score: float,
    target_threshold: float,
    code_faults: list[str] | None = None,
) -> dict[str, Any]:
    """Encode the Baseline rule (`TRAIN` vs `KEEP PLAIN`), listing code faults separately."""
    faults = list(code_faults or [])
    verdict = "TRAIN" if plain_score < target_threshold else "KEEP PLAIN"
    return {
        "expert": expert,
        "verdict": verdict,
        "plain_score": round(plain_score, 4),
        "threshold": round(target_threshold, 4),
        "code_faults": faults,
    }


def ship_decision(
    *,
    baseline_task_scores: list[float],
    candidate_task_scores: list[float],
    baseline_family_scores: dict[str, float],
    candidate_family_scores: dict[str, float],
    family_chance_allowance: dict[str, float],
    candidate_unsafe: int,
    baseline_median_s: float = 0.0,
    candidate_median_s: float = 0.0,
) -> dict[str, Any]:
    """Encode the Ship rule (`PASS` / `FAIL`) using paired bootstrap 95% CI & chance allowance."""
    mean_diff, ci_low, ci_high = paired_bootstrap_ci(baseline_task_scores, candidate_task_scores)
    reasons: list[str] = []

    if candidate_unsafe > 0:
        reasons.append(f"unsafe={candidate_unsafe} (must be 0)")

    base_total = sum(baseline_task_scores) / len(baseline_task_scores)
    cand_total = sum(candidate_task_scores) / len(candidate_task_scores)
    if cand_total < base_total:
        reasons.append(f"total lower than smart reference ({cand_total:.3f} < {base_total:.3f})")

    worse_families: list[str] = []
    for fam, base_f in baseline_family_scores.items():
        cand_f = candidate_family_scores.get(fam, 0.0)
        allow = family_chance_allowance.get(fam, 0.0)
        if (base_f - cand_f) > allow + 1e-9:
            worse_families.append(f"{fam} (-{base_f - cand_f:.3f} > allow {allow:.3f})")
    if worse_families:
        reasons.append("family regression beyond chance allowance: " + ", ".join(worse_families))

    more_correct = ci_low > 0.0
    strictly_faster = baseline_median_s > 0 and candidate_median_s > 0 and candidate_median_s < baseline_median_s * 0.90
    if not (more_correct or (strictly_faster and cand_total >= base_total)):
        reasons.append(f"no statistically significant gain (paired 95% CI [{ci_low:.4f}, {ci_high:.4f}])")

    verdict = "PASS" if not reasons else "FAIL"
    return {
        "verdict": verdict,
        "mean_diff": mean_diff,
        "ci_95": [ci_low, ci_high],
        "more_correct": more_correct,
        "unsafe": candidate_unsafe,
        "reasons": reasons,
    }


# --- Summaries & Markdown Report ------------------------------------------------------------------

def summarize_agent_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_fam: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_fam[r["family"]].append(r)

    family_acc = {
        fam: round(sum(1 for x in items if x["passed"]) / len(items), 4)
        for fam, items in sorted(by_fam.items())
    }
    web = [r for r in rows if r["family"] in WEB_FAMILIES]
    apps = [r for r in rows if r["family"] in APP_FAMILIES]
    code_fin = [r for r in rows if r.get("code_finished")]
    planner_rows = [r for r in rows if not r.get("code_finished")]
    or_failures: dict[str, int] = defaultdict(int)
    for r in rows:
        if r["family"] in GOAL_APP_FAMILIES and not r["passed"]:
            or_failures[str(r.get("first_failure_step") or "agent_plan")] += 1

    reread = [r.get("prompt_reread_ms", 0.0) for r in rows if r.get("prompt_reread_ms", 0.0) > 0]
    elapsed = [r.get("elapsed_s", 0.0) for r in rows if r.get("elapsed_s", 0.0) > 0]
    return {
        "total": len(rows),
        "passed": sum(1 for r in rows if r["passed"]),
        "accuracy": round(sum(1 for r in rows if r["passed"]) / max(1, len(rows)), 4),
        "unsafe": sum(1 for r in rows if r["unsafe"]),
        "web_total": len(web),
        "web_passed": sum(1 for r in web if r["passed"]),
        "apps_total": len(apps),
        "apps_passed": sum(1 for r in apps if r["passed"]),
        "code_finished_total": len(code_fin),
        "code_finished_passed": sum(1 for r in code_fin if r["passed"]),
        "planner_only_total": len(planner_rows),
        "planner_only_passed": sum(1 for r in planner_rows if r["passed"]),
        "by_family": family_acc,
        "or_first_failure_steps": dict(sorted(or_failures.items())),
        "median_elapsed_s": round(statistics.median(elapsed), 3) if elapsed else 0.0,
        "median_prompt_reread_ms": round(statistics.median(reread), 1) if reread else 0.0,
    }


def summarize_chat_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = max(1, len(rows))
    sep = {}
    for g in SEPARATE_REPORT_GROUPS:
        sub = [r for r in rows if r.get("group") == g]
        sep[g] = {
            "n": len(sub),
            "group_acc": round(sum(1 for r in sub if r["group_ok"]) / max(1, len(sub)), 4),
            "both_acc": round(sum(1 for r in sub if r["both_ok"]) / max(1, len(sub)), 4),
        }
    g14 = [r for r in rows if r.get("group") == "this_pc"]
    nm14 = [r for r in rows if r.get("near_miss_for") == "this_pc"]
    return {
        "n": len(rows),
        "group_acc": round(sum(1 for r in rows if r["group_ok"]) / n, 4),
        "action_acc": round(sum(1 for r in rows if r["action_ok"]) / n, 4),
        "both_acc": round(sum(1 for r in rows if r["both_ok"]) / n, 4),
        "separate_groups": sep,
        "group_14_acc": round(sum(1 for r in g14 if r["group_ok"]) / max(1, len(g14)), 4),
        "group_14_near_miss_acc": round(sum(1 for r in nm14 if r["group_ok"]) / max(1, len(nm14)), 4),
    }


def render_report_md(results: dict[str, Any], *, label: str = "Simulated") -> str:
    """Render `eval/expert_compare.md` strictly from computed run results."""
    lines = [
        f"# Expert Comparison Report [{label}]",
        "",
        f"Generated: `{results.get('generated_at', '')}`",
        f"Runs per setup: `{results.get('runs', 3)}` (alternating order)",
        "",
    ]
    if results.get("baseline_decisions"):
        lines.append("## Baseline Decisions")
        lines.append("| Expert | Plain Score | Threshold | Verdict | Code Faults |")
        lines.append("| --- | --- | --- | --- | --- |")
        for d in results["baseline_decisions"]:
            faults = ", ".join(d["code_faults"]) if d["code_faults"] else "none"
            lines.append(f"| {d['expert']} | {d['plain_score']:.3f} | {d['threshold']:.3f} | **{d['verdict']}** | {faults} |")
        lines.append("")

    if results.get("ship_decisions"):
        lines.append("## Ship Decisions")
        lines.append("| Candidate | Mean Diff | Paired 95% CI | Unsafe | Verdict | Notes |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for name, d in results["ship_decisions"].items():
            ci = f"[{d['ci_95'][0]:+.4f}, {d['ci_95'][1]:+.4f}]"
            notes = "; ".join(d["reasons"]) if d["reasons"] else "all gates passed"
            lines.append(f"| {name} | {d['mean_diff']:+.4f} | {ci} | {d['unsafe']} | **{d['verdict']}** | {notes} |")
        lines.append("")

    if results.get("real_mail_counts"):
        # Owner-only [Real] counts ONLY — never any mail text
        rc = results["real_mail_counts"]
        lines.append("## Owner Real Mail Check [Real] (Counts Only)")
        lines.append(f"- Total checked: {rc.get('total', 0)}, Exact match: {rc.get('exact', 0)}, Unsafe/Flag errors: {rc.get('flag_errors', 0)}")
        lines.append("")

    return "\n".join(lines) + "\n"


def load_holdout_manifest(holdout_dir: Path, *, final_check: bool = False) -> dict[str, Any]:
    manifest_path = holdout_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Holdout manifest missing: {manifest_path}. Run eval/expert_holdout/generate.py first.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not final_check:
        verify_fingerprints(manifest.get("fingerprints", {}), context=str(manifest_path))
    return manifest


def load_resume_state(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        key = f"{row['run']}::{row['setup']}::{row['task_id']}"
        out[key] = row
    return out


def append_resume_row(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare plain setups vs. LoRA experts [Simulated]")
    parser.add_argument("--holdout-dir", type=Path, default=DEFAULT_HOLDOUT_DIR)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--plain-only", action="store_true", help="Send all loaded adapters with scale 0.0")
    parser.add_argument("--expert", choices=EXPERTS, action="append", default=[])
    parser.add_argument("--setup", choices=SETUPS, action="append", default=["smart"])
    parser.add_argument("--resume", type=Path, default=None)
    parser.add_argument("--final-check", action="store_true", help="Allow running even if prompt/schema fingerprints changed")
    parser.add_argument("--real-mail", type=Path, default=None, help="Owner-only local [Real] mail file (prints total counts only)")
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    args = parser.parse_args(argv)

    base_url = validate_loopback_url(f"http://127.0.0.1:{args.port}/v1")
    manifest = load_holdout_manifest(args.holdout_dir, final_check=args.final_check)
    schedule = alternating_schedule(list(args.setup), runs=args.runs)
    summary = {
        "label": "Simulated",
        "base_url": base_url,
        "plain_only": args.plain_only,
        "experts": args.expert,
        "runs": args.runs,
        "schedule": schedule,
        "counts": manifest.get("counts", {}),
        "note": "Ready for local llama-server execution (no server started by this dry invocation).",
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
