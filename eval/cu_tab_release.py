"""Check with a real browser `[Simulated]`, no model: a waiting task leaves its tab usable and does not hold up new
tabs, a finished one leaves no extra tabs, a frozen page ends its step in time instead of holding the app, and a page that never loads costs only its own time. Local pages, a separate headless Chromium.

    .venv\\Scripts\\python eval/cu_tab_release.py
"""
from __future__ import annotations

import faulthandler
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import cu_real_browser as pages  # noqa: E402
from eval.cu_real_app import chromium, make_service  # noqa: E402
from eval.cu_real_browser import HOST, local_site  # noqa: E402
from secretary.agent_loop.tools import BrowserOfflineError  # noqa: E402
from secretary.chat.service import _LazyBrowserStepController  # noqa: E402
from secretary.collectors import cdp  # noqa: E402

URL = f"https://{HOST}/"
OTHER_HOST = "learn.polyu.edu.hk"  # the same local pages under a second address
SLOW_PAGE_S = 25


def main() -> None:
    faulthandler.dump_traceback_later(100, exit=True)
    results: list[bool] = []

    def check(name: str, fn: Callable[[], Any], limit_s: float) -> None:
        t0 = time.monotonic()
        try:
            good, note = bool(fn()), ""
        except Exception as exc:  # noqa: BLE001 - reported below
            good, note = False, f"{type(exc).__name__}: {str(exc)[:90]}"
        took = time.monotonic() - t0
        results.append(good and took <= limit_s)
        print(f"{'ok  ' if results[-1] else 'FAIL'} {name}: {took:.1f}s {note}", flush=True)

    def fails(fn: Callable[[], Any]) -> bool:
        try:
            fn()
        except Exception:  # noqa: BLE001 - an error in time is the point
            return True
        return False

    render = pages.render_page

    def render_slowly(path: str) -> str | None:
        if path == "/slow":
            time.sleep(SLOW_PAGE_S)
            return "<!doctype html><title>Late</title><p>Late</p>"
        return render(path)

    pages.render_page = render_slowly
    with local_site() as (port, _posts), chromium(port) as url, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        svc = make_service(Path(td), url, None)
        first, second = _LazyBrowserStepController(svc), _LazyBrowserStepController(svc)
        check("first task opens the page", lambda: first.open_url(URL, [HOST]).text, 20)

        def reload_as_owner() -> bool:
            with cdp.connect_cdp(url) as b:
                page = next(p for p in b.contexts[0].pages if HOST in p.url)
                return page.goto(URL, timeout=5_000).ok

        check("while it runs, its guard holds the tab (the old fault)", lambda: fails(reload_as_owner), 20)
        first.suspend()
        check("while it waits, the owner can use the tab", reload_as_owner, 10)
        check("another task can read it", lambda: second.open_url(URL, [HOST]).text, 20)
        second.close()
        check("the waiting task goes on", lambda: first.look().text, 10)

        first._run(lambda: setattr(first._inner.surface, "_timeout_ms", 3000))  # the app waits 15 s for a page
        check("a page that never comes is given up", lambda: fails(lambda: first.open_url(URL + "slow", [HOST])), 5)
        check("the tab reads normally right after it", lambda: first.look().text, 3)
        check("and opens the next page", lambda: first.open_url(URL, [HOST]).text, 5)

        def tabs() -> int:
            return len(cdp.open_tabs(url))

        def nine_tasks_leave_no_tabs() -> bool:
            first.suspend()  # it waits for the owner; while it still runs it holds its tab
            before, most, opened = tabs(), 0, 0
            for n in range(9):
                task = _LazyBrowserStepController(svc)
                # by turns the site's open tab, and a second address of the site that no tab shows yet
                task.open_url(URL if n % 2 else URL.replace(HOST, OTHER_HOST), [HOST, OTHER_HOST])
                opened += len(task._opened)
                most = max(most, tabs())
                task.close()
            print(f"     tabs before {before}, most at once {most}, opened {opened}, after nine tasks {tabs()}", flush=True)
            return opened == 5 and most == before + 1 and tabs() == before

        check("nine more tasks leave no extra tabs while one waits", nine_tasks_leave_no_tabs, 40)

        def freeze() -> bool:
            first._run(lambda: first._page.evaluate("void setTimeout(() => { while (true) {} }, 50)"))
            time.sleep(0.5)
            return True

        check("(freeze the page)", freeze, 5)
        first.STEP_LIMIT_S = 5
        check("a step on the frozen page ends", lambda: fails(first.look), 12)

        def told_which_problem() -> bool:
            try:
                first.open_url(URL, [HOST])
            except BrowserOfflineError as exc:
                return "stopped responding" in str(exc)
            return True  # this Chrome let us connect anyway

        check("the next open works, or says a tab is stuck", told_which_problem, 40)
        first.close()
    print(f"{sum(results)}/{len(results)} [Simulated]")
    sys.stdout.flush()
    raise SystemExit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
