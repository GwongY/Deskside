"""Start and stop the local model server (llama-server) from the dashboard, so nobody needs a command line.

Settings -> Model shows whether a model server answers on LLM_BASE_URL, which model and which expert adapters it
has, and offers Start (base model only, or with the campus experts) and Stop. It only ever runs the program named
in LLAMA_SERVER_BIN (it must be llama-server), on 127.0.0.1, with the files the owner set. Stop only closes a
server this dashboard started (its process id is kept in data/model-server.json); a server started elsewhere
(Strata, LM Studio, a script) is left alone and the page says so.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from secretary.llm.client import server_status
from secretary.procutil import NO_WINDOW, detached_kwargs

STATE_NAME = "model-server.json"
LOG_NAME = "model-server.log"
VISION_STATE_NAME = "vision-server.json"
VISION_LOG_NAME = "vision-server.log"


def host_port(base_url: str) -> tuple[str, int]:
    """Host and port of LLM_BASE_URL, without a URL library (this module opens no connection itself)."""
    hostport = base_url.split("://", 1)[-1].split("/", 1)[0]
    if hostport.startswith("["):
        host, _, rest = hostport[1:].partition("]")
        port = rest.lstrip(":")
    else:
        host, _, port = hostport.partition(":")
    return host or "127.0.0.1", int(port) if port.isdigit() else 8080


def _state_path(settings: Any, role: str = "chat") -> Path:
    return Path(settings.db_path).parent / (VISION_STATE_NAME if role == "vision" else STATE_NAME)


def _read_state(settings: Any, role: str = "chat") -> dict[str, Any]:
    try:
        return json.loads(_state_path(settings, role).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                                 timeout=10, **NO_WINDOW).stdout or ""
        except (OSError, subprocess.SubprocessError):
            return False
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def lora_files(settings: Any) -> list[str]:
    raw = str(getattr(settings, "llm_lora_files", "") or "").strip()
    return [] if raw.casefold() in ("", "off", "none") else [x.strip() for x in raw.split(",") if x.strip()]


def server_args(settings: Any, *, experts: bool) -> list[str]:
    """The llama-server command line: loopback only, the model alias the app asks for, the low-VRAM defaults
    from the README, and the expert files (applied per request only, never to every request)."""
    host, port = host_port(settings.llm_base_url)
    ctx = max(2048, min(int(getattr(settings, "llm_context_tokens", 16384) or 16384), 32768))
    args = [str(settings.llama_server_bin), "-m", str(settings.llm_model_file), "--alias", str(settings.llm_model),
            "--host", "127.0.0.1" if host in ("localhost", "127.0.0.1", "::1") else "127.0.0.1",
            "--port", str(port), "--ctx-size", str(ctx), "--reasoning", "off", "-ngl", "99", "--parallel", "1",
            "--cache-type-k", "q8_0", "--cache-type-v", "q8_0", "-fa", "on"]
    if experts:
        for f in lora_files(settings):
            args += ["--lora", f]
        args.append("--lora-init-without-apply")
    return args


def missing(settings: Any, *, experts: bool) -> list[str]:
    """What still has to be set before Start can work (plain words for the page)."""
    out = []
    exe = str(getattr(settings, "llama_server_bin", "") or "")
    if not exe or not Path(exe).is_file():
        out.append("the model server program (llama-server.exe)")
    model = str(getattr(settings, "llm_model_file", "") or "")
    if not model or not Path(model).is_file():
        out.append("the model file (.gguf)")
    if experts:
        files = lora_files(settings)
        if not files or not all(Path(f).is_file() for f in files):
            out.append("the expert files (.gguf)")
        if str(getattr(settings, "llm_lora_by_step", "") or "").strip().casefold() in ("", "off", "none"):
            out.append("which step uses which expert (campus experts)")
    return out


def status(settings: Any, *, probe: Callable[..., dict[str, Any]] = server_status,
           alive: Callable[[int], bool] = _alive) -> dict[str, Any]:
    st = probe(settings.llm_base_url)
    state = _read_state(settings)
    pid = int(state.get("pid") or 0)
    mine = bool(pid) and alive(pid)
    experts_on = str(getattr(settings, "llm_lora_by_step", "") or "").strip().casefold() not in ("", "off", "none")
    out = {"up": bool(st.get("up")), "loading": st.get("error") == "loading", "models": st.get("models") or [],
           "adapters": st.get("adapters") or [], "address": settings.llm_base_url, "model": settings.llm_model,
           "started_here": mine, "started_with_experts": bool(state.get("experts")) if mine else None,
           "experts_routing": experts_on, "can_start_base": not missing(settings, experts=False),
           "can_start_experts": not missing(settings, experts=True),
           "missing_base": missing(settings, experts=False), "missing_experts": missing(settings, experts=True),
           "log": str(_state_path(settings).parent / LOG_NAME) if mine or state else None}
    if out["up"]:
        names = ", ".join(out["models"]) or "a model"
        out["message"] = f"The model server is running ({names})."
        if out["adapters"]:
            out["message"] += f" It has {len(out['adapters'])} expert file(s) loaded."
        if experts_on and not out["adapters"]:
            out["message"] += (" Campus experts are switched on, but this server has no expert files loaded, so "
                               "every step uses the base model.")
        if settings.llm_model not in out["models"] and out["models"]:
            out["message"] += f" The app asks for \"{settings.llm_model}\", which this server does not list."
    elif out["loading"] or (mine and not out["up"]):
        out["message"] = "The model server is starting and loading the model. This can take a minute."
    else:
        out["message"] = ("The local model is offline. Ask still works with keywords, but it understands less. "
                          "Press Start to run it.")
    return out


def start(settings: Any, *, experts: bool, popen: Callable[..., Any] = subprocess.Popen,
          probe: Callable[..., dict[str, Any]] = server_status) -> tuple[int, str]:
    if probe(settings.llm_base_url).get("up"):
        return 1, "A model server is already running on this address. Stop it first to start another one."
    need = missing(settings, experts=experts)
    if need:
        return 1, "Set " + ", ".join(need) + " first (Settings -> Model)."
    exe = Path(settings.llama_server_bin)
    if exe.name.casefold() not in ("llama-server", "llama-server.exe"):
        return 1, "The model server program must be llama-server."
    state_path = _state_path(settings)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(state_path.parent / LOG_NAME, "ab")  # noqa: SIM115 - handed to the child process
    try:
        try:  # its own process: a dashboard restart leaves the model loaded (Stop closes it)
            proc = popen(server_args(settings, experts=experts), stdin=subprocess.DEVNULL, stdout=log,
                         stderr=subprocess.STDOUT, cwd=str(exe.parent), close_fds=True, **detached_kwargs())
        except OSError:
            proc = popen(server_args(settings, experts=experts), stdin=subprocess.DEVNULL, stdout=log,
                         stderr=subprocess.STDOUT, cwd=str(exe.parent), close_fds=True,
                         **detached_kwargs(breakaway=False))
    finally:
        log.close()
    state_path.write_text(json.dumps({"pid": int(getattr(proc, "pid", 0) or 0), "experts": experts,
                                      "started": datetime.now().astimezone().isoformat(timespec="seconds")}),
                          encoding="utf-8")
    which = "with the campus experts" if experts else "with the base model only"
    return 0, f"Starting the model server {which}. Loading takes up to a minute; this page updates by itself."


def stop(settings: Any, *, alive: Callable[[int], bool] = _alive,
         kill: Callable[[int], None] | None = None, probe: Callable[..., dict[str, Any]] = server_status,
         wait_s: float = 10.0, sleep: Callable[[float], None] = time.sleep) -> tuple[int, str]:
    state = _read_state(settings)
    pid = int(state.get("pid") or 0)
    if not pid or not alive(pid):
        _state_path(settings).unlink(missing_ok=True)
        if probe(settings.llm_base_url).get("up"):
            return 1, ("This model server was not started from the dashboard (for example Strata or LM Studio). "
                       "Close it where you started it.")
        return 0, "The model server is not running."
    try:
        if kill is not None:
            kill(pid)
        elif os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20, **NO_WINDOW)
        else:
            os.kill(pid, 15)
    except (OSError, subprocess.SubprocessError):
        return 1, "Could not stop the model server. Close llama-server in Task Manager."
    waited = 0.0
    while alive(pid) and waited < wait_s:
        sleep(0.5)
        waited += 0.5
    _state_path(settings).unlink(missing_ok=True)
    return 0, "Stopped the model server."


# ---------------------------------------------------------------- the screen-reading helper (vision model)

def vision_args(settings: Any) -> list[str]:
    """llama-server for the vision helper: the model and its projector, loopback only, its own port."""
    _host, port = host_port(settings.vision_base_url)
    return [str(settings.llama_server_bin), "-m", str(settings.vision_model_file), "--mmproj",
            str(settings.vision_mmproj_file), "--alias", "fara1.5-4b", "--host", "127.0.0.1", "--port", str(port),
            "--ctx-size", "8192", "-ngl", "99"]


def vision_missing(settings: Any) -> list[str]:
    out = []
    exe = str(getattr(settings, "llama_server_bin", "") or "")
    if not exe or not Path(exe).is_file():
        out.append("the model server program (llama-server.exe)")
    for key, label in (("vision_model_file", "the vision model file (.gguf)"),
                       ("vision_mmproj_file", "the vision projector file (mmproj .gguf)")):
        f = str(getattr(settings, key, "") or "")
        if not f or not Path(f).is_file():
            out.append(label)
    return out


def vision_status(settings: Any, *, probe: Callable[..., dict[str, Any]] = server_status,
                  alive: Callable[[int], bool] = _alive) -> dict[str, Any]:
    st = probe(settings.vision_base_url)
    state = _read_state(settings, "vision")
    pid = int(state.get("pid") or 0)
    mine = bool(pid) and alive(pid)
    need = vision_missing(settings)
    out = {"up": bool(st.get("up")), "loading": st.get("error") == "loading", "address": settings.vision_base_url,
           "started_here": mine, "can_start": not need, "missing": need}
    if out["up"]:
        out["message"] = ("The screen-reading helper is running. When a page's text is not enough, the browser "
                          "agent looks at a screenshot on this PC.")
    elif out["loading"] or mine:
        out["message"] = "The screen-reading helper is starting. This can take a minute."
    else:
        out["message"] = ("The screen-reading helper is off. The browser agent still reads pages from their text; "
                          "only pages it can't read that way need it.")
    return out


def start_vision(settings: Any, *, popen: Callable[..., Any] = subprocess.Popen,
                 probe: Callable[..., dict[str, Any]] = server_status) -> tuple[int, str]:
    if probe(settings.vision_base_url).get("up"):
        return 1, "The screen-reading helper is already running."
    need = vision_missing(settings)
    if need:
        return 1, "Set " + ", ".join(need) + " first (Settings -> Model)."
    exe = Path(settings.llama_server_bin)
    if exe.name.casefold() not in ("llama-server", "llama-server.exe"):
        return 1, "The model server program must be llama-server."
    path = _state_path(settings, "vision")
    path.parent.mkdir(parents=True, exist_ok=True)
    log = open(path.parent / VISION_LOG_NAME, "ab")  # noqa: SIM115 - handed to the child process
    try:
        try:
            proc = popen(vision_args(settings), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                         cwd=str(exe.parent), close_fds=True, **detached_kwargs())
        except OSError:
            proc = popen(vision_args(settings), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                         cwd=str(exe.parent), close_fds=True, **detached_kwargs(breakaway=False))
    finally:
        log.close()
    path.write_text(json.dumps({"pid": int(getattr(proc, "pid", 0) or 0),
                                "started": datetime.now().astimezone().isoformat(timespec="seconds")}),
                    encoding="utf-8")
    return 0, "Starting the screen-reading helper. It takes up to a minute; this page updates by itself."


def stop_vision(settings: Any, *, alive: Callable[[int], bool] = _alive,
                kill: Callable[[int], None] | None = None, probe: Callable[..., dict[str, Any]] = server_status,
                wait_s: float = 10.0, sleep: Callable[[float], None] = time.sleep) -> tuple[int, str]:
    state = _read_state(settings, "vision")
    pid = int(state.get("pid") or 0)
    if not pid or not alive(pid):
        _state_path(settings, "vision").unlink(missing_ok=True)
        if probe(settings.vision_base_url).get("up"):
            return 1, "This helper was not started from the dashboard. Close it where you started it."
        return 0, "The screen-reading helper is not running."
    try:
        if kill is not None:
            kill(pid)
        elif os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20, **NO_WINDOW)
        else:
            os.kill(pid, 15)
    except (OSError, subprocess.SubprocessError):
        return 1, "Could not stop the helper. Close llama-server in Task Manager."
    waited = 0.0
    while alive(pid) and waited < wait_s:
        sleep(0.5)
        waited += 0.5
    _state_path(settings, "vision").unlink(missing_ok=True)
    return 0, "Stopped the screen-reading helper."


def resume_after_restart(settings: Any, *, alive: Callable[[int], bool] = _alive,
                         probe: Callable[..., dict[str, Any]] = server_status,
                         popen: Callable[..., Any] = subprocess.Popen) -> list[str]:
    """When the dashboard starts: a model server (or the screen-reading helper) that was started here and never
    stopped with Stop, but is gone now (a restart closed it, or Windows ended it with the dashboard), is started
    again the same way. Stop removes the note, so a server the owner stopped stays stopped. Returns what restarted."""
    done: list[str] = []
    state = _read_state(settings)
    pid = int(state.get("pid") or 0)
    if state and not (pid and alive(pid)) and not probe(settings.llm_base_url).get("up"):
        code, _msg = start(settings, experts=bool(state.get("experts")), popen=popen, probe=probe)
        if code == 0:
            done.append("model")
    vstate = _read_state(settings, "vision")
    vpid = int(vstate.get("pid") or 0)
    if vstate and not (vpid and alive(vpid)) and not probe(settings.vision_base_url).get("up"):
        code, _msg = start_vision(settings, popen=popen, probe=probe)
        if code == 0:
            done.append("vision")
    return done

