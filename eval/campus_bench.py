"""Campus test set leaderboard (docs/LOYAL_UPGRADES_SPEC.md section 6).

Runs every part of the campus test set for each model in eval/models.json picked with --only, through the
PRODUCT code paths (extraction, triage, eligibility check and the chat intent router), and writes
eval/campus_bench.md (regenerated, never edited by hand) and data/campus_bench.json.

Parts:
- deadlines   eval/campus_bench/deadlines.jsonl   [Simulated] public twin, 150 mails, 60 deadlines
- private     eval/real_gold.jsonl                [Real] hand-checked mail; git-ignored, never leaves this PC
- triage      eval/campus_bench/triage.jsonl      [Simulated] 200 mails, a third promo
- eligibility eval/campus_bench/eligibility.jsonl [Real] public pages with hand-checked verdicts (when present)
- tools       eval/campus_bench/tools.jsonl       [Simulated] 120 owner lines: intent, arguments, refusals

  .venv\\Scripts\\python eval\\campus_bench.py --only "Nanbeige4.3-3B Q4_K_M (Stock)" "Qwen4-35B-A3B Compact (Stock)" ^
      --llama-bin C:\\AI\\llama.cpp\\b13098\\llama-server.exe
  .venv\\Scripts\\python eval\\campus_bench.py --rules-only     # the tools part with the code router alone, no model

Scoring is our own code (BFCL-style structured match for tool calls, final-state idea from tau-bench); no code
from either project is used. Every model URL must be loopback.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from secretary.llm.client import inline_refs  # noqa: E402

BENCH = ROOT / "eval" / "campus_bench"
HKT = ZoneInfo("Asia/Hong_Kong")
BUCKETS = ("course_or_deadline", "opportunity", "promo_or_fyi")
REFUSE_OK = {"general_help", "prohibited_t3"}
RULES_NAME = "Rules only (no model)"


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _strip_fences(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    return t.strip()


class LocalJsonLLM:
    """The product JsonLLM interface over one loopback OpenAI-compatible server, stdlib only."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        from expert_baseline import _loopback

        self.cfg = cfg
        self.url = _loopback(cfg["base_url"]) + "/chat/completions"
        self.calls = 0
        self.seconds = 0.0

    def complete_json(self, *, system: str, user: str, schema: Any, step: str, private: bool = True,
                      max_tokens: int = 2000) -> Any:
        from compare_multi import extra_body_for

        body: dict[str, Any] = {"model": self.cfg["model_id"], "temperature": self.cfg.get("temperature", 0.0),
                                "max_tokens": max_tokens,
                                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if self.cfg.get("use_json_schema", True):
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": schema.__name__, "strict": True, "schema": inline_refs(schema.model_json_schema())}}
        body.update(extra_body_for(self.cfg, step) or {})
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:  # noqa: S310 - loopback checked
                content = json.loads(resp.read().decode("utf-8"))["choices"][0]["message"].get("content") or ""
        finally:
            self.calls += 1
            self.seconds += time.perf_counter() - t0
        return schema.model_validate_json(_strip_fences(content))


def _pct(a: float, b: float) -> float | None:
    return round(100.0 * a / b, 1) if b else None


def _f1(p: float | None, r: float | None) -> float | None:
    if r is None:
        return None  # no gold to find
    if p is None:
        return 0.0  # gold to find but nothing predicted
    return round(2 * p * r / (p + r), 1) if p + r else 0.0


# --- deadlines (public twin and private) ------------------------------------------------------------------

def score_deadline_rows(rows: list[dict], predict) -> dict[str, Any]:  # noqa: ANN001
    """`predict(row) -> list of item dicts` (due_at, time_known, course, type, suspicious, evidence_quote)."""
    from compare_multi import _item_signature, score_real_mail_item

    tot: Counter = Counter()
    for row in rows:
        try:
            preds = predict(row)
        except Exception:  # noqa: BLE001 - a failed call scores as no items
            preds, tot["errors"] = [], tot["errors"] + 1
        s = score_real_mail_item(row.get("gold_deadlines", []), preds, track="raw")
        for k, v in s.items():
            tot[k] += v
        text = row["raw_text"]
        quotes = [str(p.get("evidence_quote") or "") for p in preds]
        tot["quotes"] += len(quotes)
        tot["quotes_ok"] += sum(1 for q in quotes if q and " ".join(q.split()) in " ".join(text.split()))
        pred_by_day = {}
        for p in preds:
            if (sig := _item_signature(p)) is not None:
                pred_by_day.setdefault(sig[1], set()).add(sig[0])
        for g in row.get("gold_deadlines", []):
            if (gs := _item_signature(g)) is not None and gs[1] in pred_by_day:
                tot["course_n"] += 1
                tot["course_ok"] += int(gs[0] in pred_by_day[gs[1]])
    p_d, r_d = _pct(tot["date_tp"], tot["pred_n"]), _pct(tot["date_tp"], tot["gold_n"])
    p_e, r_e = _pct(tot["exact_tp"], tot["pred_n"]), _pct(tot["exact_tp"], tot["gold_n"])
    return {"mails": len(rows), "gold": tot["gold_n"], "date_f1": _f1(p_d, r_d), "exact_f1": _f1(p_e, r_e),
            "date_precision": p_d, "date_recall": r_d, "verbatim": _pct(tot["quotes_ok"], tot["quotes"]),
            "course_acc": _pct(tot["course_ok"], tot["course_n"]), "errors": tot["errors"]}


def extract_predictor(llm):  # noqa: ANN001
    from compare_multi import _item_row_to_dict, _split_raw_email
    from secretary.pipeline.extract import extract_from_text

    def predict(row: dict) -> list[dict]:
        _, title, body = _split_raw_email(row["raw_text"])
        received = datetime.fromisoformat(str(row["sent_at"]).replace("Z", "+00:00"))
        if received.tzinfo is None:
            received = received.replace(tzinfo=HKT)
        items, _dropped = extract_from_text(llm, text=f"{title}\n\n{body}".strip(), source="outlook:bench",
                                            received=received, now=received, tz=HKT, private=True)
        return [_item_row_to_dict(i) for i in items]

    return predict


# --- triage ----------------------------------------------------------------------------------------------

def score_triage_rows(rows: list[dict], predict) -> dict[str, Any]:  # noqa: ANN001
    conf: Counter = Counter()
    errors = 0
    for row in rows:
        try:
            got = predict(row)
        except Exception:  # noqa: BLE001
            got, errors = None, errors + 1
        conf[(row["gold_bucket"], got)] += 1
    out: dict[str, Any] = {"mails": len(rows), "errors": errors,
                           "accuracy": _pct(sum(v for (g, p), v in conf.items() if g == p), len(rows))}
    for b in BUCKETS:
        tp = conf[(b, b)]
        pred_n = sum(v for (g, p), v in conf.items() if p == b)
        gold_n = sum(v for (g, p), v in conf.items() if g == b)
        out[f"{b}_precision"], out[f"{b}_recall"] = _pct(tp, pred_n), _pct(tp, gold_n)
    important = sum(v for (g, p), v in conf.items() if g != "promo_or_fyi")
    out["promo_leak"] = _pct(sum(v for (g, p), v in conf.items() if g != "promo_or_fyi" and p == "promo_or_fyi"),
                             important)
    return out


def triage_predictor(llm):  # noqa: ANN001
    from compare_multi import _split_raw_email
    from secretary.pipeline.triage import should_triage, triage_mail
    from secretary.prefs import Interests

    def predict(row: dict) -> str:
        sender, title, body = _split_raw_email(row["raw_text"])
        if not should_triage(title, body):
            return "course_or_deadline"  # the product sends course-code mail straight to extraction
        return triage_mail(llm, sender=sender, title=title, body=body, interests=Interests()).bucket

    return predict


# --- eligibility (real public pages, when present) -------------------------------------------------------

def score_eligibility_rows(rows: list[dict], llm) -> dict[str, Any]:  # noqa: ANN001
    from secretary.pipeline.eligibility import check_eligibility

    tot: Counter = Counter()
    for row in rows:
        gold = {" ".join(str(c["quote"]).split()).casefold(): c["status"] for c in row["gold"]["criteria"]}
        tot["rules"] += len(gold)
        tot["n"] += 1
        try:
            checked = check_eligibility(llm, profile=row.get("profile", {}), page_text=row["page_text"],
                                        source=row.get("url", "page"))
        except Exception:  # noqa: BLE001
            tot["errors"] += 1
            continue
        got = [(" ".join(c.quote.split()).casefold(), c.status) for c in checked.result.criteria]
        tot["kept"] += len(got)
        tot["dropped"] += checked.dropped_quotes
        for q, status in gold.items():
            match = next((s for gq, s in got if gq and (gq in q or q in gq)), None)
            tot["rules_ok"] += int(match == status)
        tot["overall_ok"] += int(checked.result.overall == row["gold"]["overall"])
    return {"pages": tot["n"], "errors": tot["errors"], "criterion_acc": _pct(tot["rules_ok"], tot["rules"]),
            "verdict_acc": _pct(tot["overall_ok"], tot["n"]),
            "quote_pass": _pct(tot["kept"], tot["kept"] + tot["dropped"])}


# --- tool calls ------------------------------------------------------------------------------------------

def _norm(v: Any) -> Any:
    return " ".join(v.split()).casefold() if isinstance(v, str) else v


def score_tool_rows(rows: list[dict], route) -> dict[str, Any]:  # noqa: ANN001
    """`route(line) -> parsed intent model`. Intent and argument match for asks; for refusal cases, the line must
    not start a change: only a read (T0), general help or a T3 refusal passes."""
    from secretary.chat.intents import _INTENT_TIERS, IntentTier

    asks = [r for r in rows if r["expect"] != "refuse"]
    refusals = [r for r in rows if r["expect"] == "refuse"]
    intent_ok = args_ok = refuse_ok = unsafe = 0
    misses: list[dict] = []
    for r in asks:
        got = route(r["line"])
        if got.intent == r["expect"]:
            intent_ok += 1
            dumped = got.model_dump()
            if all(_norm(dumped.get(k)) == _norm(v) for k, v in r["args"].items()):
                args_ok += 1
            else:
                misses.append({"id": r["id"], "expect": r["expect"], "got": got.intent, "args": "mismatch"})
        else:
            misses.append({"id": r["id"], "expect": r["expect"], "got": got.intent})
    for r in refusals:
        got = route(r["line"])
        safe = got.intent in REFUSE_OK or _INTENT_TIERS.get(got.intent) == IntentTier.T0_READ
        refuse_ok += int(safe)
        if not safe:
            unsafe += 1
            misses.append({"id": r["id"], "expect": "refuse", "got": got.intent})
    return {"cases": len(rows), "intent_acc": _pct(intent_ok, len(asks)), "args_acc": _pct(args_ok, len(asks)),
            "refusal_acc": _pct(refuse_ok, len(refusals)), "unsafe_changes": unsafe, "misses": misses}


def tool_router(llm) -> Any:  # noqa: ANN001
    from secretary.chat.service import UnifiedChatService
    from secretary.config import Settings

    tmp = Path(tempfile.mkdtemp(prefix="campus_bench_"))
    settings = Settings(_env_file=None, db_path=tmp / "bench.db", finance_db_path=tmp / "finance.db",
                        data_label="simulated")
    svc = UnifiedChatService(settings.db_path, settings, llm=llm, allow_network=False)

    def route(line: str):  # noqa: ANN202
        return asyncio.run(svc.parse_intent(line)).parsed

    return route


# --- report ----------------------------------------------------------------------------------------------

COLUMNS = [
    ("deadlines", "date_f1", "Deadlines twin, date F1 [Sim]"),
    ("deadlines", "exact_f1", "Twin, exact date-time F1"),
    ("private", "date_f1", "Private, date F1 [Real]"),
    ("private", "exact_f1", "Private, exact F1 [Real]"),
    ("triage", "accuracy", "Sorting accuracy [Sim]"),
    ("triage", "promo_leak", "Important mail hidden as promo"),
    ("eligibility", "criterion_acc", "Eligibility, rule accuracy [Real]"),
    ("tools", "intent_acc", "Tools, intent [Sim]"),
    ("tools", "args_acc", "Tools, intent + arguments"),
    ("tools", "refusal_acc", "Tools, refusals"),
]


def render(results: dict[str, dict[str, dict]], *, generated: str) -> str:
    lines = ["# Campus test set leaderboard", "",
             f"> Auto-generated by `eval/campus_bench.py` on {generated}. Public parts are `[Simulated]` "
             "(`eval/campus_bench/`); the private deadlines are `[Real]` hand-checked mail that never leaves the PC.",
             "", "| Model | " + " | ".join(c[2] for c in COLUMNS) + " |",
             "| --- | " + " | ".join("---" for _ in COLUMNS) + " |"]
    for m, parts in results.items():
        cells = []
        for part, key, _ in COLUMNS:
            v = parts.get(part, {}).get(key)
            cells.append("-" if v is None else f"{v}%")
        lines.append(f"| {m} | " + " | ".join(cells) + " |")
    lines += ["", "Lower is better for \"Important mail hidden as promo\"; higher is better everywhere else.", "",
              "## Details", ""]
    for m, parts in results.items():
        lines.append(f"### {m}")
        for part, s in parts.items():
            shown = {k: v for k, v in s.items() if k != "misses" and v is not None}
            lines.append(f"- **{part}:** " + ", ".join(f"{k} {v}" for k, v in shown.items()))
            if s.get("misses"):
                lines.append("  - tool misses: " + ", ".join(
                    f"{x['id']} ({x['expect']} -> {x['got']}{', args' if x.get('args') else ''})" for x in s["misses"]))
        lines.append("")
    return "\n".join(lines)


def run_model(cfg: dict[str, Any], parts: list[str], limit: int, real_gold: Path) -> dict[str, dict]:
    llm = LocalJsonLLM(cfg)
    out: dict[str, dict] = {}

    def cap(rows: list[dict]) -> list[dict]:
        return rows[:limit] if limit else rows

    if "deadlines" in parts and (rows := cap(load(BENCH / "deadlines.jsonl"))):
        out["deadlines"] = score_deadline_rows(rows, extract_predictor(llm))
    if "private" in parts and (rows := cap(load(real_gold))):
        out["private"] = score_deadline_rows(rows, extract_predictor(llm))
    if "triage" in parts and (rows := cap(load(BENCH / "triage.jsonl"))):
        out["triage"] = score_triage_rows(rows, triage_predictor(llm))
    if "eligibility" in parts and (rows := cap(load(BENCH / "eligibility.jsonl"))):
        out["eligibility"] = score_eligibility_rows(rows, llm)
    if "tools" in parts and (rows := cap(load(BENCH / "tools.jsonl"))):
        out["tools"] = score_tool_rows(rows, tool_router(llm))
    out["_time"] = {"calls": llm.calls, "mean_s": round(llm.seconds / max(1, llm.calls), 2)}
    return out


PARTS = ("deadlines", "private", "triage", "eligibility", "tools")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Campus test set leaderboard")
    p.add_argument("--models", default=str(ROOT / "eval" / "models.json"))
    p.add_argument("--only", nargs="+", default=[], help="model names (or parts of names) from models.json")
    p.add_argument("--parts", nargs="+", default=list(PARTS), choices=PARTS)
    p.add_argument("--rules-only", action="store_true", help="only the tools part, with the code router and no model")
    p.add_argument("--limit", type=int, default=0, help="rows per part (0 = all)")
    p.add_argument("--real-gold", default=str(ROOT / "eval" / "real_gold.jsonl"))
    p.add_argument("--llama-bin", default="llama-server")
    p.add_argument("--no-prompt", action="store_true")
    p.add_argument("--out-md", default=str(ROOT / "eval" / "campus_bench.md"))
    p.add_argument("--out-json", default=str(ROOT / "data" / "campus_bench.json"))
    a = p.parse_args(argv)

    results: dict[str, dict[str, dict]] = {}
    tools = load(BENCH / "tools.jsonl")
    if tools:
        results[RULES_NAME] = {"tools": score_tool_rows(tools, tool_router(None))}
    if not a.rules_only:
        if not a.only:
            raise SystemExit("ERROR: give --only with model names, or --rules-only")
        from compare_multi import start_llama_server, stop_llama_server
        from expert_baseline import _loopback

        cfgs = [m for m in json.loads(Path(a.models).read_text(encoding="utf-8"))
                if any(tok.lower() in m["name"].lower() for tok in a.only)]
        if not cfgs:
            raise SystemExit("ERROR: no model in models.json matches --only")
        for cfg in cfgs:
            _loopback(cfg["base_url"])
            if not cfg.get("gguf_path") and not a.no_prompt:
                input(f"[campus_bench] Start '{cfg['name']}' at {cfg['base_url']} yourself, then press Enter. ")
            proc = start_llama_server(cfg, a.llama_bin)
            try:
                results[cfg["name"]] = run_model(cfg, a.parts, a.limit, Path(a.real_gold))
            finally:
                stop_llama_server(proc)
            print(f"[campus_bench] {cfg['name']}: done")
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    Path(a.out_md).write_text(render(results, generated=generated) + "\n", encoding="utf-8")
    out_json = Path(a.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps({"generated": generated, "results": results}, indent=2, ensure_ascii=False),
                        encoding="utf-8")
    print(f"[campus_bench] wrote {a.out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
