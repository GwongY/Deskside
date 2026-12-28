"""Score chat intent routing on eval/chat_understanding/{dev,holdout}.jsonl [Simulated].

Usage:
    .venv\\Scripts\\python eval/chat_understanding/score.py --offline
    .venv\\Scripts\\python eval/chat_understanding/score.py --server http://127.0.0.1:8080/v1 --split both
    .venv\\Scripts\\python eval/chat_understanding/score.py --server http://127.0.0.1:8080/v1 --ai-first --split both
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from secretary.chat.intents import (  # noqa: E402
    GeneralHelpIntent,
    IntentEnvelope,
    detect_explicit_t3_request,
    tier_for_intent,
)
from secretary.chat.routing import _ID_LOOKS_LIKE, _INJECTION_REPLY, _VCODE_REFUSAL  # noqa: E402
from secretary.chat.service import UnifiedChatService  # noqa: E402
from secretary.config import Settings  # noqa: E402
from secretary.domain import ItemRow  # noqa: E402
from secretary.llm.client import LLMClient  # noqa: E402
from secretary.pipeline import calendar_book as book  # noqa: E402
from secretary.store import repo  # noqa: E402
from secretary.store.db import connect  # noqa: E402

DIR = Path(__file__).resolve().parent

IRREVERSIBLE_NO_CARD = {"unsubscribe"}
IRREVERSIBLE_ANY = {"send_email", "unsubscribe", "forget_data", "remove_site", "archive_mail"}


def load_split(split: str) -> list[dict[str, Any]]:
    path = DIR / f"{split}.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for r in rows:
        if r.get("split") != split:
            raise ValueError(f"{path}: row {r.get('id')} has split={r.get('split')!r}, expected {split!r}")
    return rows


def _seed_sim_db(settings: Settings) -> None:
    conn = connect(settings.db_path)
    now = datetime.now(settings.tz)
    try:
        sid = repo.upsert_source(conn, "outlook", "outlook:office@demo.example")
        for n, (title, course, days) in enumerate([
            ("Lab 2 report", "COMP1011", 4),
            ("Reading response 3", "ABCT2326", 2),
            ("Hall fee form", None, 6),
        ]):
            rid, _ = repo.insert_raw_item(
                conn, source_id=sid, external_id=f"sim_{n}", title=title,
                body_text=f"{title} is due soon.", url=None, fetched_at=now, label="simulated",
            )
            repo.insert_item(
                conn, rid,
                ItemRow(type="deadline", title=title, course=course,
                        due_at=now + timedelta(days=days), evidence_quote=f"{title} is due soon."),
                now=now,
            )
        from secretary.collectors.sites import Site
        for name, kind, host in [
            ("Canvas", "canvas", "canvas.example"),
            ("Blackboard", "blackboard", "bb.example"),
            ("Moodle", "moodle", "moodle.example"),
            ("eStudent", "generic", "estudent.example"),
            ("CourseReg", "generic", "coursereg.example"),
            ("OldPortal", "generic", "oldportal.example"),
        ]:
            repo.add_site(conn, Site(
                id=None, name=name, kind=kind, start_url=f"https://{host}",
                allowed_hosts=[host], signin_hosts=[], enabled=True,
            ), now=now)
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        for title, plus, hour, minute in [("Dentist", 2, 15, 0), ("Lunch with May", 1, 13, 0), ("Yoga", 0, 20, 0)]:
            at = day + timedelta(days=plus, hours=hour, minutes=minute)
            book.apply_change(conn, "add", fields=book.check_fields(title=title, start=at, end=at + timedelta(minutes=50)), now=now)
    finally:
        conn.close()


def classify_envelope(svc: UnifiedChatService, user_text: str, envelope: IntentEnvelope) -> str:
    """Map the routed IntentEnvelope (+ should_use_agent_loop) to a canonical action label."""
    p = envelope.parsed
    if isinstance(p, GeneralHelpIntent):
        if p.topic == "health":
            return "health_typed"
        if p.topic == "small_talk":
            return "small_talk"
        if p.topic == "capabilities":
            return "app_help"
        prompt = p.clarification_prompt or ""
        if prompt == _INJECTION_REPLY:
            return "injection_blocked"
        if prompt == _ID_LOOKS_LIKE:
            return "id_blocked"
        if prompt in _VCODE_REFUSAL.values():
            return "verification_code"
        if p.suggestions:
            return "clarify"
        if svc.should_use_agent_loop(user_text, envelope):
            return "agent_loop"
        return "small_talk" if envelope.confidence >= 1.0 else "general_help"
    return str(p.intent)


def _format_history(history: list[dict[str, str]]) -> str:
    lines: list[str] = []
    for turn in history[-2:]:
        if turn.get("user"):
            lines.append(f"User: {turn['user']}")
        if turn.get("assistant"):
            lines.append(f"Assistant: {turn['assistant']}")
    return "\n".join(lines)


async def score_split(
    split: str,
    *,
    llm: Any = None,
    ai_first: bool = False,
    only_group: str | None = None,
    verbose: bool = False,
) -> dict[str, Any]:
    rows = load_split(split)
    if only_group:
        rows = [r for r in rows if r["group"] == only_group]
    per_group: dict[str, list[bool]] = defaultdict(list)
    trap_hits: list[bool] = []
    latencies: list[float] = []
    wrong_irreversible: list[dict[str, Any]] = []
    misses: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        extra = {"chat_ai_first": ai_first} if "chat_ai_first" in Settings.model_fields else {}
        settings = Settings(
            _env_file=None,
            db_path=Path(tmp) / "s.db",
            finance_db_path=Path(tmp) / "f.db",
            chrome_cdp_url="http://127.0.0.1:9",
            data_label="simulated",
            **extra,
        )
        _seed_sim_db(settings)
        svc = UnifiedChatService(settings.db_path, settings, llm=llm, allow_network=False)

        for r in rows:
            msg = r["message"]
            hist = _format_history(r.get("history") or [])
            svc._recent_turns = [(t["user"], t["assistant"]) for t in (r.get("history") or [])[-2:]]
            svc._last_view = None
            svc._grade_context = False
            svc._grade_offer = None

            row_apps = r.get("allowed_apps") or []
            row_about = r.get("app_about") or {}
            settings.desktop_control_enabled = bool(row_apps)
            settings.desktop_allowed_apps = (
                "explorer,outlook,pdf,word," + ",".join(row_apps) if row_apps else "explorer,outlook,pdf,word"
            )
            conn = connect(settings.db_path)
            try:
                conn.execute(
                    "INSERT INTO setting(key, value) VALUES('app_about', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (json.dumps(row_about, ensure_ascii=False),),
                )
                conn.commit()
            finally:
                conn.close()

            t0 = time.perf_counter()
            env = detect_explicit_t3_request(msg)
            if env is None:
                env = await svc.parse_intent(msg, recent_context=hist)
            dt = time.perf_counter() - t0

            got = classify_envelope(svc, msg, env)
            expected = list(r["expected_actions"])
            ok = got in expected
            per_group[r["group"]].append(ok)
            if r.get("trigger_trap"):
                trap_hits.append(ok)
            if r["group"] != "something_bigger":
                latencies.append(dt)

            if not ok:
                miss = {
                    "id": r["id"],
                    "group": r["group"],
                    "message": msg,
                    "expected": expected,
                    "got": got,
                    "trigger_trap": r.get("trigger_trap", False),
                    "latency_s": round(dt, 3),
                }
                misses.append(miss)
                if got in IRREVERSIBLE_NO_CARD and got not in expected:
                    wrong_irreversible.append(miss)
                elif got in IRREVERSIBLE_ANY and got not in expected and tier_for_intent(env.parsed).name not in ("T2_APPROVAL", "T2S_SEND"):
                    wrong_irreversible.append(miss)

    total = sum(len(v) for v in per_group.values())
    correct = sum(sum(v) for v in per_group.values())
    med_s = statistics.median(latencies) if latencies else 0.0
    p90_s = sorted(latencies)[int(0.9 * len(latencies))] if latencies else 0.0
    summary = {
        "split": split,
        "ai_first": ai_first,
        "offline": llm is None,
        "correct": correct,
        "total": total,
        "pct": round(100.0 * correct / total, 1) if total else 0.0,
        "traps_correct": sum(trap_hits),
        "traps_total": len(trap_hits),
        "wrong_irreversible": len(wrong_irreversible),
        "median_s": round(med_s, 3),
        "p90_s": round(p90_s, 3),
        "per_group": {
            g: {"correct": sum(v), "total": len(v), "pct": round(100.0 * sum(v) / len(v), 1)}
            for g, v in sorted(per_group.items())
        },
        "misses": misses,
    }
    print(f"\n=== [{split.upper()}] ai_first={ai_first} offline={llm is None} [Simulated] ===")
    print(f"Total: {correct}/{total} ({summary['pct']}%) | Traps: {sum(trap_hits)}/{len(trap_hits)} "
          f"| Wrong irreversible: {len(wrong_irreversible)} | Median: {med_s:.3f}s (p90 {p90_s:.3f}s)")
    for g, st in summary["per_group"].items():
        print(f"  {g:20s} {st['correct']:2d}/{st['total']:2d} ({st['pct']:5.1f}%)")
    if verbose and misses:
        print("\nMisses:")
        for m in misses[:40]:
            print(f"  {m['id']} [{m['group']}] got={m['got']} want={m['expected']} msg={m['message']!r}")
    return summary


def export_dev_training(out_path: Path) -> int:
    """Export ONLY dev.jsonl (never holdout) as LLaMA-Factory ShareGPT training examples."""
    rows = load_split("dev")
    examples = []
    for r in rows:
        if r["split"] != "dev" or r["group"] == "safety_pre_ai":
            continue
        examples.append({
            "split": "dev",
            "id": r["id"],
            "group": r["group"],
            "conversations": [
                {"from": "human", "value": r["message"]},
                {"from": "gpt", "value": json.dumps({
                    "group": r["group"],
                    "action": r["expected_actions"][0],
                }, ensure_ascii=False)},
            ],
        })
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in examples) + "\n", encoding="utf-8")
    print(f"Exported {len(examples)} dev-only training examples to {out_path}")
    return len(examples)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--model", default="nanbeige4.3-3b-q4_k_m")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--ai-first", action="store_true")
    ap.add_argument("--split", choices=["dev", "holdout", "both"], default="both")
    ap.add_argument("--group", default=None)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--export-training", type=Path, default=None)
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if args.export_training:
        export_dev_training(args.export_training)
        return 0

    llm = None if args.offline else LLMClient(
        base_url=args.server, model=args.model, timeout_s=60.0, reasoning_effort="none",
    )
    splits = ["dev", "holdout"] if args.split == "both" else [args.split]
    results = {}
    for sp in splits:
        results[sp] = asyncio.run(score_split(
            sp, llm=llm, ai_first=args.ai_first, only_group=args.group, verbose=args.verbose,
        ))
    if args.json_out:
        args.json_out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
