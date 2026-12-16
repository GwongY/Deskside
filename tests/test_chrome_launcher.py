"""`secretary chrome`: a fixed profile + restored session keeps Canvas/Blackboard signed in across restarts.
Offline: Chrome is never started (popen is faked) and no password is ever involved."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from secretary import chrome_launcher as cl
from secretary.__main__ import main


def _settings(tmp_path, chrome_path=""):
    return SimpleNamespace(chrome_cdp_url="http://127.0.0.1:9333", chrome_path=chrome_path,
                           chrome_profile_dir=tmp_path / "chrome-profile")


def _fake_chrome(tmp_path) -> Path:
    exe = tmp_path / "chrome.exe"
    exe.write_text("")
    return exe


def test_args_keep_one_profile_and_restore_the_session(tmp_path):
    args = cl.chrome_args(Path("chrome.exe"), tmp_path / "p", 9333)
    assert "--restore-last-session" in args  # keeps session cookies across a Chrome/PC restart
    assert f"--user-data-dir={(tmp_path / 'p').resolve()}" in args
    assert "--remote-debugging-port=9333" in args
    assert "--remote-debugging-address=127.0.0.1" in args
    assert not any("password" in a.lower() for a in args)


def test_launch_starts_chrome_with_the_profile(tmp_path):
    calls = []
    s = _settings(tmp_path, str(_fake_chrome(tmp_path)))
    code, msg = cl.launch(s, tcp_probe=lambda h, p: False, popen=lambda a, **kw: calls.append((a, kw)))
    assert code == 0 and len(calls) == 1
    assert "--restore-last-session" in calls[0][0]
    assert (tmp_path / "chrome-profile").is_dir()
    assert "Stay signed in" in msg  # first-time hint


def test_launch_does_nothing_when_already_running(tmp_path):
    calls = []
    code, msg = cl.launch(_settings(tmp_path, str(_fake_chrome(tmp_path))), tcp_probe=lambda h, p: True,
                          popen=lambda a, **kw: calls.append(a))
    assert code == 0 and calls == [] and "already running" in msg


def test_launch_reports_missing_chrome(tmp_path):
    code, msg = cl.launch(_settings(tmp_path, str(tmp_path / "nope.exe")), tcp_probe=lambda h, p: False,
                          popen=lambda a, **kw: None)
    assert code == 1 and "CHROME_PATH" in msg


def test_find_chrome_checks_program_files(tmp_path):
    exe = tmp_path / "Google" / "Chrome" / "Application" / "chrome.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    assert cl.find_chrome(env={"PROGRAMFILES": str(tmp_path)}, which=lambda n: None) == exe


def test_autostart_writes_and_removes_startup_script(tmp_path):
    env = {"APPDATA": str(tmp_path / "AppData")}
    s = _settings(tmp_path, str(_fake_chrome(tmp_path)))
    code, _ = cl.set_autostart(s, True, env=env)
    target = cl.startup_folder(env) / cl.AUTOSTART_NAME
    assert code == 0 and target.exists()
    text = target.read_text(encoding="utf-8")
    assert "--restore-last-session" in text and "password" not in text.lower()
    code, _ = cl.set_autostart(s, False, env=env)
    assert code == 0 and not target.exists()


def test_autostart_needs_windows(tmp_path):
    code, msg = cl.set_autostart(_settings(tmp_path), True, env={})
    assert code == 1 and "Windows" in msg


def test_cli_chrome_command_is_wired(monkeypatch):
    seen = {}

    def fake_run(settings, *, autostart, remove_autostart, tcp_probe):
        seen.update(autostart=autostart, remove=remove_autostart)
        return 0

    monkeypatch.setattr(cl, "run", fake_run)
    assert main(["chrome", "--autostart"]) == 0
    assert seen == {"autostart": True, "remove": False}


def test_cdp_port_parsing():
    assert cl.cdp_port("http://127.0.0.1:9333") == 9333
    assert cl.cdp_port("http://localhost:9444/json") == 9444
    assert cl.cdp_port("http://localhost") == 9333
