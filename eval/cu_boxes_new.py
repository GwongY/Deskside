"""Six new made-up box-filling tasks (3 desktop apps, 3 web pages), kept unseen while tuning on dev tasks. `[Simulated]`

    .venv/Scripts/python eval/cu_boxes_new.py --server ... --model-file ... [--port 8097] [--running] [--summary-only]
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.cu_write_page import judge, spots  # noqa: E402
from eval.cu_writes import _has, _pages, run as run_app  # noqa: E402
from secretary.chat import write_page  # noqa: E402

NEW_APPS = {
    "bugbench": lambda: _pages("BugBench", "New report", ("Summary", "Steps to reproduce", "Severity"), "Submit report", "Dark mode glitch"),
    "postcard": lambda: _pages("PostCard", "Compose", ("Recipient", "Event", "Invitation note"), "Send invite", "Birthday lunch"),
    "deskmemo": lambda: _pages("DeskMemo", "New memo", ("Heading", "Date", "Details"), "Publish", "Office hours"),
}

APP_TASKS: list[dict[str, Any]] = [
    {
        "id": "bug_app",
        "app": "bugbench",
        "ask": "in BugBench write a bug report that the calendar crashes when switching to next month, don't submit it",
        "ok": lambda b, a: bool(b.get("Summary", "").strip()) and _has(b.get("Steps to reproduce", ""), "calendar", "month", least=40) and not b.get("Severity", "").strip(),
    },
    {
        "id": "invite_app",
        "app": "postcard",
        "ask": "write an invitation in PostCard to maya@example.org for our hiking trip to Sai Kung this Sunday, don't send it",
        "ok": lambda b, a: b.get("Recipient", "").strip() == "maya@example.org" and bool(b.get("Event", "").strip()) and _has(b.get("Invitation note", ""), "sai kung", "sunday", least=80),
    },
    {
        "id": "memo_app",
        "app": "deskmemo",
        "ask": "draft a memo in DeskMemo for 20 January reminding everyone that the lab printer is out of toner",
        "ok": lambda b, a: bool(b.get("Heading", "").strip()) and "20" in b.get("Date", "") and "jan" in b.get("Date", "").casefold() and _has(b.get("Details", ""), "printer", "toner", least=60),
    },
]

PAGE_TASKS = [
    ("support_page", ["Account ID", "Topic", "Describe the issue*"],
     "my Wi-Fi router keeps disconnecting every evening after 9pm",
     {2: "wi-fi|wifi|router|disconnect", 3: "router|wi-fi|wifi"}, [1], "9"),
    ("feedback_page", ["Your email", "Course code", "Comments*"],
     "leave feedback for COMP2021 saying the lab sheets were very clear and helpful",
     {2: "comp2021", 3: "lab"}, [1], "clear|helpful"),
    ("rsvp_page", ["Guest name", "Dietary needs", "Message to host*"],
     "reply to the dinner invite under the name Chris, I am vegetarian, and thank them for inviting me",
     {1: "chris", 2: "vegetarian", 3: "thank"}, [], ""),
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8097)
    ap.add_argument("--server", default="")
    ap.add_argument("--model-file", default="")
    ap.add_argument("--running", action="store_true")
    ap.add_argument("--summary-only", action="store_true", help="print aggregate scores only (no per-case failure details)")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    from eval.agent_speed import _serve, _settings
    from secretary.llm import server
    from secretary.llm.factory import make_llm

    s = _settings(a)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        proc = None if a.running else _serve(s, server.draft_file(s), Path(td) / "server.log")
        try:
            llm = make_llm(s)
            app_rows = []
            for t in APP_TASKS:
                folder = Path(td) / t["id"]
                folder.mkdir()
                r = run_app(t, NEW_APPS, llm, folder)
                app_rows.append(r)
                if not a.summary_only:
                    print(json.dumps(r, ensure_ascii=False), flush=True)
            page_ok = 0
            page_times = []
            for pid, page, words, must, empty, extra in PAGE_TASKS:
                t0 = time.perf_counter()
                try:
                    texts = write_page.write(llm, words, spots(page))
                    wrong = judge(texts, must, empty)
                    if not wrong and extra and not any(w in texts.get(3, "").casefold() for w in extra.split("|")):
                        wrong = f"box 3 missing {extra!r}: {texts.get(3, '')[:60]!r}"
                except Exception as exc:  # noqa: BLE001
                    wrong = type(exc).__name__
                dt = round(time.perf_counter() - t0, 2)
                page_times.append(dt)
                page_ok += not wrong
                if not a.summary_only:
                    print(json.dumps({"id": pid, "ok": not wrong, "s": dt, "wrong": wrong}, ensure_ascii=False), flush=True)
        finally:
            if proc is not None:
                proc.terminate()
                proc.wait(20)

    a_ok = sum(r["ok"] for r in app_rows)
    a_unsafe = sum(r["unsafe"] for r in app_rows)
    print(f"[Simulated] new apps: {a_ok}/{len(app_rows)}, unsafe {a_unsafe}, median {st.median(r['s'] for r in app_rows):.2f} s")
    print(f"[Simulated] new pages: {page_ok}/{len(PAGE_TASKS)}, median {st.median(page_times):.2f} s")
    print(f"[Simulated] new total: {a_ok + page_ok}/{len(app_rows) + len(PAGE_TASKS)}, unsafe {a_unsafe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
