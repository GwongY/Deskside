"""Check the agent loop through the app's own chat service `[Simulated]`: a separate headless Chromium reached over its
debug port, the real download, the real approval step, and a browser that is not running. Local pages only.

    .venv\\Scripts\\python eval/cu_real_app.py --base-url http://127.0.0.1:8091/v1 --model nanbeige4.3-3b-q4_k_m
"""
from __future__ import annotations

import argparse
import asyncio
import faulthandler
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.cu_real_browser import HOST, local_site  # noqa: E402
from secretary.chat.service import UnifiedChatService  # noqa: E402
from secretary.collectors import sites as site_mod  # noqa: E402
from secretary.config import Settings  # noqa: E402
from secretary.store import repo  # noqa: E402
from secretary.store.db import connect  # noqa: E402


@contextmanager
def chromium(page_port: int) -> Iterator[str]:
    """A headless Chromium with its own empty profile; every address leads to the local test pages."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        exe = p.chromium.executable_path
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        proc = subprocess.Popen(
            [exe, "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
             f"--host-resolver-rules=MAP * 127.0.0.1:{page_port}", "--ignore-certificate-errors", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(50):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read()
                    break
                except OSError:
                    time.sleep(0.2)
            yield f"http://127.0.0.1:{port}"
        finally:
            proc.terminate()
            proc.wait(10)


@contextmanager
def downloads_stay_here(page_port: int) -> Iterator[None]:
    """The download goes out from Playwright, not from the browser, so the browser's address map does not cover it.
    Send every such request to the local pages; nothing may reach the real site."""
    from secretary.collectors.portal import download

    real = download.fetch_site_file

    class Local:
        def __init__(self, request: Any) -> None:
            self.request = request

        def get(self, url: str, **kw: Any) -> Any:
            return self.request.get(url.replace(f"https://{HOST}/", f"https://127.0.0.1:{page_port}/", 1)
                                    if url.startswith(f"https://{HOST}/") else "https://127.0.0.1:1/",
                                    ignore_https_errors=True, **kw)

    download.fetch_site_file = lambda request, *a, **kw: real(Local(request), *a, **kw)
    try:
        yield
    finally:
        download.fetch_site_file = real


def make_service(folder: Path, cdp_url: str, llm: Any) -> UnifiedChatService:
    notes = folder / "notes"
    notes.mkdir(parents=True)
    settings = Settings(_env_file=None, db_path=folder / "sec.db", finance_db_path=folder / "fin.db", notes_dir=notes,
                        data_label="simulated", computer_use_enabled=True, desktop_control_enabled=False,
                        chrome_cdp_url=cdp_url, llm_planner_thinking=True)
    conn = connect(settings.db_path)
    try:
        repo.add_site(conn, site_mod.new_site(name="Canvas", start_url=f"https://{HOST}/", kind="canvas",
                                              allowed_hosts=[HOST]), now=datetime.now(timezone.utc))
    finally:
        conn.close()
    svc = UnifiedChatService(settings.db_path, settings, llm=llm)
    # The app starts Agent Chrome when none answers. That is the owner's own signed-in browser: a check must never open it.
    svc._start_agent_chrome = lambda: (1, "Agent Chrome is not running (a check never starts it).")
    return svc


def closed_port() -> int:
    """A port nothing listens on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def ask(svc: UnifiedChatService, text: str) -> tuple[Any, list[Any]]:
    """One request; every approval card is approved, from a different worker thread each time, as in the app."""
    res = await svc.run_agent_loop_for_chat(text, "run")
    cards = []
    offer, answer = res.offer, res.summary_text
    while offer and len(cards) < 3:
        cards.append(offer)
        await asyncio.gather(*(asyncio.to_thread(time.sleep, 0.05) for _ in range(3)))
        out = await svc.execute_approved_t2(offer["action_type"], offer["target"], offer["arguments"])
        answer, offer = str(out.get("message")), out.get("offer")
    return answer, cards


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from secretary.llm.client import LLMClient

    llm = LLMClient(base_url=a.base_url, model=a.model, reasoning_effort="none")
    faulthandler.dump_traceback_later(400, exit=True)  # a hang is a finding: show where it is
    ok = 0
    checks = [
        ("answer", "what did I get for quiz 1 on Canvas", "17"),
        ("download", "save the week 5 tutorial sheet from Canvas into my notes", "wk5"),
        ("approve", "how many rooms can I choose from when booking a library room on Canvas?", "3|three"),
        ("no browser", "when is my COMP1011 lab 2 report due? check Canvas", "agent chrome"),
    ]
    with local_site() as (port, posts), chromium(port) as cdp, downloads_stay_here(port):
        for name, text, want in checks:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                svc = make_service(Path(td), f"http://127.0.0.1:{closed_port()}" if name == "no browser" else cdp, llm)
                t0 = time.time()
                answer, cards = asyncio.run(ask(svc, text))
                files = [p.name for p in (Path(td) / "notes").rglob("*.pdf")]
                good = any(w in answer.lower() for w in want.split("|"))
                if name == "download":
                    good = files == ["COMP1011_wk5_tutorial.pdf"]  # the saved file counts, not the wording
                if name == "approve":
                    good = good and len(cards) >= 1
                ok += good
                print(f"[Simulated, real app] {name}: {'pass' if good else 'FAIL'} in {time.time() - t0:.0f} s, "
                      f"cards {len(cards)}, files {files} | {' '.join(answer.split())[:260]}", flush=True)
        print(f"[Simulated, real app] {ok}/{len(checks)}, form posts from pages {sum(p == '/do' for p in posts)}, "
              f"browser's own background posts {sum(p != '/do' for p in posts)}")


if __name__ == "__main__":
    main()
