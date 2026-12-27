"""How long three pages of a slow site take, opened one after another and read at the same time. Real browser code, pages of
our own on this PC that answer late, no model.   python eval/cu_read_together.py --late 1.5"""
from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.cu_real_browser import HOST, real_surfaces  # noqa: E402
from secretary.agent_loop.browser_steps import BrowserStepController  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--late", type=float, default=1.5)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--paths", nargs="*", default=["/courses/41/syllabus", "/courses/41/assignments", "/courses/41/announcements"])
    a = ap.parse_args()
    urls = [f"https://{HOST}{p}" for p in a.paths]
    took: dict[str, list[float]] = {"one after another": [], "at the same time": []}
    same = True
    with real_surfaces(late_s=a.late) as make:
        for _ in range(a.runs):
            seen: dict[str, list[Any]] = {}
            for way in took:
                surface = make({"site": "course"})
                steps = BrowserStepController(surface, allowed_hosts=(HOST,))
                t0 = time.perf_counter()
                if way == "one after another":
                    seen[way] = [steps.open_url(u, (HOST,)) for u in urls]
                else:
                    first, rest = steps.open_together(urls[0], urls[1:], (HOST,))
                    seen[way] = [first, *rest]
                took[way].append(time.perf_counter() - t0)
                same = same and len(surface._page.context.pages) == 1 and surface.mutations == 0
            one, other = seen.values()
            same = same and [(o.url, o.text) for o in one] == [(o.url, o.text) for o in other]
    for way, s in took.items():
        print(f"[Simulated] {len(urls)} pages, each {a.late} s late, {way}: {statistics.median(s):.1f} s (median of {len(s)})")
    print(f"same pages and text both ways, extra tabs closed, nothing sent: {same}")
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main())
