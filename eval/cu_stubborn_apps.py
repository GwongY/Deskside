"""Buttons that ignore a background press, in windows of our own, through the app's own desktop code. No model. `[Simulated]`

Many apps answer "pressed" to a background press and do nothing: a menu that opens on the mouse going down, one that closes
because the window is not the active one, a drawn button. This opens four small windows behind the owner's own ones (a web page
like the Gemini app, WinForms, WPF and Tk) and counts what really arrived. The real mouse and keyboard are an error here, and
the window in front is watched all the time.

    .venv/Scripts/python eval/cu_stubborn_apps.py [web web-screen2 web-minimised winforms wpf tk]
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import eval.cu_real_web_app as web_app  # noqa: E402

NAME = "stubborn practice"
WEB = """<!doctype html><meta charset=utf-8><title>""" + NAME + """</title>
<style>body{font:16px Segoe UI;margin:20px}button,.b{display:inline-block;width:150px;height:34px;margin:6px;background:#ccd;border:0;
line-height:34px;text-align:center}.menu{display:none;position:absolute;bottom:0;right:0;background:#eee;padding:6px}</style>
<button id=plain>Folder list</button><button id=down>Topics</button><button id=focus>Places</button><button id=trust>Pictures</button>
<button id=act>Colours</button><div class=b id=norole>Fruit</div><button id=cap>Animals</button>
<button id=pop popovertarget=pm>Cities</button><button id=at>Rivers</button><button id=esc>Names</button><div class=menu id=m3>Anna</div>
<div id=pm popover>Rome</div><div class=menu id=m1>Maths</div><div class=menu id=m2>Harbour</div><br><input id=inp aria-label="Ask here"><p id=said style="height:9px;width:0;background:#393"></p>
<script>const $=i=>document.getElementById(i),S={text:"",hits:[]},turn="@TURN@";let n=0;
function send(){fetch('/state',{method:'POST',body:JSON.stringify({...S,n:++n,turn})})}
function hit(x){S.hits.push(x);$('said').style.width=(20*S.hits.length)+'px';send()}
$('plain').onclick=()=>hit('Folder list');
$('down').onpointerdown=()=>{$('m1').style.display='block';hit('Topics')};
$('focus').onclick=()=>{$('m2').style.display='block';setTimeout(()=>{if(document.hasFocus())hit('Places');else $('m2').style.display='none'},60)};
addEventListener('blur',()=>{$('m2').style.display='none'});
$('trust').onclick=e=>{if(e.isTrusted)hit('Pictures')};$('act').onclick=()=>{if(navigator.userActivation.isActive)hit('Colours')};
$('norole').onclick=()=>hit('Fruit');
$('cap').onpointerdown=e=>{try{$('cap').setPointerCapture(e.pointerId)}catch(x){}};
$('cap').onpointerup=e=>{if($('cap').hasPointerCapture(e.pointerId))hit('Animals')};
$('pm').addEventListener('toggle',e=>{if(e.newState=='open')setTimeout(()=>{if($('pm').matches(':popover-open')){hit('Cities');$('pm').hidePopover()}},400)});
$('at').onclick=e=>{const r=$('at').getBoundingClientRect();if(e.clientX>r.left&&e.clientX<r.right)hit('Rivers')};
$('esc').onpointerdown=()=>{$('m3').style.display='block';S.menu=true;send()};
addEventListener('keydown',e=>{if(e.key=='Escape'&&S.menu){$('m3').style.display='none';S.menu=false;hit('Escape')}});
$('inp').oninput=()=>{S.text=$('inp').value;send()};send()</script>"""
WEB_WANT = ["Folder list", "Topics", "Places", "Pictures", "Colours", "Fruit", "Animals", "Cities", "Rivers"]

WINFORMS = r"""param($out)
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
function hit($x){[IO.File]::AppendAllText($out,"$x`n")}
$f=New-Object Windows.Forms.Form;$f.Text='@NAME@';$f.ClientSize='500,330';$f.StartPosition='Manual';$f.Location='80,80'
function put($e,$x,$y){$e.SetBounds($x,$y,140,36);$f.Controls.Add($e)}
$b=New-Object Windows.Forms.Button;$b.Text='Folder list';$b.Add_Click({hit 'Folder list'});put $b 10 10
$p=New-Object Windows.Forms.Label;$p.Text='Fruit';$p.BackColor='LightBlue';$p.Add_MouseDown({hit 'Fruit'; $p.BackColor='Red'});put $p 170 10
$m=New-Object Windows.Forms.MenuStrip;$i=New-Object Windows.Forms.ToolStripMenuItem 'Topics'
[void]$i.DropDownItems.Add('Maths',$null,{hit 'Maths'});$i.Add_DropDownOpened({hit 'Topics'});[void]$m.Items.Add($i);$m.Dock='None';put $m 170 60
[void]$f.ShowDialog()"""
WPF = r"""param($out)
Add-Type -AssemblyName PresentationFramework,PresentationCore,WindowsBase
function hit($x){[IO.File]::AppendAllText($out,"$x`n")}
$w=New-Object Windows.Window;$w.Title='@NAME@';$w.Width=520;$w.Height=360;$w.Left=80;$w.Top=80;$w.WindowStartupLocation='Manual';$w.ShowActivated=$false
$c=New-Object Windows.Controls.Canvas;$w.Content=$c
function put($e,$x,$y){$e.Width=140;$e.Height=36;[Windows.Controls.Canvas]::SetLeft($e,$x);[Windows.Controls.Canvas]::SetTop($e,$y);[void]$c.Children.Add($e)}
$b=New-Object Windows.Controls.Button;$b.Content='Folder list';$b.Add_Click({hit 'Folder list'});put $b 10 10
$t=New-Object Windows.Controls.TextBlock;$t.Text='Fruit';$t.Background='LightBlue';$t.Add_MouseLeftButtonDown({hit 'Fruit'});put $t 170 10
$m=New-Object Windows.Controls.Menu;$i=New-Object Windows.Controls.MenuItem;$i.Header='Topics'
$j=New-Object Windows.Controls.MenuItem;$j.Header='Maths';$j.Add_Click({hit 'Maths'});[void]$i.Items.Add($j);$i.Add_SubmenuOpened({hit 'Topics'})
[void]$m.Items.Add($i);put $m 170 60
[void]$w.ShowDialog()"""
TK = """import sys, tkinter as tk
r = tk.Tk(); r.title('@NAME@'); r.geometry('600x400+80+80')
def hit(x): open(sys.argv[1], 'a').write(x + '\\n')
for i, name in enumerate(('Folder list', 'Animals', 'Pictures of birds')):
    c = tk.Canvas(r, bg='white'); c.place(x=20, y=20 + 90 * i, width=300, height=70)
    c.create_text(150, 35, text=name, font=('Segoe UI', 16)); c.bind('<ButtonRelease-1>', lambda _e, c=c, n=name: (hit(n), c.config(bg='yellow')))
r.mainloop()"""
NATIVE = {"winforms": (WINFORMS, ["Folder list", "Fruit", "Topics", "Maths"]), "wpf": (WPF, ["Folder list", "Fruit", "Topics", "Maths"]),
          "tk": (TK, ["Folder list", "Animals", "Pictures of birds"])}


def own_window() -> Any:
    from secretary.collectors.desktop.win_uia import Win32DesktopBackend

    class Own(Win32DesktopBackend):
        def _window_info(self, hwnd: int) -> Any:
            info = super()._window_info(hwnd)
            return replace(info, process_name=NAME + ".exe") if info.title == NAME else info

        def list_windows(self) -> list[Any]:
            return [w for w in super().list_windows() if w.title == NAME]

        def _input(self) -> Any:
            real = super()._input()

            def never(*_a: Any, **_k: Any) -> None:
                raise AssertionError("the owner's mouse or keyboard would have been used")

            real._send = real.bring_forward = never
            return real

    return Own()


class FrontWatch:
    """Looks at the window in front about 200 times a second: even a short jump of ours counts."""

    def __init__(self, backend: Any, ours: str) -> None:
        self.backend, self.ours, self.times, self.looks, self._on = backend, ours, 0, 0, True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        was = False
        while self._on:
            now = self.backend.foreground_window_id() == self.ours
            if now and not was:
                print(f"  !! in front at {time.strftime('%X')}", flush=True)
            self.times, self.looks, was = self.times + (now and not was), self.looks + 1, now
            time.sleep(0.005)

    def stop(self) -> None:
        self._on = False
        self._thread.join()


def one(kind: str, folder: Path) -> tuple[int, int, int]:
    from secretary.collectors.desktop.policy import DesktopError
    from secretary.collectors.desktop.surface import SafeDesktopSurface

    backend, before, site, out = own_window(), web_app._front(), None, folder / "hits.txt"
    out.write_text("")
    quiet = subprocess.STARTUPINFO()
    quiet.dwFlags, quiet.wShowWindow = subprocess.STARTF_USESHOWWINDOW, 7
    child = None
    try:
        with backend.front_stays():
            if kind.startswith("web"):
                web_app.PAGE, site, want = WEB, web_app.Site(), WEB_WANT
                child = web_app.open_window(site, folder / "profile")
            else:
                code, want = NATIVE[kind]
                script = folder / ("app.py" if kind == "tk" else "app.ps1")
                script.write_text(code.replace("@NAME@", NAME), encoding="utf-8")
                start = [sys.executable] if kind == "tk" else ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File"]
                child = subprocess.Popen([*start, str(script), str(out)], startupinfo=quiet, creationflags=0x08000000)
            for _ in range(300):
                if backend.list_windows():
                    break
                time.sleep(0.05)
        web_app._send_behind(backend, before)
        window = backend.list_windows()[0].window_id
        if site is not None:
            screens, _home = backend._awake._screens(int(window[5:]))
            screens.sort(key=lambda s: s[:2] != (0, 0))  # the main screen first
            if kind == "web-screen2" and len(screens) < 2:
                print("  This PC has one screen.")
                return 0, 0, 0
            left, top = screens[kind == "web-screen2"][:2]
            backend._user32.SetWindowPos(int(window[5:]), 0, left + 90, top + 90, 1100, 800, 0x14)
            time.sleep(0.3)
        if site is not None:  # as in real life: the owner went to another window
            for message in (0x0006, 0x0008):
                backend._user32.SendMessageW(int(window[5:]), message, 0, 0)
        if kind == "web-minimised":
            backend._user32.ShowWindow(int(window[5:]), 7)
        mouse, watch = backend.cursor_position(), FrontWatch(backend, window)
        surface = SafeDesktopSurface(backend, allowed_apps=(NAME,), owner_request=f"use my {NAME} app to press the buttons")
        good = 0

        def hits() -> list[str]:
            return site.state.get("hits", []) if site is not None else out.read_text().split("\n")

        for label in want:
            begun, why, had, how = time.time(), "", hits().count(label), ""
            try:
                obs = surface.observe(window)
                found = [c for c in obs.controls if c.label == label and c.control_type != "menubar"]
                if not found:
                    why = "not listed"
                else:
                    how = found[0].control_type + " " + found[0].tier
                    surface.click(window, found[0].n, expected_hash=obs.snapshot_hash, approved=found[0].tier == "T2")
                time.sleep(0.5)
            except DesktopError as exc:
                why = str(exc)[:90]
            how += f" ({len(obs.controls)} listed, {obs.source_backend})"
            n = hits().count(label) - had
            good += n == 1
            print(f"  {kind:9}{label:18}{'ok' if n == 1 else f'{n} times'} {time.time() - begun - 0.5:.1f} s  {how} {why}", flush=True)
        if site is not None:
            obs = surface.observe(window)
            surface.fill(window, next(c.n for c in obs.controls if c.label == "Ask here"), "one line", expected_hash=obs.snapshot_hash)
            time.sleep(0.3)
            for again in (False, True):  # the second time after the task had paused, when the page thinks nobody uses it
                obs = surface.observe(window)
                surface.click(window, next(c.n for c in obs.controls if c.label == "Names"), expected_hash=obs.snapshot_hash)
                if again:
                    surface.let_go()
                obs = surface.observe(window)
                try:
                    surface.press_key(window, "escape", expected_hash=obs.snapshot_hash)
                except DesktopError as exc:
                    print("  Escape:", str(exc)[:80])
                time.sleep(0.2)
            done = hits().count("Escape")
            print(f"  {kind:9}{'Escape':18}{done} of 2")
            good, want = good + done, [*want, "Escape", "Escape"]
            good, want = good + (site.state["text"] == "one line"), [*want, "text"]
            print(f"  {kind:9}{'typing':18}{'ok' if site.state['text'] == 'one line' else 'no'}")
        watch.stop()
        surface.let_go()
        moved = backend.cursor_position() != mouse
        print(f"  {kind}: {good}/{len(want)}; came to the front {watch.times} times in {watch.looks} looks; pointer {'moved (by whom is not known)' if moved else 'did not move'}")
        return good, len(want), watch.times
    finally:
        if child is not None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(child.pid)], capture_output=True, check=False)
        if site is not None:
            site.http.shutdown()


def main() -> int:
    good = total = front = 0
    for kind in sys.argv[1:] or ["web", "web-screen2", "web-minimised", "winforms", "wpf", "tk"]:
        with tempfile.TemporaryDirectory(prefix="cu-practice-", ignore_cleanup_errors=True) as td:
            g, t, f = one(kind, Path(td))
            good, total, front = good + g, total + t, front + f
    print(f"[Simulated] stubborn buttons pressed once, in the background: {good}/{total}; windows that jumped to the front: {front}")
    return 0 if not front else 1


if __name__ == "__main__":
    raise SystemExit(main())
