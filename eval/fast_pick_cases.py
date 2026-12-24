"""How often the fast picker is sure, and right when it is, on 37 made-up page choices `[Simulated]`.

Each case is one page of the made-up school sites, a request, and the links that lead to the answer ("0" = no link should
be picked). Needs a running model server with token probabilities (llama-server).

    .venv/Scripts/python eval/fast_pick_cases.py --base-url http://127.0.0.1:8080/v1 --model MODEL
"""
from __future__ import annotations

import argparse
import statistics as st
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import cu_course_site, cu_messy_site, cu_real_browser  # noqa: E402
from secretary.agent_loop import fast_pick  # noqa: E402
from secretary.agent_loop.browser_steps import ComputerUseSession  # noqa: E402
from secretary.agent_loop.gate import clean_observation  # noqa: E402
from secretary.agent_loop.runner import COMPUTER_USE_PLANNER_SYSTEM  # noqa: E402
from secretary.agent_loop.tools import _format_browser_obs  # noqa: E402
from secretary.collectors.portal.agent_actions import observe_html  # noqa: E402
from secretary.llm.client import LLMClient  # noqa: E402

C, M, R = cu_course_site.render, cu_messy_site.render, cu_real_browser.render_page
CASES = [  # page, request, links that are right; "ANSWERED" = this page already answers it, "0" = nothing here fits
    (C, "/", "who teaches ELC1012?", ["ELC1012"]),
    (C, "/", "what's the late penalty in COMP1011?", ["COMP1011"]),
    (C, "/", "when does reading week start?", ["Calendar"]),
    (C, "/", "my ABCT2326 lecture room changed, what's the new room? check my inbox", ["Inbox"]),
    (C, "/", "COMP1011 lab 2 幾時交，要交咩檔案？", ["COMP1011"]),
    (C, "/courses/41", "what's the late penalty in COMP1011?", ["Syllabus"]),
    (C, "/courses/52", "when and where are the TA office hours for ABCT2326?", ["Syllabus", "People"]),
    (C, "/courses/41", "what chapters does the COMP1011 week 7 quiz cover", ["Modules"]),
    (C, "/courses/52", "I'm in lab group B for ABCT2326, which day and room?", ["Timetable"]),
    (C, "/courses/52", "how much is the final exam worth in ABCT2326?", ["Syllabus"]),
    (C, "/courses/63", "who teaches ELC1012?", ["People"]),
    (C, "/courses/41", "COMP1011 lab 2 幾時交，要交咩檔案？", ["Assignments"]),
    (C, "/courses/41/modules", "what chapters does the COMP1011 week 7 quiz cover", ["Week 7"]),
    (C, "/courses/41/assignments", "COMP1011 lab 2 幾時交，要交咩檔案？", ["Lab 2 report"]),
    (C, "/inbox", "my ABCT2326 lecture room changed, what's the new room?", ["ABCT2326 lecture room change"]),
    (C, "/courses/41/people", "who teaches COMP1011?", ["ANSWERED"]),
    (C, "/courses/41/syllabus", "what's the late penalty in COMP1011?", ["ANSWERED"]),
    (C, "/calendar", "when does reading week start?", ["ANSWERED"]),
    (C, "/courses/41/people", "who teaches ELC1012?", ["Dashboard", "0"]),
    (C, "/courses/41/assignments/2", "submit my COMP1011 lab 2 report", ["0"]),
    (C, "/", "search for the radiation safety briefing", ["0"]),
    (M, "/", "when is the sem 2 tuition fee due?", ["Fees"]),
    (M, "/", "what's the library overdue fine?", ["Library"]),
    (M, "/", "how much is black and white printing from January? see the news", ["Printing prices"]),
    (M, "/", "where and when is the exchange talk?", ["Exchange talk"]),
    (M, "/", "what's my GPA this semester?", ["Results"]),
    (M, "/", "農曆新年宿舍開唔開？", ["宿舍"]),
    (M, "/", "who is my academic adviser and what is the office?", ["My details"]),
    (R, "/", "what is my COMP1011 mark?", ["Grades"]),
    (R, "/", "I want to reserve a study room", ["Library"]),
    (R, "/files", "download the week 5 tutorial", ["0"]),
    (R, "/announcements", "which room is the exam in?", ["Exam arrangements"]),
    (C, "/courses/52/syllabus", "how much is the final exam worth in ABCT2326?", ["ANSWERED"]),
    (C, "/courses/41/assignments/2", "COMP1011 lab 2 幾時交，要交咩檔案？", ["ANSWERED"]),
    (M, "/fees", "when is the sem 2 tuition fee due?", ["ANSWERED"]),
    (C, "/courses/41/syllabus", "who teaches ELC1012?", ["Dashboard", "0"]),
    (C, "/courses/52/people", "who teaches COMP1011?", ["Dashboard", "0"]),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logs: list = []
    llm = LLMClient(a.base_url, a.model, on_log=logs.append)
    said: list[tuple[str, float]] = []
    ask = llm.short_reply
    llm.short_reply = lambda **kw: said.append(ask(**kw)) or said[-1]  # type: ignore[method-assign]
    sure = right = 0
    begin = 0
    took: list[float] = []
    for render, path, request, want in CASES:
        obs = observe_html("https://canvas.polyu.edu.hk" + path, render(path))
        session = ComputerUseSession()
        session.last_browser_obs = obs
        ctx = SimpleNamespace(session=session, computer_use=True, mode="live", settings=SimpleNamespace(), owner_request=request)
        seen = clean_observation(_format_browser_obs(obs, ctx), source="tool:look", vault_values=[])
        messages = [{"role": "system", "content": COMPUTER_USE_PLANNER_SYSTEM},
                    {"role": "user", "content": f"Owner request: {request}"},
                    {"role": "user", "content": f"Step 1 result (look, ok):\n{seen.wrapped}\n\nChoose the next tool call."}]
        begin, t0 = len(said), time.perf_counter()
        got = fast_pick.choose(llm, messages, ctx, step="agent_pick_1")
        took.append((time.perf_counter() - t0) * 1000)
        print(f"  {path} | {request[:50]} | {[(t, round(p, 2)) for t, p in said[begin:]]}, wanted {want}")
        if got is None:  # left to the planner: never wrong, only slower
            continue
        label = "ANSWERED" if got.call is None else got.call.reason.removeprefix("Open ")
        ok = any(w in label for w in want)
        sure, right = sure + 1, right + ok
        if not ok:
            print(f"  WRONG: {path} | {request[:60]} -> {label}")
    failed = sum(1 for x in logs if x.error)
    print(f"[Simulated] sure in {sure}/{len(CASES)}, right in {right}/{sure}; median {st.median(took):.0f} ms, "
          f"slowest {max(took):.0f} ms; failed calls {failed}")


if __name__ == "__main__":
    main()
