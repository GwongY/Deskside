"""Optional loopback-only local neural TTS backend (OpenAI-compatible `/v1/audio/speech`).

Designed for local Hong Kong Cantonese + English TTS servers running on 127.0.0.1 such as:
- `qwen3-tts.cpp` / `ggtts` serving `jmtl/hk-cantonese-cc0-qwen3-tts` or `koelony/Pica-Qwen3-TTS-1.7B-Cantonese-HK-Preview`
- `FunAudioLLM/Fun-CosyVoice3-0.5B-2512` local HTTP wrapper

Enforces strict loopback-only URLs (refuses non-127.0.0.1 / non-localhost targets), splits long CJK/Cantonese
replies into short <=35-character chunks to prevent Qwen3-TTS drift, and falls back automatically to `WinMouth`
whenever the local TTS server is offline or returns an error.
"""
from __future__ import annotations

import ctypes
import json
import queue
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from secretary.voice.service import Mouth

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;，,.\n])\s*")
MAX_ZH_CHUNK_CHARS = 35
MAX_EN_CHUNK_CHARS = 180


def is_loopback_tts_url(url: str) -> bool:
    """True only when `url` is http(s) pointing to 127.0.0.1, localhost, or ::1."""
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    return host in _LOOPBACK_HOSTS


def chunk_tts_text(text: str, *, zh: bool = False) -> list[str]:
    """Split text into short natural chunks (<=35 chars for Cantonese/CJK, <=180 chars for English)."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return []
    is_zh = zh or bool(_CJK_RE.search(cleaned))
    limit = MAX_ZH_CHUNK_CHARS if is_zh else MAX_EN_CHUNK_CHARS
    if len(cleaned) <= limit:
        return [cleaned]

    parts: list[str] = []
    for piece in _SENTENCE_SPLIT_RE.split(cleaned):
        piece = piece.strip()
        if not piece:
            continue
        while len(piece) > limit:
            cut = limit
            if not is_zh:
                sp = piece.rfind(" ", 0, limit)
                if sp >= limit // 2:
                    cut = sp
            parts.append(piece[:cut].strip())
            piece = piece[cut:].strip()
        if piece:
            if parts and len(parts[-1]) + len(piece) + (0 if is_zh else 1) <= limit:
                parts[-1] = f"{parts[-1]}{'' if is_zh else ' '}{piece}"
            else:
                parts.append(piece)
    return [p for p in parts if p]


def _win32_play_wav_sync(wav_bytes: bytes) -> bool:
    if sys.platform != "win32" or not wav_bytes:
        return False
    winmm = ctypes.WinDLL("winmm")
    winmm.PlaySoundW.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint]
    winmm.PlaySoundW.restype = ctypes.c_int
    snd_memory = 0x0004
    snd_sync = 0x0000
    snd_nodefault = 0x0002
    return bool(winmm.PlaySoundW(wav_bytes, None, snd_memory | snd_sync | snd_nodefault))


def _win32_stop_sound() -> None:
    if sys.platform != "win32":
        return
    try:
        winmm = ctypes.WinDLL("winmm")
        winmm.PlaySoundW(None, None, 0)
    except Exception:  # noqa: BLE001
        pass


class LocalHttpMouth:
    """Loopback-only local neural TTS mouth with automatic fallback to `fallback` (e.g. `WinMouth`)."""

    def __init__(
        self,
        base_url: str,
        *,
        model: str = "hk-cantonese-cc0-qwen3-tts",
        voice_zh: str = "cantonese",
        voice_en: str = "default",
        fallback: Mouth | None = None,
        timeout_s: float = 12.0,
        fetch_wav: Callable[[str, dict[str, Any], float], bytes] | None = None,
        play_wav: Callable[[bytes], bool] | None = None,
        stop_audio: Callable[[], None] | None = None,
    ) -> None:
        if not is_loopback_tts_url(base_url):
            raise ValueError(f"Local TTS URL must be loopback (127.0.0.1/localhost), got: {base_url!r}")
        trimmed = base_url.strip().rstrip("/")
        self._endpoint = trimmed if trimmed.endswith("/audio/speech") else f"{trimmed}/v1/audio/speech"
        self._model = (model or "hk-cantonese-cc0-qwen3-tts").strip()
        self._voice_zh = voice_zh
        self._voice_en = voice_en
        self._fallback = fallback
        self._timeout_s = float(timeout_s)
        self._fetch_wav = fetch_wav or self._default_fetch_wav
        self._play_wav = play_wav or _win32_play_wav_sync
        self._stop_audio = stop_audio or _win32_stop_sound

        self._orders: queue.Queue[tuple[str, bool] | None] = queue.Queue()
        self._speaking = threading.Event()
        self._cancel_gen = 0
        self._gen_lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="voice-local-tts", daemon=True)
        self._thread.start()

    @staticmethod
    def _default_fetch_wav(endpoint: str, payload: dict[str, Any], timeout_s: float) -> bytes:
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
                raise urllib.error.HTTPError(req.full_url, code, "redirects refused for local TTS", headers, fp)

        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=data,
            headers={"Content-Type": "application/json", "Accept": "audio/wav"},
            method="POST",
        )
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(req, timeout=timeout_s) as resp:  # noqa: S310 - loopback validated in __init__, redirects refused
            if getattr(resp, "status", 200) != 200:
                return b""
            return resp.read()

    def busy(self) -> bool:
        fb_busy = bool(self._fallback and self._fallback.busy())
        return (self._speaking.is_set() and self._thread.is_alive()) or fb_busy

    def say(self, text: str, zh: bool) -> None:
        if not (text or "").strip():
            return
        with self._gen_lock:
            self._cancel_gen += 1
        self._stop_audio()
        if self._fallback:
            self._fallback.hush()
        self._speaking.set()
        self._orders.put((text, bool(zh)))

    def hush(self) -> None:
        with self._gen_lock:
            self._cancel_gen += 1
        self._stop_audio()
        if self._fallback:
            self._fallback.hush()
        self._speaking.clear()

    def close(self) -> None:
        self.hush()
        self._orders.put(None)
        self._thread.join(2)
        if self._fallback:
            self._fallback.close()

    def _run(self) -> None:
        while True:
            item = self._orders.get()
            if item is None:
                break
            text, zh = item
            with self._gen_lock:
                my_gen = self._cancel_gen
            chunks = chunk_tts_text(text, zh=zh)
            ok = True
            for chunk in chunks:
                with self._gen_lock:
                    if my_gen != self._cancel_gen:
                        ok = True
                        break
                payload = {
                    "model": self._model,
                    "input": chunk,
                    "voice": self._voice_zh if (zh or _CJK_RE.search(chunk)) else self._voice_en,
                    "response_format": "wav",
                }
                try:
                    wav = self._fetch_wav(self._endpoint, payload, self._timeout_s)
                    if not wav or not self._play_wav(wav):
                        ok = False
                        break
                except (urllib.error.URLError, OSError, ValueError, RuntimeError):
                    ok = False
                    break
            if not ok and self._fallback is not None:
                with self._gen_lock:
                    still_current = my_gen == self._cancel_gen
                if still_current:
                    self._fallback.say(text, zh)
            self._speaking.clear()
