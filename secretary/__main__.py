"""python -m secretary [--now ISO] collect|digest|bot|eval [--runs N] [--offline]"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime

from secretary.bot.discord_bot import run_bot
from secretary.bot.messages import build_digest
from secretary.config import Settings
from secretary.llm.client import JsonLLM, LLMClient
from secretary.pipeline.collect import collect_all
from secretary.store import repo
from secretary.store.db import connect


def make_llm(settings: Settings) -> JsonLLM:
    return LLMClient(settings.llm_base_url, settings.llm_model, settings.llm_timeout_s)


def _now(arg: str | None, settings: Settings) -> datetime:
    if not arg:
        return datetime.now(settings.tz)
    dt = datetime.fromisoformat(arg)
    return dt if dt.tzinfo else dt.replace(tzinfo=settings.tz)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    parser = argparse.ArgumentParser(prog="secretary")
    parser.add_argument("--now", help="ISO time to use instead of the clock (naive = local timezone)")
    parser.add_argument("command", choices=["collect", "digest", "bot", "eval"])
    parser.add_argument("--runs", type=int, default=5, help="eval: repeat runs for the stability check")
    parser.add_argument("--offline", action="store_true", help="eval: skip everything that needs the LLM")
    args = parser.parse_args(argv)

    settings = Settings()
    now = _now(args.now, settings)

    if args.command == "collect":
        print(collect_all(settings, make_llm(settings), now=now, live=True))
    elif args.command == "digest":
        conn = connect(settings.db_path)
        try:
            print(build_digest(conn, now=now, tz=settings.tz, paused=repo.is_paused(conn)))
        finally:
            conn.close()
    elif args.command == "eval":
        from eval.runner import run_eval_suite  # eval/ lives at the repo root, next to secretary/

        out = run_eval_suite(None if args.offline else make_llm(settings), settings, runs=args.runs,
                             progress=lambda msg: print(msg, file=sys.stderr))
        for m in out["metrics"]:
            print(f"{m.name}: {m.fmt(m.value)} ({'PASS' if m.passed else 'NOT RUN' if m.passed is None else 'FAIL'})")
        print("Report written to eval/report.md")
    else:
        run_bot(settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
