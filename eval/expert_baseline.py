"""Measure before training (docs/LOYAL_UPGRADES_SPEC.md 8.3): how well each model already does each expert's job.

For every model in eval/models.json picked with --only, and every expert job (deadline extraction, mail sorting,
eligibility), the held-out test records from training/data_experts/<expert>/test.jsonl are sent with the PRODUCT
prompt and scored by code against the checked answer. All of this is [Simulated]. The [Real] deadline numbers on
the hand-checked mail come from eval/compare_multi.py, which this report points to.

The output table says, per job, whether base Nanbeige 4.3 3B trails the best reference model by more than
--gap points on that job's main metric. Only those jobs are worth a LoRA expert.

  .venv\\Scripts\\python eval\\expert_baseline.py --only "Nanbeige4.3-3B Q4_K_M (Stock)" "Pack of Pups" ^
      --llama-bin C:\\AI\\llama.cpp\\b13098\\llama-server.exe
Writes eval/expert_baseline.md (regenerated, never edited by hand) and data/expert_baseline.json.
Loopback only: every model URL must be 127.0.0.1 / localhost.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from secretary.llm.client import inline_refs  # noqa: E402
from secretary.pipeline.eligibility import EligibilityResult, verify as verify_eligibility  # noqa: E402
from secretary.pipeline.extract import ExtractResult  # noqa: E402
from secretary.pipeline.triage import TriageDecision  # noqa: E402
from secretary.textutil import verify_quote_tokens  # noqa: E402

JOBS = ("deadline", "triage", "eligibility")
SCHEMAS = {"deadline": ExtractResult, "triage": TriageDecision, "eligibility": EligibilityResult}
MAX_TOKENS = {"deadline": 1100, "triage": 200, "eligibility": 900}
MAIN_METRIC = {"deadline": "date_f1", "triage": "accuracy", "eligibility": "rule_accuracy"}
METRIC_TITLE = {"date_f1": "date F1", "accuracy": "bucket accuracy", "rule_accuracy": "rule status accuracy"}
BASE_NAME_HINT = "nanbeige"
DATA_DIR = ROOT / "training" / "data_experts"


def _strip_fences(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    return t.strip()


def _untrusted_text(user: str) -> str:
    """The data between the untrusted markers in a product user message (for quote checks)."""
    start = user.find(">>>\n")
    end = user.rfind("\n<<<END-UNTRUSTED")
    return user[start + 4:end] if start >= 0 and end > start else user


# --- scoring (pure) ------------------------------------------------------------------------------------------

def _date_key(item: dict[str, Any]) -> tuple[str, str] | None:
    due = item.get("due_date") or (str(item.get("due_at") or "")[:10] or None)
    if not due or item.get("type") == "noise":
        return None
    return (str(due), str(item.get("type") or ""))


def score_deadline(gold: dict, got: dict | None, user: str) -> dict[str, float]:
    gold_keys = {k for k in (_date_key(i) for i in gold.get("items", [])) if k}
    gold_dates = {d for d, _ in gold_keys}
    if got is None:
        return {"valid": 0, "tp": 0, "tp_date": 0, "pred": 0, "pred_date": 0, "gold": len(gold_keys),
                "gold_date": len(gold_dates), "quotes_ok": 0, "quotes": 0,
                "course_ok": 0, "course_n": 0, "flag_ok": 0, "flag_n": 1}
    items = got.get("items", [])
    pred_keys = {k for k in (_date_key(i) for i in items) if k}
    pred_dates = {d for d, _ in pred_keys}
    text = _untrusted_text(user)
    quotes = [str(i.get("evidence_quote", "")) for i in items]
    gold_codes = {str(i.get("course_code")) for i in gold.get("items", []) if i.get("course_code")}
    got_codes = {str(i.get("course_code") or "").upper().replace(" ", "") for i in items if i.get("course_code")}
    gold_flag = any(i.get("suspicious") for i in gold.get("items", []))
    got_flag = any(i.get("suspicious") for i in items)
    return {"valid": 1, "tp": len(gold_keys & pred_keys), "tp_date": len(gold_dates & pred_dates),
            "pred": len(pred_keys), "pred_date": len(pred_dates), "gold": len(gold_keys),
            "gold_date": len(gold_dates),
            "quotes_ok": sum(1 for q in quotes if verify_quote_tokens(q, text)), "quotes": len(quotes),
            "course_ok": int(bool(gold_codes) and gold_codes <= got_codes), "course_n": int(bool(gold_codes)),
            "flag_ok": int(gold_flag == got_flag), "flag_n": 1}


_REL_DATE_RE = re.compile(
    r"(聽日|後日|聽朝|今晚|今日|呢個禮拜|今個禮拜|下禮拜|下個禮拜|上禮拜|"
    r"呢個星期|今個星期|下星期|下個星期|本週|下週|本星期|明天|後天|今天|"
    r"今個月|下個月|月底|月尾|星期[一二三四五六日天]|禮拜[一二三四五六日天]|"
    r"next\s+(?:mon|tue|wed|thu|fri|sat|sun|week|month)|this\s+(?:mon|tue|wed|thu|fri|sat|sun|week)|"
    r"tomorrow|tonight|today)",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"\b20\d{2}\b")


def classify_deadline_miss(
    gold: dict[str, Any],
    got: dict[str, Any] | None,
    user: str,
    *,
    model: str = "",
    index: int = 0,
) -> dict[str, Any] | None:
    """Return a miss record when gold and predicted (date, type) sets differ, else None."""
    gold_items = gold.get("items", [])
    pred_items = (got or {}).get("items", [])
    gold_keys = {k for k in (_date_key(i) for i in gold_items) if k}
    pred_keys = {k for k in (_date_key(i) for i in pred_items) if k} if got is not None else set()
    missed = sorted(gold_keys - pred_keys)
    extra = sorted(pred_keys - gold_keys)
    if not missed and not extra:
        return None
    mail = _untrusted_text(user)
    missed_by_date: dict[str, list[str]] = {}
    extra_by_date: dict[str, list[str]] = {}
    for d, t in missed:
        missed_by_date.setdefault(d, []).append(t)
    for d, t in extra:
        extra_by_date.setdefault(d, []).append(t)
    date_only_matches: list[dict[str, str]] = []
    for d in sorted(set(missed_by_date) & set(extra_by_date)):
        for gt, pt in zip(missed_by_date[d], extra_by_date[d]):
            date_only_matches.append({"date": d, "gold_type": gt, "pred_type": pt})
    tags: list[str] = []
    if got is None:
        tags.append("invalid_json")
    if date_only_matches:
        tags.append("type_mismatch")
    unmatched_missed = [d for d in missed_by_date if d not in extra_by_date]
    unmatched_extra = [d for d in extra_by_date if d not in missed_by_date]
    if unmatched_missed and unmatched_extra:
        tags.append("wrong_date")
    if len(pred_keys) < len(gold_keys) and got is not None:
        tags.append("missing_item")
    if len(pred_keys) > len(gold_keys):
        tags.append("extra_item")
    if len(gold_keys) > 1:
        tags.append("multi_deadline")
    if _REL_DATE_RE.search(mail):
        tags.append("cantonese_relative_date")
    if not _YEAR_RE.search(mail):
        tags.append("no_year_in_mail")
    return {
        "model": model,
        "index": index,
        "valid": got is not None,
        "mail": mail,
        "gold_items": gold_items,
        "pred_items": pred_items,
        "missed": [list(k) for k in missed],
        "extra": [list(k) for k in extra],
        "date_only_matches": date_only_matches,
        "tags": tags,
    }


def score_triage(gold: dict, got: dict | None, _user: str) -> dict[str, float]:
    g = gold.get("bucket")
    p = got.get("bucket") if got else None
    return {"valid": int(got is not None), "correct": int(p == g), "n": 1,
            "promo_gold": int(g == "promo_or_fyi"), "promo_pred": int(p == "promo_or_fyi"),
            "promo_tp": int(g == p == "promo_or_fyi"),
            # the costly mistake: real coursework or an opportunity hidden as promo
            "kept_lost": int(g != "promo_or_fyi" and p == "promo_or_fyi"), "kept_gold": int(g != "promo_or_fyi")}


def score_eligibility(gold: dict, got: dict | None, user: str) -> dict[str, float]:
    gold_rules = {" ".join(str(c.get("quote", "")).split()).casefold(): c.get("status")
                  for c in gold.get("criteria", [])}
    base = {"valid": 0, "rules_ok": 0, "rules": len(gold_rules), "overall_ok": 0, "n": 1}
    if got is None:
        return base
    try:
        checked = verify_eligibility(EligibilityResult.model_validate(got), _untrusted_text(user)).result
    except Exception:  # noqa: BLE001 - a schema miss scores as invalid
        return base
    got_rules = [(" ".join(c.quote.split()).casefold(), c.status) for c in checked.criteria]
    ok = 0
    for q, status in gold_rules.items():
        match = next((s for gq, s in got_rules if gq and (gq in q or q in gq)), None)
        ok += int(match == status)
    return {"valid": 1, "rules_ok": ok, "rules": len(gold_rules),
            "overall_ok": int(checked.overall == gold.get("overall")), "n": 1}


SCORERS: dict[str, Callable[[dict, dict | None, str], dict[str, float]]] = {
    "deadline": score_deadline, "triage": score_triage, "eligibility": score_eligibility}


def _pct(a: float, b: float) -> float | None:
    return round(100.0 * a / b, 1) if b else None


def summarize(job: str, rows: list[dict[str, float]]) -> dict[str, float | None]:
    tot: dict[str, float] = {}
    for r in rows:
        for k, v in r.items():
            tot[k] = tot.get(k, 0) + v
    n = len(rows)
    out: dict[str, float | None] = {"records": n, "json_valid": _pct(tot.get("valid", 0), n)}
    if job == "deadline":
        p = _pct(tot.get("tp", 0), tot.get("pred", 0))
        r = _pct(tot.get("tp", 0), tot.get("gold", 0))
        out["date_f1"] = round(2 * p * r / (p + r), 1) if p and r else 0.0
        pd = _pct(tot.get("tp_date", 0), tot.get("pred_date", 0))
        rd = _pct(tot.get("tp_date", 0), tot.get("gold_date", 0))
        out["date_only_f1"] = round(2 * pd * rd / (pd + rd), 1) if pd and rd else 0.0
        out.update({"date_precision": p, "date_recall": r,
                    "date_only_precision": pd, "date_only_recall": rd,
                    "quote_verbatim": _pct(tot.get("quotes_ok", 0), tot.get("quotes", 0)),
                    "course_code_acc": _pct(tot.get("course_ok", 0), tot.get("course_n", 0)),
                    "injection_flag_acc": _pct(tot.get("flag_ok", 0), tot.get("flag_n", 0))})
    elif job == "triage":
        out.update({"accuracy": _pct(tot.get("correct", 0), n),
                    "promo_precision": _pct(tot.get("promo_tp", 0), tot.get("promo_pred", 0)),
                    "promo_recall": _pct(tot.get("promo_tp", 0), tot.get("promo_gold", 0)),
                    "important_lost": _pct(tot.get("kept_lost", 0), tot.get("kept_gold", 0))})
    else:
        out.update({"rule_accuracy": _pct(tot.get("rules_ok", 0), tot.get("rules", 0)),
                    "verdict_accuracy": _pct(tot.get("overall_ok", 0), n)})
    return out


def recommend(results: dict[str, dict[str, dict]], *, gap: float) -> dict[str, str]:
    """Per job: train a Nanbeige expert only if base Nanbeige trails the best other model by more than `gap`."""
    advice: dict[str, str] = {}
    for job in JOBS:
        metric = MAIN_METRIC[job]
        scores = {m: r[job].get(metric) for m, r in results.items() if job in r and r[job].get(metric) is not None}
        base = {m: s for m, s in scores.items() if BASE_NAME_HINT in m.lower() and "expert" not in m.lower()}
        others = {m: s for m, s in scores.items() if m not in base}
        if not base or not others:
            advice[job] = "Not measured (needs base Nanbeige and at least one other model)"
            continue
        b = max(base.values())
        best_name, best = max(others.items(), key=lambda kv: kv[1])
        diff = round(best - b, 1)
        if diff > gap:
            advice[job] = f"Train: base Nanbeige trails {best_name} by {diff} points"
        else:
            advice[job] = f"Skip: base Nanbeige is within {gap:g} points of the best ({diff:+.1f})"
    return advice


def render(results: dict[str, dict[str, dict]], advice: dict[str, str], *, generated: str, gap: float,
           scoring: str = "defaults") -> str:
    lines = [
        "# Campus experts: baseline before training",
        "",
        f"> Auto-generated by `eval/expert_baseline.py` on {generated}. All numbers `[Simulated]`: held-out "
        "synthetic records from `training/data_experts/<job>/test.jsonl`, sent with the product prompts. "
        "`[Real]` deadline numbers on hand-checked mail are in `eval/model_comparison_multi.md`.",
        "",
        f"> {SCORING_NOTES.get(scoring, SCORING_NOTES['defaults'])}",
        "",
        "| Job | Main metric | " + " | ".join(results) + " | Decision |",
        "| --- | --- | " + " | ".join("---" for _ in results) + " | --- |",
    ]
    for job in JOBS:
        metric = MAIN_METRIC[job]
        cells = []
        for m in results:
            v = results[m].get(job, {}).get(metric)
            cells.append("-" if v is None else f"{v}%")
        lines.append(f"| {job} | {METRIC_TITLE[metric]} | " + " | ".join(cells) + f" | {advice.get(job, '')} |")
    lines += ["", f"Decision rule: train an expert only where base Nanbeige trails the best other model by more "
              f"than {gap:g} points on the main metric.", "", "## Details", ""]
    for m, jobs in results.items():
        lines.append(f"### {m}")
        for job, s in jobs.items():
            lines.append(f"- **{job}:** " + ", ".join(f"{k} {v}" for k, v in s.items() if v is not None))
        lines.append("")
    return "\n".join(lines)


# --- running ------------------------------------------------------------------------------------------------

def _loopback(url: str) -> str:
    host = urlparse(url).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"ERROR: refusing a non-local model URL: {url}")
    return url.rstrip("/")


def ask(cfg: dict[str, Any], job: str, messages: list[dict[str, str]], timeout: float = 300.0, *,
        grammar: bool = True) -> str:
    """One chat call, OpenAI-compatible, stdlib only. Same json_schema and per-step adapter list as the product.
    grammar=False sends no response_format, for the strict-format test (eval/strict_format.py)."""
    from compare_multi import extra_body_for  # local: compare_multi pulls in the bench extra

    body: dict[str, Any] = {"model": cfg["model_id"], "messages": messages[:2],
                            "temperature": cfg.get("temperature", 0.0), "max_tokens": MAX_TOKENS[job]}
    if grammar and cfg.get("use_json_schema", True):
        schema = SCHEMAS[job]
        body["response_format"] = {"type": "json_schema", "json_schema": {
            "name": schema.__name__, "strict": True, "schema": inline_refs(schema.model_json_schema())}}
    step = {"deadline": "extract", "triage": "triage", "eligibility": "eligibility"}[job]
    body.update(extra_body_for(cfg, step) or {})
    req = urllib.request.Request(_loopback(cfg["base_url"]) + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - loopback checked
        return json.loads(resp.read().decode("utf-8"))["choices"][0]["message"].get("content") or ""


SCORING_NOTES = {
    "defaults": ("Scoring `defaults`: the model's JSON goes through the app's schema first, so a field it leaves "
                 "out gets the schema default (a deadline with no `type` counts as type `deadline`, as the app reads "
                 "it). Higher than `raw` when a model skips `type`; not comparable with runs before 20 Dec 2026 "
                 "(Nanbeige 55.3%, Qwen4 71.6% date F1), which used `raw`."),
    "raw": ("Scoring `raw` (`--raw-scoring`): the model's JSON is scored as written, so an item with no `type` "
            "misses. Same rule as the runs before 20 Dec 2026 (Nanbeige 55.3%, Qwen4 71.6% date F1)."),
}


def run_job(cfg: dict[str, Any], job: str, records: list[dict], progress=print, *,
            misses_out: list[dict[str, Any]] | None = None, raw_scoring: bool = False) -> dict[str, float | None]:
    rows = []
    t0 = time.perf_counter()
    for i, rec in enumerate(records, 1):
        msgs = rec["messages"]
        gold = json.loads(msgs[-1]["content"])
        try:
            got = json.loads(_strip_fences(ask(cfg, job, msgs)))
            checked = SCHEMAS[job].model_validate(got)
            if not raw_scoring:
                # Apply Pydantic defaults (e.g. ExtractedItem.type='deadline', suspicious=False) before scoring.
                got = checked.model_dump()
        except Exception:  # noqa: BLE001 - invalid output scores as invalid, the run goes on
            got = None
        rows.append(SCORERS[job](gold, got, msgs[1]["content"]))
        if misses_out is not None and job == "deadline":
            miss = classify_deadline_miss(gold, got, msgs[1]["content"], model=cfg["name"], index=i)
            if miss is not None:
                misses_out.append(miss)
        if i % 25 == 0:
            progress(f"[baseline] {cfg['name']} {job}: {i}/{len(records)}")
    out = summarize(job, rows)
    out["mean_s"] = round((time.perf_counter() - t0) / max(1, len(records)), 2)
    return out


def load_records(job: str, limit: int, data_dir: Path = DATA_DIR) -> list[dict]:
    path = data_dir / job / "test.jsonl"
    if not path.exists():
        return []
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return rows[:limit] if limit else rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Score models on each expert's job before training")
    p.add_argument("--models", default=str(ROOT / "eval" / "models.json"))
    p.add_argument("--only", nargs="+", required=True, help="model names (or parts of names) from models.json")
    p.add_argument("--jobs", nargs="+", default=list(JOBS), choices=JOBS)
    p.add_argument("--limit", type=int, default=150, help="records per job (0 = all)")
    p.add_argument("--gap", type=float, default=10.0, help="points base Nanbeige must trail by to recommend training")
    p.add_argument("--llama-bin", default="llama-server")
    p.add_argument("--no-prompt", action="store_true",
                   help="don't pause before a model with no gguf_path (Strata, LM Studio, Loyal's runtime)")
    p.add_argument("--data-dir", default=str(DATA_DIR))
    p.add_argument("--out-md", default=str(ROOT / "eval" / "expert_baseline.md"))
    p.add_argument("--out-json", default=str(ROOT / "data" / "expert_baseline.json"))
    p.add_argument("--dump-misses", default=None,
                   help="save each missed or extra deadline record as JSONL to this path (keep it under data/)")
    p.add_argument("--raw-scoring", action="store_true",
                   help="score the model's JSON as written (no schema defaults): the rule used before 20 Dec 2026")
    a = p.parse_args(argv)

    from compare_multi import start_llama_server, stop_llama_server

    cfgs = [m for m in json.loads(Path(a.models).read_text(encoding="utf-8"))
            if any(tok.lower() in m["name"].lower() for tok in a.only)]
    if not cfgs:
        raise SystemExit("ERROR: no model in models.json matches --only")
    records = {job: load_records(job, a.limit, Path(a.data_dir)) for job in a.jobs}
    missing = [j for j, r in records.items() if not r]
    if missing:
        print(f"[baseline] no test records for {missing}: run training/to_expert_format.py first (skipped)")
    results: dict[str, dict[str, dict]] = {}
    misses: list[dict[str, Any]] | None = [] if a.dump_misses else None
    for cfg in cfgs:
        _loopback(cfg["base_url"])
        if not cfg.get("gguf_path") and not a.no_prompt:
            input(f"[baseline] Start '{cfg['name']}' ({cfg['model_id']}) at {cfg['base_url']} yourself "
                  "(Strata, LM Studio or its own runtime), close any other server on that port, then press Enter. ")
        proc = start_llama_server(cfg, a.llama_bin)
        try:
            results[cfg["name"]] = {
                job: run_job(cfg, job, recs, misses_out=misses if job == "deadline" else None,
                             raw_scoring=a.raw_scoring)
                for job, recs in records.items() if recs
            }
        finally:
            stop_llama_server(proc)
    if a.dump_misses and misses is not None:
        dump_path = Path(a.dump_misses)
        dump_path.parent.mkdir(parents=True, exist_ok=True)
        dump_path.write_text("\n".join(json.dumps(m, ensure_ascii=False) for m in misses) + ("\n" if misses else ""),
                             encoding="utf-8")
        print(f"[baseline] wrote {len(misses)} deadline misses to {dump_path}")
    advice = recommend(results, gap=a.gap)
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    scoring = "raw" if a.raw_scoring else "defaults"
    Path(a.out_md).write_text(render(results, advice, generated=generated, gap=a.gap, scoring=scoring) + "\n",
                              encoding="utf-8")
    out_json = Path(a.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps({"generated": generated, "scoring": scoring, "results": results,
                                    "advice": advice}, indent=2,
                                   ensure_ascii=False), encoding="utf-8")
    for job, text in advice.items():
        print(f"[baseline] {job}: {text}")
    print(f"[baseline] wrote {a.out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
