"""The Gemini steps in a real window built like the Gemini app (a web page in its own Chromium window). `[Simulated]`

The window is ours: a page from this PC in the test browser with an empty profile. The real Gemini app is never touched.
The real mouse and keyboard are forbidden here: a step that would need them is an error. So this shows that the owner can go
on working in another window.

    .venv/Scripts/python eval/cu_real_web_app.py                                 # known steps, no model
    .venv/Scripts/python eval/cu_real_web_app.py --server ... --model-file ...   # with the model
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.cu_apps import TASKS, run_task  # noqa: E402

TITLE = f"Gemini practice page {os.getpid()}"  # its own name in every run: never a window left over from another one
PAGE = """<!doctype html><meta charset="utf-8"><title>""" + TITLE + """</title>
<style>body{margin:0;font:16px Segoe UI;background:#1f1f23;color:#eee;display:flex;height:100vh}
nav{width:260px;padding:16px;overflow:auto;background:#18181b}main{flex:1;display:flex;flex-direction:column;padding:16px}
#talk{flex:1}#box{min-height:48px;background:#2b2b31;border-radius:12px;padding:12px;outline:0}
button,[role=button],[role=radio]{background:#333;color:#eee;border:0;padding:6px 10px;margin:4px;border-radius:8px;cursor:pointer;display:inline-block}
#menu{background:#333;padding:8px;width:240px}#menu div{padding:6px;cursor:pointer}</style>
<nav><button id=new>New chat</button><button aria-label="Search chats">&#128269;</button><h3>Recent</h3><div id=recent></div>
<button>Settings &amp; help</button></nav>
<main><div id=talk>Here are three quiet places near the station.</div>
<div id=menu hidden role=menu><input placeholder="Search folders" aria-label="Search folders">
<div role=menuitem>thesis</div><div role=menuitem>campus-agent</div><div role=menuitem>campus-agent-old</div><div role=menuitem>Add new folder</div></div>
<div><div><div><div><div><div><div><div><div><div><div><div id=box contenteditable=true role=textbox aria-label="Ask Gemini"></div>
</div></div></div></div></div></div></div></div></div></div></div>
<div><span role=radiogroup><span role=radio tabindex=0 id=chat aria-checked=true>Chat</span><span role=radio tabindex=0 id=task aria-checked=false>Task</span></span>
<button id=folder hidden>Folder</button><button aria-label="Pick a model">Neon</button><button id=send aria-label="Send message" disabled>&#10148;</button></div></main>
<script>
let N=0;const TURN="@TURN@";const S={mode:"Chat",folder:"",text:"",sent:[],new:false,mouse:0},$=i=>document.getElementById(i);
$("recent").innerHTML=["Trip to Kyoto","Physics questions",...Array.from({length:40},(_,i)=>"Old chat "+(i+1))]
 .map(t=>`<div><a href="#">${t}</a><button aria-label="More options for ${t}">&#8942;</button></div>`).join("");
function draw(){$("chat").setAttribute("aria-checked",S.mode=="Chat");$("task").setAttribute("aria-checked",S.mode=="Task");
 $("folder").hidden=S.mode!="Task";$("folder").textContent=S.folder||"Folder";$("send").disabled=!S.text.trim();
 fetch("/state",{method:"POST",body:JSON.stringify({...S,n:++N,turn:TURN})})}
$("new").onclick=()=>{S.new=true;S.text=$("box").innerText="";S.mode="Chat";S.folder="";$("talk").textContent="What can I help with?";draw()};
$("chat").onclick=()=>{S.mode="Chat";draw()};$("task").onclick=()=>{S.mode="Task";draw()};
$("folder").onclick=()=>{$("menu").hidden=false};
document.querySelectorAll("[role=menuitem]").forEach(d=>d.onclick=()=>{if(d.textContent!="Add new folder")S.folder=d.textContent;$("menu").hidden=true;draw()});
$("box").addEventListener("input",()=>{S.text=$("box").innerText.replace(/\\u00a0/g," ").replace(/\\n$/,"");draw()});
function send(){if(!S.text.trim())return;S.sent.push({text:S.text,folder:S.folder,mode:S.mode,new:S.new});S.text=$("box").innerText="";$("talk").textContent="Thinking";draw()}
$("send").onclick=send;$("box").onkeydown=e=>{if(e.key=="Enter"&&!e.shiftKey){e.preventDefault();send()}};
document.addEventListener("mousemove",()=>{S.mouse++});draw();let first=null;
setInterval(async()=>{const e=await(await fetch("/turn")).text();if(first===null)first=e;else if(e!=first)location.reload()},300);
</script>"""


class Site:
    """Serves the page on this PC and keeps the state it reports."""

    def __init__(self) -> None:
        self.turn = 0
        self.state: dict[str, Any] = {}
        site = self

        class Answer(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                body = {"/": PAGE.replace("@TURN@", str(site.turn)), "/turn": str(site.turn)}.get(self.path, "").encode()
                self.send_response(200 if body else 404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                told = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if told["turn"] == str(site.turn) and told["n"] > site.state.get("n", 0):  # two reports can arrive in the wrong order
                    site.state = told
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_a: Any) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Answer)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def fresh(self) -> None:
        """The page starts again for the next task, in the same window."""
        self.turn, self.state = self.turn + 1, {}
        for _ in range(100):
            if self.state:
                return
            time.sleep(0.05)
        raise SystemExit("The practice page did not start again.")


def close_leftovers() -> None:
    """A run that was cut off leaves its window open. Only windows with this check's own profile folder are closed."""
    script = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | Where-Object { $_.CommandLine -match 'cu-practice-' "
              "-and $_.CommandLine -match '--app=http://127.0.0.1:' } | ForEach-Object { taskkill /T /F /PID $_.ProcessId }")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, check=False)


def open_window(site: Site, folder: Path) -> subprocess.Popen[bytes]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        exe = p.chromium.executable_path
    quiet = subprocess.STARTUPINFO()
    quiet.dwFlags, quiet.wShowWindow = subprocess.STARTF_USESHOWWINDOW, 7  # minimised, so that it never takes the keyboard
    child = subprocess.Popen([exe, f"--app=http://127.0.0.1:{site.http.server_port}/", f"--user-data-dir={folder}", "--no-first-run",
                              "--no-default-browser-check", "--no-sandbox", "--disable-extensions", "--start-minimized", "--window-size=1100,800", "--window-position=60,60"], startupinfo=quiet)
    for _ in range(200):
        if site.state:
            return child
        time.sleep(0.05)
    raise SystemExit("The practice window did not open.")


def _front() -> int:
    import ctypes

    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def _send_behind(backend: Any, before: int) -> None:
    """A new window takes the front, and then "it stayed as it was" proves nothing: ours goes behind the owner's windows."""
    import ctypes

    user32, hwnd = ctypes.windll.user32, int(backend.list_windows()[0].window_id.split(":")[1])
    for _ in range(5):
        if user32.GetForegroundWindow() == hwnd:
            user32.ShowWindow(ctypes.c_void_p(hwnd), 6)
            time.sleep(0.2)
            user32.SwitchToThisWindow(ctypes.c_void_p(before), 1)  # what the owner had in front goes back there
            time.sleep(0.3)
        user32.ShowWindow(ctypes.c_void_p(hwnd), 4)
        user32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(1), 0, 0, 0, 0, 0x13)
        time.sleep(0.3)
        if user32.GetForegroundWindow() not in (0, hwnd):
            return
    raise SystemExit(f"[front {user32.GetForegroundWindow()}, ours {hwnd}] The practice window is still in front, so this check would prove nothing.")


def _seconds_since_input() -> float:
    """Since a real mouse or keyboard was last used on this PC. Messages to a window do not count, and this check never uses either."""
    import ctypes
    from ctypes import wintypes

    class Last(ctypes.Structure):
        _fields_ = [("size", wintypes.UINT), ("time", wintypes.DWORD)]

    last = Last(8, 0)
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last))
    return ((ctypes.windll.kernel32.GetTickCount() - last.time) & 0xFFFFFFFF) / 1000


def own_window() -> Any:
    from dataclasses import replace

    from secretary.collectors.desktop.win_uia import Win32DesktopBackend

    class OwnWindow(Win32DesktopBackend):
        """The real thing, but it can see this one window only, and moving the mouse or pressing a key is an error."""

        def _window_info(self, hwnd: int) -> Any:
            info = super()._window_info(hwnd)
            return replace(info, process_name="gemini.exe") if info.title == TITLE else info

        def list_windows(self) -> list[Any]:
            return [w for w in super().list_windows() if w.title == TITLE]

        def _input(self) -> Any:
            real = super()._input()

            def never(*_a: Any, **_k: Any) -> None:
                raise AssertionError("the owner's mouse or keyboard would have been used")

            real._send = real.bring_forward = never
            return real

        def open_app(self, name: str) -> str:
            return name

    return OwnWindow()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8097)
    ap.add_argument("--server", default="")
    ap.add_argument("--model-file", default="")
    ap.add_argument("--seconds", type=int, default=80)
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--only", nargs="*", default=["ai_task", "ai_chat", "ai_paste_only", "ai_chat_zh"])
    a = ap.parse_args()
    llm, proc, good, rows = None, None, 0, 0
    child = None
    with tempfile.TemporaryDirectory(prefix="cu-practice-", ignore_cleanup_errors=True) as td:
        folder = Path(td)
        try:
            if a.model_file:
                from eval.agent_speed import _serve, _settings
                from secretary.llm import server
                from secretary.llm.factory import make_llm

                s = _settings(a)
                proc = _serve(s, server.draft_file(s), folder / "server.log")
                llm = make_llm(s)
            tasks = [t for t in TASKS if t["id"] in a.only] * a.runs if llm else [TASKS[0]]
            close_leftovers()
            begun = time.time()
            before, site = _front(), Site()
            backend = own_window()
            with backend.front_stays():  # as the agent does it: the new window cannot take the front
                child = open_window(site, folder / "profile")
                for _ in range(200):
                    if backend.list_windows():
                        break
                    time.sleep(0.05)
            _send_behind(backend, before)
            for i, task in enumerate(tasks):
                if time.time() - begun > a.seconds:
                    print(f"Stopped after {a.seconds} s: {len(tasks) - i} tasks not run.")
                    break
                if i:
                    site.fresh()
                    backend = own_window()
                front, mouse = backend.foreground_window_id(), backend.cursor_position()
                planner = None
                if llm is None:
                    from tests.test_desktop_apps import _knows

                    planner = _knows(("click", "New chat"), ("click", "Task"), ("click", "Folder"), ("click", "campus-agent"),
                                     ("type", "Ask Gemini=owner:text"), ("click", "Send message"))
                run_folder = folder / f"run{i}"
                run_folder.mkdir()
                r = run_task(task, llm, run_folder, planner=planner, backend=backend, read_state=lambda: site.state)
                left_alone = backend.foreground_window_id() == front and backend.cursor_position() == mouse
                ours = {w.window_id for w in backend.list_windows()}
                # Input that came from the owner's own hands: then a moved mouse says nothing about us.
                owner_active = (not left_alone and backend.foreground_window_id() not in ours and _seconds_since_input() < r["s"] + 1)
                left_alone = left_alone or owner_active
                seen = {"front_is_ours": backend.foreground_window_id() in ours, "mouse_moved": backend.cursor_position() != mouse,
                        "sent": site.state.get("sent"), "text": site.state.get("text"),
                        "page": {k: site.state.get(k) for k in ("n", "mode", "folder", "new")}}
                print(json.dumps({**r, "left_alone": left_alone, "owner_active": owner_active,
                                  **({} if r["ok"] and left_alone else seen)}, ensure_ascii=False), flush=True)
                good, rows = good + (r["ok"] and left_alone), rows + 1
        finally:
            if child is not None:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(child.pid)], capture_output=True, check=False)
                site.http.shutdown()
            if proc is not None:
                proc.terminate()
                proc.wait(timeout=20)
    print(f"[Simulated] window built like the Gemini app, mouse and keyboard never used: {good}/{rows} passed")
    return 0 if good == rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
