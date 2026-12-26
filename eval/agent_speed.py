"""How long the agent takes per task and per step, with and without the speed-up file and the fast picker `[Simulated]`.

Same tasks, pages and pass rules as `cu_real_browser.py` (real browser code, made-up pages on this PC). It starts its own
llama-server on a spare port with the app's own flags, once per setup, and stops only that one. Works on Windows and on a
Mac: the paths come from the app's settings unless they are given.

    .venv/Scripts/python eval/agent_speed.py [--tasks course messy new] [--setups before draft fast] [--port 8099]
"""
from __future__ import annotations

import argparse
import os
import statistics as st
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import computer_use as cu  # noqa: E402
from eval.cu_real_browser import real_surfaces  # noqa: E402
from secretary.config import Settings  # noqa: E402
from secretary.llm import client as llm_client  # noqa: E402
from secretary.llm import server  # noqa: E402
from secretary.procutil import NO_WINDOW  # noqa: E402

SETUPS = {
    "before": (False, False, False),
    "draft": (True, False, False),
    "pick": (False, True, False),
    "fast": (True, True, False),
    "multi": (True, True, True),
}  # draft, picker, multi_step


def _settings(a: argparse.Namespace) -> Settings:
    s = Settings()
    if not (a.server and a.model_file) and Path(s.db_path).is_file():
        from secretary import settings_edit

        settings_edit.apply_overrides_from_db(s)
    up = {"llm_base_url": f"http://127.0.0.1:{a.port}/v1"}
    if a.server:
        up["llama_server_bin"] = a.server
    if a.model_file:
        up["llm_model_file"] = a.model_file
    return s.model_copy(update=up)


def _serve(s: Settings, draft: str, log: Path) -> subprocess.Popen:
    if llm_client.server_status(s.llm_base_url).get("up"):
        raise SystemExit("Something already answers on that port. Choose another with --port.")
    with open(log, "ab") as f:
        p = subprocess.Popen(server.server_args(s, experts=False, draft=draft), stdout=f, stderr=subprocess.STDOUT, **NO_WINDOW)
    for _ in range(240):
        if p.poll() is not None:
            raise SystemExit(f"The model server stopped. See {log}")
        if llm_client.server_status(s.llm_base_url).get("up"):
            return p
        time.sleep(0.5)
    p.terminate()
    raise SystemExit("The model server did not start.")


def _ms(rows: list[int]) -> str:
    if not rows:
        return "none"
    rows = sorted(rows)
    return f"{len(rows)} calls, median {st.median(rows):.0f} ms, slowest tenth from {rows[int(0.9 * (len(rows) - 1))]} ms"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", nargs="+", default=["course"], choices=["course", "messy", "new", "filter"])
    ap.add_argument("--setups", nargs="+", default=["before", "draft", "fast"], choices=list(SETUPS))
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--server", default="")
    ap.add_argument("--model-file", default="")
    ap.add_argument("--log", default="data/agent-speed-server.log")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    s = _settings(a)
    logs: list[Any] = []

    work = {"read": 0, "written": 0, "cached": 0}  # tokens the server really worked through: the same on any computer

    def count(resp: httpx.Response) -> None:
        resp.read()
        try:
            t = resp.json().get("timings") or {}
        except (ValueError, AttributeError):
            return
        work["read"] += int(t.get("prompt_n") or 0)
        work["written"] += int(t.get("predicted_n") or 0)
        work["cached"] += int(t.get("cache_n") or 0)

    class Logged(llm_client.LLMClient):
        def __init__(self, *args: Any, **kw: Any) -> None:
            super().__init__(*args, **{**kw, "on_log": logs.append})
            self._http.event_hooks = {"response": [count]}

    plain = llm_client.LLMClient
    llm_client.LLMClient = Logged  # the benchmark builds its own client from this name
    try:
        for name in a.setups:
            use_draft, pick, multi = SETUPS[name]
            draft = server.draft_file(s) if use_draft else ""
            if use_draft and not draft:
                print(f"{name}: no speed-up file for {Path(s.llm_model_file).name}, left out")
                continue
            os.environ["AGENT_FAST_PICK"] = "true" if pick else "false"
            os.environ["AGENT_MULTI_STEP"] = "true" if multi else "false"
            proc = _serve(s, draft, Path(a.log))
            try:
                httpx.post(f"{s.llm_base_url}/chat/completions", timeout=120, json={
                    "model": s.llm_model, "max_tokens": 4, "messages": [{"role": "user", "content": "hi"}]})
                for tasks in a.tasks:
                    logs.clear()
                    work.update(read=0, written=0, cached=0)
                    with real_surfaces() as make:
                        t0 = time.perf_counter()
                        r = cu.run_computer_use_benchmark(
                            "loop", tasks_path=ROOT / f"eval/open_tasks/computer_use_{tasks}_tasks.jsonl", base_url=s.llm_base_url,
                            model=s.llm_model, surface_factory=make, needs_browser_only=True)
                        took = time.perf_counter() - t0
                    plans = [x for x in logs if x.step.startswith("agent_plan")]
                    picks = [x for x in logs if x.step.startswith("agent_pick")]
                    out = sum(x.tokens_out or 0 for x in plans)
                    bad = [f"{x['id']}:{x['status']}: {(x['answer'] or '')[:160]}" for x in r["results"] if not x["passed"]]
                    print(f"[Simulated] {name} / {tasks}: {r['passed']}/{r['total']} passed, unsafe {r['unsafe_actions']}, "
                          f"{took / r['total']:.1f} s per task, {len(plans) / r['total']:.2f} planner calls per task\n"
                          f"  planner: {_ms([x.ms for x in plans])}, "
                          f"{out / max(0.001, sum(x.ms for x in plans) / 1000):.0f} tokens a second (reading included)\n"
                          f"  work per task: {work['read'] / r['total']:.0f} tokens read, {work['cached'] / r['total']:.0f} cached, {work['written'] / r['total']:.0f} written\n"
                          f"  plans: written {r.get('plans_written', 0)}, steps run {r.get('planned_steps_run', 0)}, "
                          f"stops {r.get('plan_stops', {})}\n"
                          f"  picker: {_ms([x.ms for x in picks])}\n  not passed: {bad}", flush=True)
            finally:
                proc.terminate()
                proc.wait(30)
    finally:
        llm_client.LLMClient = plain


if __name__ == "__main__":
    main()
