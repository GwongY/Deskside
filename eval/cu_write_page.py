"""Does the local AI know when a text is for a page or a new email, and does each text land in the right box? `[Simulated]`

Made-up messages and made-up pages, no window is touched and nothing is sent.
    .venv/Scripts/python eval/cu_write_page.py --server ... --model-file ...     # or --port ... --running
    .venv/Scripts/python eval/cu_write_page.py --read                            # no model: names of boxes in a real window, behind the others
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from secretary.chat import write_page  # noqa: E402
from secretary.collectors.desktop.clicked import Spot  # noqa: E402

S, T = True, False  # spoken, or typed in the chat
ASK = [
    (S, "draft an email to Ben", "email"), (S, "write Mrs Wong an email that the lesson is moved to Thursday", "email"),
    (S, "write here that I agree", ""), (S, "type good morning", ""), (S, "fill in this form, I want to return the blue jacket", "page"),
    (S, "what emails did I get today", ""), (S, "幫我寫封電郵俾Ben話我遲到", "email"), (S, "write a story about a cat", ""),
    (T, "draft an email to Ben", ""), (T, "open gmail and draft an email to Ben that I am late", "email"), (T, "what is due this week", ""),
    (T, "fill in the page I have open, I'd like a table for four", "page"), (S, "remind me to email Ben tomorrow", ""), (S, "stop the music", ""),
]
# Written before the first run and never tuned on.
HELD = [
    (S, "start an email to my landlord about the broken window", "email"), (S, "put my complaint in the boxes on this page, the soup was cold", "page"),
    (S, "write thanks a lot here", ""), (S, "email Ken now that I can't come", ""), (S, "read me the last email from Ken", ""),
    (S, "寫封電郵問銀行幾點開門", "email"), (S, "幫我填咗呢張表，我想星期一開始", "page"), (T, "write an email to my boss about sick leave", ""),
    (T, "in gmail, start a new email to Ann about the picnic", "email"), (T, "turn off notifications", ""), (S, "write a haiku in this box", ""),
    (S, "find Ben's phone number", ""),
]

EMAIL = ["To recipients", "Subject", "Message Body*"]
RETURN = ["Order number", "Your name", "What went wrong?*"]
TABLE = ["Name for the booking", "Number of guests", "Anything we should know?*"]
FORUM = ["Title", "Tags", "Body*"]
JOB = ["Position", "Why do you want to work here?*", "Earliest start"]
# page, words, saved people, {box: words that must be there}, boxes that must stay empty
FILL = [
    (EMAIL, "draft an email to Ben that Friday works for the lab", {}, {1: "", 2: "friday", 3: "friday"}, []),
    (EMAIL, "draft an email to Ben that I am ten minutes late", {"Ben Ho": "ben@x.org"}, {1: "ben@x.org", 3: "late"}, []),
    (EMAIL, "draft an email asking for two more days for the essay", {}, {2: "", 3: "two"}, [1]),
    (RETURN, "I want to send back order A-1043, the zip broke after two days", {}, {1: "a-1043", 3: "zip"}, [2]),
    (TABLE, "a table for four, one of us can't eat nuts", {}, {2: "4|four", 3: "nut"}, [1]),
    (FORUM, "ask how to keep basil alive in winter", {}, {1: "basil", 3: "basil"}, []),
]
FILL_HELD = [
    (JOB, "I want the barista job, I love coffee and I can start on 5 January", {}, {1: "barista", 2: "coffee", 3: "5"}, []),
    (EMAIL, "寫封電郵俾陳太，話星期三唔使上堂", {}, {3: "星期三"}, []),
    (RETURN, "the lamp I ordered arrived broken", {}, {3: "lamp"}, [1, 2]),
    (TABLE, "book for two under the name Lee", {}, {1: "lee", 2: "2|two"}, [3]),
]


def spots(page: list[str]) -> list[Spot]:
    return [Spot(1, "chrome.exe", kind="box", label=n.rstrip("*"), box_id=(1, i), large=n.endswith("*")) for i, n in enumerate(page, 1)]


def judge(texts: dict[int, str], must: dict[int, str], empty: list[int]) -> str:
    for n, words in must.items():
        got = texts.get(n, "")
        if not got or words and not any(w in got.casefold() for w in words.split("|")):
            return f"box {n}: {got[:60]!r}"
    extra = [n for n in empty if texts.get(n)]
    return f"box {extra[0]} should stay empty: {texts[extra[0]][:60]!r}" if extra else ""


def run(llm) -> None:
    for name, cases in (("asks", ASK), ("asks, held out", HELD)):
        good, start = 0, time.perf_counter()
        for spoken, words, want in cases:
            got = write_page.wanted(llm, words, spoken=spoken)
            good += got == want
            if got != want:
                print(f"  {name}: {words!r} -> {got or 'no'} (should be {want or 'no'})")
        print(f"[Simulated] {name}: {good}/{len(cases)}, {(time.perf_counter() - start) / len(cases):.2f} s each")
    for name, fills in (("pages", FILL), ("pages, held out", FILL_HELD)):
        good, start = 0, time.perf_counter()
        for page, words, people, must, empty in fills:
            try:
                wrong = judge(write_page.write(llm, words, spots(page), people=people), must, empty)
            except Exception as exc:  # noqa: BLE001 - a failed answer counts as wrong
                wrong = type(exc).__name__
            good += not wrong
            if wrong:
                print(f"  {name}: {words!r}: {wrong}")
        print(f"[Simulated] {name}: {good}/{len(fills)}, {(time.perf_counter() - start) / len(fills):.1f} s each")


PAGES = {
    "email": '<input aria-label="To recipients"><input placeholder="Subject"><div contenteditable role=textbox aria-multiline=true '
             'aria-label="Message Body" style="height:300px">-- <br>B.</div><button>Send</button>',
    "return": '<label>Order number <input></label><label>What went wrong? <textarea rows=8></textarea></label>'
              '<label>Password <input type=password></label><button>Submit</button>',
    "forum": '<h1>New post</h1><input aria-label="Title"><textarea aria-label="Body" style="height:200px">Draft</textarea><input type=checkbox aria-label="Agree">',
    "filled": '<input aria-label="Name" value="Name"><input aria-label="City" placeholder="Your town" value="Sha Tin">'
              '<div contenteditable role=textbox aria-label="Short note">hello</div><div contenteditable role=textbox aria-label="Empty note"></div>',
}


def read() -> None:
    """Only looks, in a window of our own that stays behind the owner's: his front window and his caret are left alone."""
    import ctypes

    from playwright.sync_api import sync_playwright

    from secretary.collectors.desktop.clicked import Clicked
    from secretary.collectors.desktop.clicked_windows import WindowsEyes

    with sync_playwright() as p:
        exe = p.chromium.executable_path
    eyes = WindowsEyes()
    clicked = Clicked(lambda: eyes)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        for name, body in PAGES.items():
            title = f"Practice {name} {time.time_ns()}"
            file = Path(folder) / f"{name}.html"
            file.write_text(f"<!doctype html><meta charset=utf-8><title>{title}</title>{body}", encoding="utf-8")
            quiet = subprocess.STARTUPINFO()
            quiet.dwFlags, quiet.wShowWindow = subprocess.STARTF_USESHOWWINDOW, 7
            child = subprocess.Popen([exe, f"--app={file.as_uri()}", f"--user-data-dir={folder}/{name}", "--no-first-run",
                                      "--no-default-browser-check", "--start-minimized", "--force-renderer-accessibility",
                                      "--disable-features=CalculateNativeWinOcclusion"], startupinfo=quiet)
            try:
                found, start = [], time.perf_counter()
                while not found and time.perf_counter() - start < 15:
                    time.sleep(0.3)
                    window = next((int(w.window_id.split(":")[1]) for w in eyes._b.list_windows() if title in w.title), 0)
                    if window and ctypes.windll.user32.IsIconic(ctypes.c_void_p(window)):
                        ctypes.windll.user32.ShowWindow(ctypes.c_void_p(window), 4)  # shown, but not made the front window
                        ctypes.windll.user32.SetWindowPos(ctypes.c_void_p(window), ctypes.c_void_p(1), 0, 0, 0, 0, 0x13)  # behind all others
                    found = clicked.boxes(window) if window else []
                begin = time.perf_counter()
                found = clicked.boxes(window) if window else found
                print(name, f"{time.perf_counter() - begin:.2f} s", [(b.label, b.large, b.text) for b in found])
            finally:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(child.pid)], capture_output=True, check=False)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8097)
    ap.add_argument("--server", default="")
    ap.add_argument("--model-file", default="")
    ap.add_argument("--running", action="store_true", help="use the model that already answers on --port")
    ap.add_argument("--read", action="store_true", help="only read the boxes of our own practice pages")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if a.read:
        read()
        return 0

    from eval.agent_speed import _serve, _settings
    from secretary.llm import server
    from secretary.llm.factory import make_llm

    s = _settings(a)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        proc = None if a.running else _serve(s, server.draft_file(s), Path(td) / "server.log")
        try:
            llm = make_llm(s)
            write_page.wanted(llm, "hello", spoken=True)
            run(llm)
        finally:
            if proc is not None:
                proc.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
