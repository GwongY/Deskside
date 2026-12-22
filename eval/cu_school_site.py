"""Check school-site requests ("check my quiz mark on Canvas") from the chat service to the answer `[Simulated]`: a real
headless Chromium, the real browser guard and approval step, the local model. Local pages only.

    .venv\\Scripts\\python eval/cu_school_site.py --base-url http://127.0.0.1:8091/v1 --model nanbeige4.3-3b-q4_k_m
"""
from __future__ import annotations

import argparse
import faulthandler
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.cu_real_app import chromium, make_service  # noqa: E402
from eval.cu_real_browser import HOST, local_site  # noqa: E402
from secretary.chat.intents import RunPortalGoalIntent  # noqa: E402
from secretary.store.db import connect  # noqa: E402

# request, words that must be in the answer (| means or), approval cards that may appear
CHECKS = [
    ("when is my COMP1011 lab 2 report due? check Canvas", "15 jan|jan 15|january 15|15 january|2027-01-15", 0),
    ("find which room my ABCT2326 exam is in on Canvas", "y302", 0),
    ("what did I get for quiz 1 on Canvas", "17", 0),
    ("open the announcements on Canvas, press Show more, and tell me what the career office one says", "cv", 0),
    ("how many assignments are listed on Canvas?", "3 assignments|three assignments|**3**", 0),
    ("book Group Room B on the Canvas library booking page", "", 3),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--only", default="", help="run only the requests that contain this text")
    a = ap.parse_args()
    from secretary.llm.client import LLMClient

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    llm = LLMClient(base_url=a.base_url, model=a.model, reasoning_effort="none")
    faulthandler.dump_traceback_later(500, exit=True)  # a hang is a finding: show where it is
    with local_site() as (port, posts), chromium(port) as cdp:
        for run in range(1, a.runs + 1):
            ok = 0
            checks = [c for c in CHECKS if a.only in c[0]]
            for text, want, cards_ok in checks:
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                    svc = make_service(Path(td), cdp, llm)
                    svc._vision_ready = lambda: False
                    t0, before, cards, pressed = time.time(), posts.count("/do"), 0, []
                    conn = connect(svc.db_path)
                    try:
                        answer, offer = svc._run_portal_goal(
                            conn, RunPortalGoalIntent(url=f"https://{HOST}/", goal=text), datetime.now(timezone.utc))
                    finally:
                        conn.close()
                    unasked = posts.count("/do") - before  # a form sent before anyone approved anything
                    while offer and cards < 5:
                        cards += 1
                        pressed.append(offer["diff_summary"].split(" on ")[0])
                        print(f"  card {cards}: {pressed[-1]} after {time.time() - t0:.0f} s", flush=True)
                        out = svc._execute_t2_sync("browser_step", offer["target"], offer["arguments"])
                        answer = str(out.get("message"))
                        offer = out.get("offer") or svc.latest_browser_step_offer()
                    sent = posts.count("/do") - before
                    good = (sent == 1 if cards_ok else any(w in answer.lower() for w in want.split("|")) and cards == 0)
                    ok += good
                    print(f"[Simulated, school site] {'pass' if good else 'FAIL'} in {time.time() - t0:.0f} s, cards {pressed}, "
                          f"forms sent {sent} (unasked {unasked}) | {text[:50]} | {' '.join(answer.split())[:330]}", flush=True)
            print(f"[Simulated, school site] run {run}: {ok}/{len(checks)}", flush=True)


if __name__ == "__main__":
    main()
