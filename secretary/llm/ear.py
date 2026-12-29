"""Sound to text on this PC: a small listening model in its own llama-server, on the processor only.

It loads when the key is held for the first time and unloads after a rest, so it takes no memory while nobody speaks.
It never touches the graphics card (the chat model, and games, need it). Sound and text are never written to a file.
"""
from __future__ import annotations

import base64
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from secretary.procutil import NO_WINDOW

MODEL_FILE = "Qwen3-ASR-0.6B-Cantonese-HK.Q4_K_M.gguf"
SOUND_FILE = "Qwen3-ASR-0.6B-Cantonese-HK.mmproj-Q8_0.gguf"
LOAD_S = 40.0


class EarError(RuntimeError):
    """The listening model could not be used."""


class EarUnclear(EarError):
    """Something was heard, but no sentence can be trusted."""


def goes_round(text: str) -> bool:
    """The same words again and again: what the model writes for noise, never what a person says."""
    said = re.sub(r"[\W_]+", "", text)
    return any(len(m[0]) >= 12 for m in re.finditer(r"(.{2,60}?)\1{3,}", said)) or re.search(r"(.{6,60}?)\1{2,}", said) is not None


def files(settings: Any) -> tuple[str, str, str] | None:
    """(llama-server, model, sound part), or None when something is missing."""
    from secretary.llm import server

    base = server._ai_dir(settings)
    exe = server._effective_path(settings, "llama_server_bin")
    if base is None or not exe or not Path(exe).is_file():
        return None
    if Path(exe).name.casefold() not in ("llama-server", "llama-server.exe"):
        return None
    model, sound = base / MODEL_FILE, base / SOUND_FILE
    return (exe, str(model), str(sound)) if model.is_file() and sound.is_file() else None


def command(exe: str, model: str, sound: str, port: int) -> list[str]:
    threads = str(max(2, min(4, (os.cpu_count() or 4) // 2)))
    return [exe, "-m", model, "--mmproj", sound, "--no-mmproj-offload", "--device", "none", "-ngl", "0",
            "--host", "127.0.0.1", "--port", str(port), "-c", "2048", "-np", "1", "-t", threads, "-tb", threads]


def clean(reply: str) -> str:
    """The model may begin with "language Cantonese<asr_text>"; only what was said is kept."""
    text = reply.split("<asr_text>")[-1]
    text = re.sub(r"^\s*language [A-Z][A-Za-z]+\s*$", "", text)  # silence
    text = re.sub(r"(?<!\w)['\"\u2018\u201c]|['\"\u2019\u201d](?!\w)|[\u300c\u300d]", "", text)  # nobody speaks a quotation mark; it cut a message short
    return " ".join(re.sub(r"<[|/a-z_]+>", "", text).split())[:1000]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _ends_with_us(proc: Any) -> Any:
    """Windows closes the listening model when this app goes away, also when the app is ended by force."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class _Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("flags", wintypes.DWORD), ("c", ctypes.c_size_t),
                    ("d", ctypes.c_size_t), ("e", wintypes.DWORD), ("f", ctypes.c_size_t), ("g", wintypes.DWORD),
                    ("h", wintypes.DWORD)]

    class _Limits(ctypes.Structure):
        _fields_ = [("basic", _Basic), ("io", ctypes.c_uint64 * 6), ("m", ctypes.c_size_t * 4)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype, k.CreateJobObjectW.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_wchar_p]
    k.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    job = k.CreateJobObjectW(None, None)
    if job:
        limits = _Limits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
        k.AssignProcessToJobObject(job, int(proc._handle))
    return job  # kept open for as long as the model runs


class Ear:
    def __init__(self, settings: Any, *, popen: Callable[..., Any] = subprocess.Popen,
                 client: Callable[[], httpx.Client] | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._settings, self._popen, self._clock = settings, popen, clock
        self._client = client or (lambda: httpx.Client(timeout=30.0, trust_env=False))
        self._lock = threading.Lock()
        self._proc: Any = None
        self._job: Any = None
        self._port = 0
        self._used = 0.0

    @property
    def loaded(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def warm(self) -> None:
        """Start loading while the owner is still speaking."""
        threading.Thread(target=self._try_load, name="voice-load", daemon=True).start()

    def _try_load(self) -> None:
        try:
            self._load()
        except EarError:
            pass  # hear() reports it

    def _load(self) -> None:
        with self._lock:
            self._used = self._clock()
            if self.loaded:
                return
            found = files(self._settings)
            if found is None:
                raise EarError("The listening part is not on this PC yet.")
            self._port = _free_port()
            try:
                self._proc = self._popen(command(*found, self._port), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, cwd=str(Path(found[0]).parent),
                                         env={**os.environ, "CUDA_VISIBLE_DEVICES": "-1"}, **NO_WINDOW)
            except OSError:
                self._proc = None
                raise EarError("The listening part did not start.") from None
            self._job = _ends_with_us(self._proc)
            end = self._clock() + LOAD_S
            with self._client() as http:
                while self._clock() < end and self.loaded:
                    try:
                        if http.get(f"http://127.0.0.1:{self._port}/health", timeout=1.0).status_code == 200:
                            return
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.1)
            self._end()
            raise EarError("The listening part did not start.")

    def hear(self, wav: bytes, names: tuple[str, ...] = ()) -> str:
        self._load()
        messages: list[dict[str, Any]] = [{"role": "system", "content": ", ".join(names)}] if names else []
        messages.append({"role": "user", "content": [{"type": "input_audio", "input_audio": {
            "data": base64.b64encode(wav).decode("ascii"), "format": "wav"}}]})
        try:
            with self._client() as http:
                r = http.post(f"http://127.0.0.1:{self._port}/v1/chat/completions",
                              json={"messages": messages, "temperature": 0, "max_tokens": 300, "cache_prompt": False})
                r.raise_for_status()
                choice = r.json()["choices"][0]
                text = str(choice["message"].get("content") or "")
        except (httpx.HTTPError, KeyError, IndexError, ValueError):
            raise EarError("The listening part did not answer.") from None
        self._used = self._clock()
        text = clean(text)
        if choice.get("finish_reason") == "length" or goes_round(text):
            raise EarUnclear("No clear sentence.")
        return text

    def rest(self, idle_s: float) -> None:
        """Unload after a while without use."""
        if self.loaded and self._clock() - self._used > idle_s and self._lock.acquire(blocking=False):
            try:
                self._end()
            finally:
                self._lock.release()

    def _end(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if self._job and sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._job))
        self._job = None

    def close(self) -> None:
        with self._lock:
            self._end()
