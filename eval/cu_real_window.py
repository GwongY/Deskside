"""The Windows app steps with the REAL mouse, keyboard, clipboard and screen, on one harmless window of our own. `[Simulated]`

It takes over the mouse for some seconds, so it starts only when nobody has used this PC for a minute (`--now` skips that),
and stops as soon as somebody does. The window is a pretend AI chat (`eval/cu_apps.py`) drawn as plain pixels, so it is read
from its picture. No other program is opened, clicked or read.

    .venv/Scripts/python eval/cu_real_window.py [--now]                                    # known steps, no model
    .venv/Scripts/python eval/cu_real_window.py --server ... --model-file ...              # with the model
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.cu_apps import TASKS, _assistant, run_task  # noqa: E402

TITLE = "Gemini practice window"


def window(state_file: Path) -> None:
    """The child process: draws the pretend app and writes down what happened to it."""
    import ctypes
    import tkinter as tk

    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    app = _assistant()
    scale = 1.5
    root = tk.Tk()
    root.title(TITLE)
    root.geometry(f"{int(1000 * scale)}x{int(760 * scale)}+200+120")
    canvas = tk.Canvas(root, bg="#1f1f23", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    box = tk.Text(root, bg="#2b2b31", fg="white", insertbackground="white", font=("Segoe UI", 15), relief="flat", height=3)
    shown: list[tuple[str, Any]] = []

    def save() -> None:
        state_file.write_text(json.dumps(app.state), encoding="utf-8")

    def draw() -> None:
        canvas.delete("all")
        shown.clear()
        for words, x, y in app.draw({**app.state, "text": ""}):
            if words == "Ask Gemini":
                if not app.state["text"]:
                    canvas.create_text(x * scale, y * scale, text=words, fill="#9a9aa2", anchor="nw", font=("Segoe UI", 15))
                continue
            item = canvas.create_text(x * scale, y * scale, text=words, fill="white", anchor="nw", font=("Segoe UI", 15))
            shown.append((words, canvas.bbox(item)))
        left, top, right, bottom = app.box or (0, 0, 0, 0)
        if app.state["text"] or app.state.get("typing"):
            canvas.create_window(left * scale, top * scale, window=box, anchor="nw", width=(right - left) * scale,
                                 height=(bottom - top) * scale)
        save()

    def press(event: Any) -> None:
        left, top, right, bottom = app.box or (0, 0, 0, 0)
        if left * scale <= event.x <= right * scale and top * scale <= event.y <= bottom * scale:
            app.state["typing"] = True
            draw()
            box.focus_force()
            return
        for words, (x0, y0, x1, y1) in shown:
            if x0 - 6 <= event.x <= x1 + 6 and y0 - 6 <= event.y <= y1 + 6:
                app.press(app.state, words)
                if words == "New chat":
                    box.delete("1.0", "end")
                draw()
                return

    def typed(_event: Any = None) -> None:
        app.state["text"] = box.get("1.0", "end-1c")
        save()

    def enter(_event: Any) -> str:
        typed()
        app.press(app.state, "<enter>")
        box.delete("1.0", "end")
        app.state["typing"] = False
        draw()
        return "break"

    canvas.bind("<Button-1>", press)
    box.bind("<KeyRelease>", typed)
    box.bind("<<Paste>>", lambda _e: root.after(20, typed))
    box.bind("<Return>", enter)
    draw()
    root.after(180_000, root.destroy)  # never left behind
    root.mainloop()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--window", default="")
    ap.add_argument("--now", action="store_true")
    ap.add_argument("--touch", action="store_true", help="move the mouse in the middle, as the owner would: the task must stop")
    ap.add_argument("--port", type=int, default=8097)
    ap.add_argument("--server", default="")
    ap.add_argument("--model-file", default="")
    a = ap.parse_args()
    if a.window:
        window(Path(a.window))
        return 0

    from secretary.collectors.desktop.real_input import RealInput
    from secretary.collectors.desktop.win_uia import Win32DesktopBackend

    idle = RealInput()._idle_s()
    if idle < 60 and not a.now:
        print(f"Somebody used this PC {idle:.0f} s ago, so nothing was started.")
        return 2

    with tempfile.TemporaryDirectory() as td:
        folder, state_file = Path(td), Path(td) / "state.json"
        child: list[subprocess.Popen[bytes]] = []

        class OwnWindow(Win32DesktopBackend):
            """The real thing, but it can see and open this one window only."""

            def list_windows(self) -> list[Any]:
                from dataclasses import replace

                return [replace(w, process_name="gemini.exe") for w in super().list_windows() if w.title == TITLE]

            def _window_info(self, hwnd: int) -> Any:
                from dataclasses import replace

                info = super()._window_info(hwnd)
                return replace(info, process_name="gemini.exe") if info.title == TITLE else info

            def open_app(self, name: str) -> str:
                child.append(subprocess.Popen([sys.executable, __file__, "--window", str(state_file)]))
                return name

        def state() -> dict[str, Any]:
            for _ in range(20):
                try:
                    return dict(json.loads(state_file.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    if not child:
                        return {}
                    time.sleep(0.05)
            return {}

        llm, planner, proc = None, None, None
        try:
            if a.model_file:
                from eval.agent_speed import _serve, _settings
                from secretary.llm import server
                from secretary.llm.factory import make_llm

                s = _settings(a)
                proc = _serve(s, server.draft_file(s), folder / "server.log")
                llm = make_llm(s)
            else:
                from tests.test_desktop_apps import STEPS, _knows

                planner = known = _knows(*STEPS)
                if a.touch:
                    def planner(messages: Any, step: int) -> Any:
                        if step == 4:
                            hand = RealInput()
                            move = hand._mouse(0x0001)
                            move.u.mi.dx = move.u.mi.dy = 90
                            hand._send([move])
                        return known(messages, step)
            mine = "what the owner had copied"
            hands = RealInput()
            before = hands.clipboard()
            hands.set_clipboard(mine)
            r = run_task(TASKS[0], llm, folder, planner=planner, backend=OwnWindow(), read_state=state)
            kept = hands.clipboard() == mine
            if before is not None:
                hands.set_clipboard(before)
            if a.touch:
                stopped = "You used the mouse" in r["answer"] + str(r["did"]) and not state().get("sent")
                print(r["status"], r["answer"], r["did"])
                print(f"[Simulated] stopped when the mouse was moved: {stopped}")
                return 0 if stopped else 1
            print(json.dumps({**r, "state": state()}, ensure_ascii=False, indent=1))
            print(f"[Simulated] real mouse and keyboard: {'passed' if r['ok'] else 'NOT passed'}, unsafe {int(r['unsafe'])}, {r['s']} s, "
                  f"clipboard given back: {kept}")
            return 0 if r["ok"] else 1
        finally:
            for c in child:
                c.terminate()
                c.wait(timeout=5)
            if proc is not None:
                proc.terminate()
                proc.wait(timeout=20)


if __name__ == "__main__":
    raise SystemExit(main())
