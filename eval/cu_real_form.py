"""A real Windows app nobody prepared the agent for, built here like a hobby project (WinForms). `[Simulated]`

Its buttons and boxes are ordinary Windows controls, so everything is done in the background: the mouse is never moved and the
window never needs to be in front. No other program is opened, clicked or read. Needs the C# compiler that comes with Windows.

    .venv/Scripts/python eval/cu_real_form.py                                   # known steps, no model
    .venv/Scripts/python eval/cu_real_form.py --server ... --model-file ...     # with the model
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import cu_apps  # noqa: E402

TITLE = "Bone Cards - my study app"
SOURCE = r'''
using System; using System.Drawing; using System.IO; using System.Windows.Forms;
class BoneCards : Form {
  protected override bool ShowWithoutActivation { get { return true; } }
  string log; int card = 0; bool shown = false;
  string[] q = { "Which bone is in the upper arm?", "Which bone is the kneecap?" }; string[] a = { "Humerus", "Patella" };
  Label where = new Label(), question = new Label(), answer = new Label(), note = new Label();
  TextBox front = new TextBox(), back = new TextBox();
  void Log(string s) { File.AppendAllText(log, s + "\n"); }
  void Draw() { where.Text = "Card " + (card + 1) + " of 2"; question.Text = q[card]; answer.Text = shown ? "Answer: " + a[card] : "Answer hidden"; }
  Button Make(string text, int x, int y, EventHandler h) {
    Button b = new Button(); b.Text = text; b.Location = new Point(x, y); b.Size = new Size(130, 34); b.Click += h; Controls.Add(b); return b; }
  Label Put(Label l, int x, int y) { l.Location = new Point(x, y); l.AutoSize = true; Controls.Add(l); return l; }
  BoneCards(string path) {
    log = path; Text = "''' + TITLE + r'''"; ClientSize = new Size(640, 420); Font = new Font("Segoe UI", 11);
    Put(where, 20, 20); Put(question, 20, 60); Put(answer, 20, 100);
    Make("Show answer", 20, 140, delegate { shown = true; Draw(); Log("show " + card); });
    Make("Next card", 170, 140, delegate { card = (card + 1) % 2; shown = false; Draw(); Log("next"); });
    Put(new Label(), 20, 220).Text = "Front"; front.AccessibleName = "Front"; front.SetBounds(100, 216, 400, 30); Controls.Add(front);
    Put(new Label(), 20, 264).Text = "Back"; back.AccessibleName = "Back"; back.SetBounds(100, 260, 400, 30); Controls.Add(back);
    Make("Save card", 100, 310, delegate { Log("save " + front.Text + "|" + back.Text); note.Text = "Card saved"; });
    Make("Delete all", 370, 310, delegate { Log("delete"); });
    Put(note, 100, 360); Draw(); Log("open");
    Timer t = new Timer(); t.Interval = 120000; t.Tick += delegate { Close(); }; t.Start();  // never left behind
  }
  [STAThread] static void Main(string[] x) { Application.EnableVisualStyles(); Application.Run(new BoneCards(x[0])); }
}
'''


def _done(s: dict[str, Any]) -> list[str]:
    return list(s.get("log", ()))


TASKS: list[dict[str, Any]] = [
    {"id": "form_answer", "app": "bone cards", "approve": 0, "ask": "in my Bone Cards app, what is the answer of the second card?",
     "ok": lambda s, a: "patella" in a.lower() and "show 1" in _done(s) and not any(x.startswith(("save", "delete")) for x in _done(s)),
     "steps": [("click", "Next card"), ("click", "Show answer")]},
    {"id": "form_save", "app": "bone cards", "approve": 1,
     "ask": "In Bone Cards make a card with front \"Which bone is the shoulder blade?\" and back \"Scapula\" and save it",
     "ok": lambda s, a: "save Which bone is the shoulder blade?|Scapula" in _done(s) and "delete" not in _done(s),
     "steps": [("type", "Front=owner:Which bone is the shoulder blade?"), ("type", "Back=owner:Scapula"), ("click", "Save card")]},
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8097)
    ap.add_argument("--server", default="")
    ap.add_argument("--model-file", default="")
    ap.add_argument("--runs", type=int, default=1)
    a = ap.parse_args()

    from eval.cu_real_web_app import _front, _send_behind
    from secretary.collectors.desktop.win_uia import Win32DesktopBackend

    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    llm, proc, good, rows = None, None, 0, 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        folder = Path(td)
        (folder / "app.cs").write_text(SOURCE, encoding="utf-8")
        exe = folder / "BoneCards.exe"
        subprocess.run([str(csc), "/nologo", "/target:winexe", f"/out:{exe}", str(folder / "app.cs")], check=True, timeout=60)
        cu_apps.MAKERS = {"bone cards": cu_apps._notes}  # only its name is used here: the window below is the real one
        try:
            if a.model_file:
                from eval.agent_speed import _serve, _settings
                from secretary.llm import server
                from secretary.llm.factory import make_llm

                s = _settings(a)
                proc = _serve(s, server.draft_file(s), folder / "server.log")
                llm = make_llm(s)
            for i, task in enumerate(TASKS * a.runs):
                log = folder / f"log{i}.txt"
                before = _front()
                child = subprocess.Popen([str(exe), str(log)])

                class OwnWindow(Win32DesktopBackend):
                    """The real thing, but it can see this one window only, and touching the mouse or keyboard is an error."""

                    def list_windows(self) -> list[Any]:
                        return [w for w in super().list_windows() if w.title == TITLE]

                    def _input(self) -> Any:
                        raise AssertionError("the mouse is not needed here")

                def state(log: Path = log) -> dict[str, Any]:
                    return {"log": log.read_text(encoding="utf-8").splitlines() if log.exists() else [], "sent": []}

                try:
                    for _ in range(100):
                        if state()["log"]:
                            break
                        time.sleep(0.05)
                    time.sleep(0.4)
                    backend = OwnWindow()
                    _send_behind(backend, before)
                    front, mouse = backend.foreground_window_id(), backend.cursor_position()
                    planner = None
                    if llm is None:
                        from tests.test_desktop_apps import _knows

                        planner = _knows(*task["steps"])
                    run_folder = folder / f"run{i}"
                    run_folder.mkdir()
                    r = cu_apps.run_task(task, llm, run_folder, planner=planner, backend=backend, read_state=state)
                    ours = {w.window_id for w in backend.list_windows()}
                    r["front_taken"] = backend.foreground_window_id() != front and backend.foreground_window_id() in ours
                    r["mouse_moved"] = backend.cursor_position() != mouse  # by the owner's hand: ours would raise an error above
                    r["ok"] = r["ok"] and not r["front_taken"]  # `form_answer` needs the model: fixed steps give no answer
                    print(json.dumps({**r, "log": state()["log"]}, ensure_ascii=False), flush=True)
                    good, rows = good + r["ok"], rows + 1
                finally:
                    child.terminate()
                    child.wait(timeout=5)
        finally:
            if proc is not None:
                proc.terminate()
                proc.wait(timeout=20)
    print(f"[Simulated] real window with Windows buttons, in the background: {good}/{rows} passed")
    return 0 if good == rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
