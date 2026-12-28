"""One button that sets up the AI on this PC: download, check, unpack, save the settings, start.

Only the owner's press starts a download. Every file is pinned here (address, exact size, SHA-256), comes from its
publisher (the model from Hugging Face, llama-server from its GitHub releases) and is used only when its SHA-256
matches. A download that stops keeps what it has (`*.part`) and goes on from there. Nothing about the owner is sent:
these are plain GET requests for public files.
"""
from __future__ import annotations

import hashlib
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import httpx

from secretary.llm import on_demand, server
from secretary.procutil import NO_WINDOW
from secretary.safety import egress
from secretary.voice import ear

BUILD = "b13435"
_GH = f"https://github.com/ggml-org/llama.cpp/releases/download/{BUILD}/"
_HF = "https://huggingface.co/"
# The two publishers and the storage hosts they redirect to. Anything else is refused.
ALLOWED_HOSTS = ("huggingface.co", "hf.co", "github.com", "githubusercontent.com")
CHUNK = 1 << 20
TRIES = 6
SPARE_BYTES = 2_000_000_000  # left free on the disk after everything is unpacked


@dataclass(frozen=True)
class Part:
    name: str
    title: str
    url: str
    size: int
    sha256: str
    unpacked: int = 0  # an archive's size once unpacked (0 = used as it is)


MODEL = Part("Nanbeige4.3-3B-Q4_K_M.gguf", "the AI model",
             _HF + "Nanbeige/Nanbeige4.3-3B-GGUF/resolve/fe50591c889c2beeb957f0bc39a9bec23783846f/"
             "Nanbeige4.3-3B-Q4_K_M.gguf", 2_793_675_360,
             "13e6af49c47760a4f05cb438ca6d0828ff351f937e9f3fd78ae87a54b23c67d8")
# Makes the model write faster (server.draft_file finds it by its name). Without it everything still works.
DRAFT = Part("Nanbeige4.3-3B-Dflash2-Q4_K_M.gguf", "the speed-up file",
             _HF + "Nanbeige/Nanbeige4.3-3B-Dflash2-GGUF/resolve/45d094369a6b9a069431a3b2dd83dcb8bd4d32fc/"
             "Nanbeige4.3-3B-Dflash2-Q4_K_M.gguf", 513_918_176,
             "f6973fb3f00262bf5af11c53a8883038ceecdef25dcd275970edb272fdd00b85")
ENGINE_CUDA = (
    Part(f"llama-{BUILD}-bin-win-cuda-13.5-x64.zip", "the AI engine", _GH + f"llama-{BUILD}-bin-win-cuda-13.5-x64.zip",
         230_106_910, "87fbc108d57e6aad439463efa6d1753702eae45fecbca133616247e5b6737dde", 700_000_000),
    Part("cudart-llama-bin-win-cuda-13.5-x64.zip", "the NVIDIA files", _GH + "cudart-llama-bin-win-cuda-13.5-x64.zip",
         426_314_199, "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba", 800_000_000))
ENGINE_VULKAN = (
    Part(f"llama-{BUILD}-bin-win-vulkan-x64.zip", "the AI engine", _GH + f"llama-{BUILD}-bin-win-vulkan-x64.zip",
         30_929_806, "3944d9c22ea564b768eff65086dd701686912b9d4c4f88306dff6fe9c35fffc4", 150_000_000),)
ENGINE_METAL = (
    Part(f"llama-{BUILD}-bin-macos-arm64.tar.gz", "the AI engine", _GH + f"llama-{BUILD}-bin-macos-arm64.tar.gz",
         17_775_148, "b8fc9481304339d3cc5f65765c15a586ac23685a889e7f1c0d72a2e3218240b4", 100_000_000),)
VISION = (
    Part("Fara1.5-4B-Q4_K_M.gguf", "the screen-reading model",
         _HF + "bartowski/Fara1.5-4B-GGUF/resolve/b97f335231e01efbbad37bb89b5310340fc10735/Fara1.5-4B-Q4_K_M.gguf",
         2_884_850_784, "aedd3e6ed7071eb0941a9d86de0f35c16f76eedb9e15dbefa2b4a4e5e7838e51"),
    Part("mmproj-Fara1.5-4B-f16.gguf", "its image encoder",
         _HF + "bartowski/Fara1.5-4B-GGUF/resolve/b97f335231e01efbbad37bb89b5310340fc10735/mmproj-Fara1.5-4B-f16.gguf",
         672_423_584, "373320845fb5539dd55a66d3faafcd8f123e83a7318334d557a04d604f5ef84d"))

# Turns speech into text for hold-to-talk (secretary/voice/ear.py finds the two files by name). Apache 2.0.
_ASR = _HF + "koelony/Qwen3-ASR-0.6B-Cantonese-HK-GGUF/resolve/d682790b3c62852d7131597a311c7aa4409366b5/"
VOICE = (
    Part(ear.MODEL_FILE, "the listening part", _ASR + ear.MODEL_FILE, 396_700_672,
         "05ec6b785cd59b7e57ace187b4377d82fa6df389b918a89a4e3ecbf9d73afe56"),
    Part(ear.SOUND_FILE, "its sound file", _ASR + ear.SOUND_FILE, 214_392_416,
         "e9140ebcb5b9f5c666e01884da51914bc9e204c1c268c142868ebd859eb6448f"))


class SetupError(RuntimeError):
    """A plain sentence for the page."""


class _Paused(Exception):
    pass


def ai_dir(settings: Any) -> Path:
    return Path(settings.db_path).resolve().parent / "ai"


def cuda_major(run: Callable[..., Any] = subprocess.run) -> int:
    """The newest CUDA version the installed NVIDIA driver supports (0 = no NVIDIA card or driver)."""
    try:
        out = run(["nvidia-smi"], capture_output=True, text=True, timeout=10, **NO_WINDOW).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return 0
    m = re.search(r"CUDA (?:UMD )?Version:\s*(\d+)", out)
    return int(m.group(1)) if m else 0


def this_system() -> str:
    """windows, mac (Apple silicon), or "" where the one-button setup has no engine to offer."""
    if sys.platform == "win32":
        return "windows"
    return "mac" if sys.platform == "darwin" and platform.machine() == "arm64" else ""


def engine_parts(major: int, system: str = "windows") -> tuple[str, tuple[Part, ...]]:
    """A Mac gets the Metal engine. On Windows, NVIDIA with a current driver gets the CUDA engine; every other PC the Vulkan one, which also runs on the
    processor when there is no graphics card it can use."""
    if system == "mac":
        return "metal", ENGINE_METAL
    return ("cuda", ENGINE_CUDA) if major == 13 else ("vulkan", ENGINE_VULKAN)


def _allowed(url: str) -> bool:
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    return u.scheme == "https" and any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)


def _sha256(path: Path, stop: Callable[[], bool]) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(CHUNK * 4):
            if stop():
                raise _Paused
            h.update(block)
    return h.hexdigest()


def _unpack(archive: Path, target: Path) -> None:
    """Programs, libraries and licences only, by bare file name, so nothing can land outside `target`."""
    target.mkdir(parents=True, exist_ok=True)
    if archive.name.removesuffix(".part").endswith(".tar.gz"):
        with tarfile.open(archive, "r:gz") as t:
            for m in t.getmembers():
                name = PurePosixPath(m.name).name
                if not (m.isfile() or m.issym() or m.islnk()) or not name:
                    continue
                if not (name in ("llama-server", "default.metallib") or name.endswith(".dylib")
                        or name.upper().startswith("LICENSE")):
                    continue
                src = t.extractfile(m)  # a link gives the file it points to, and only one inside this archive
                if src is None:
                    continue
                (target / name).unlink(missing_ok=True)
                with src, open(target / name, "wb") as dst:
                    shutil.copyfileobj(src, dst, CHUNK)
                (target / name).chmod(0o755)
        return
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            name = PurePosixPath(info.filename.replace("\\", "/")).name
            if info.is_dir() or not name or ":" in name:
                continue
            if not (name.lower().endswith((".exe", ".dll")) or name.upper().startswith("LICENSE")):
                continue
            with z.open(info) as src, open(target / name, "wb") as dst:
                shutil.copyfileobj(src, dst, CHUNK)


class AiSetup:
    """One per dashboard. `status()` is what the page shows; `start()` runs in a thread and `pause()` stops it."""

    def __init__(self, settings: Any, *, save: Callable[[dict[str, str]], None],
                 client: Callable[[], httpx.Client] | None = None, cuda: Callable[[], int] = cuda_major,
                 launch: Callable[..., bool] = on_demand.start, sleep: Callable[[float], None] = time.sleep,
                 system: str | None = None, free: Callable[[Path], int] | None = None) -> None:
        self.settings, self._save, self._cuda, self._launch, self._sleep = settings, save, cuda, launch, sleep
        self._client = client or (lambda: httpx.Client(timeout=httpx.Timeout(30.0), follow_redirects=False))
        self._system = this_system() if system is None else system
        self._free = free or (lambda p: shutil.disk_usage(p).free)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._major: int | None = None
        self._what, self._phase, self._error, self._now = "main", "", "", ""

    # ---- what to get

    def _engine(self) -> tuple[str, tuple[Part, ...]]:
        if self._major is None:
            self._major = self._cuda() if self._system == "windows" else 0
        return engine_parts(self._major, self._system)

    def _parts(self, what: str) -> tuple[Part, ...]:
        return {"vision": VISION, "speed": (DRAFT,), "voice": VOICE}.get(what) or (*self._engine()[1], MODEL, DRAFT)

    def _engine_dir(self) -> Path:
        return ai_dir(self.settings) / f"llama-{BUILD}-{self._engine()[0]}"

    def _have(self, part: Part) -> int:
        """Bytes of this part already on the disk (its full size once it has been checked)."""
        base = ai_dir(self.settings)
        if part.unpacked:
            if (self._engine_dir() / (part.name + ".ok")).is_file():
                return part.size
        elif (base / part.name).is_file() and (base / part.name).stat().st_size == part.size:
            return part.size
        try:
            return min((base / (part.name + ".part")).stat().st_size, part.size)
        except OSError:
            return 0

    def installed(self, what: str = "main") -> bool:
        if what == "speed":  # nothing to offer when the model in use is not the one the file was made for
            model = Path(server._effective_path(self.settings, "llm_model_file") or "-").name
            return bool(server.draft_file(self.settings)) or model != MODEL.name
        if what == "voice":
            return ear.files(self.settings) is not None
        need = server.vision_missing(self.settings) if what == "vision" else server.missing(self.settings, experts=False)
        return not need

    # ---- the page

    def status(self, what: str = "main") -> dict[str, Any]:
        running = bool(self._thread and self._thread.is_alive())
        mine = self._what == what
        parts = self._parts(what)
        total, done = sum(p.size for p in parts), sum(self._have(p) for p in parts)
        out = {"what": what, "installed": self.installed(what), "supported": bool(self._system),
               "running": running and mine, "busy": running and not mine,
               "phase": self._phase if running and mine else "", "error": self._error if mine and not running else "",
               "now": self._now if running and mine else "", "done_bytes": done, "total_bytes": total,
               "engine": self._engine()[0]}
        out["can_resume"] = not running and not out["installed"] and 0 < done
        return out

    def start(self, what: str = "main") -> None:
        if what not in ("main", "vision", "speed", "voice"):
            raise SetupError("Unknown download.")
        if not self._system:
            raise SetupError("The one-button setup works on Windows and on Macs with an Apple chip.")
        if getattr(self.settings, "offline_mode", False):
            raise SetupError("Offline mode is on, so nothing can be downloaded. Turn it off first.")
        if what != "main" and not self.installed("main"):
            raise SetupError("Set up the AI first.")
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise SetupError("A download is already running.")
            parts = self._parts(what)
            base = ai_dir(self.settings)
            base.mkdir(parents=True, exist_ok=True)
            need = sum(p.size - self._have(p) + (p.unpacked if self._have(p) < p.size else 0) for p in parts)
            if self._free(base) < need + SPARE_BYTES:
                raise SetupError(f"Not enough space: this needs about {(need + SPARE_BYTES) / 1e9:.1f} GB free on the disk.")
            self._stop.clear()
            self._what, self._error, self._phase = what, "", "downloading"
            self._thread = threading.Thread(target=self._run, args=(what, parts), name="ai-setup", daemon=True)
            self._thread.start()

    def pause(self) -> None:
        self._stop.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    # ---- the work

    def _run(self, what: str, parts: tuple[Part, ...]) -> None:
        try:
            for part in parts:
                self._get(part)
            base = ai_dir(self.settings)
            if what in ("speed", "voice"):
                return  # found by name the next time they are needed
            if what == "vision":
                self._save({"vision_model_file": str(base / VISION[0].name), "vision_mmproj_file": str(base / VISION[1].name)})
                return
            exe = self._engine_dir() / ("llama-server" if self._system == "mac" else "llama-server.exe")
            if not exe.is_file():
                raise SetupError("The AI engine did not unpack correctly. Press the button to try again.")
            self._phase = "starting"
            self._save({"llama_server_bin": str(exe), "llm_model_file": str(base / MODEL.name)})
            on_demand.set_owner_off(self.settings, False)
            if not self._launch(self.settings):
                raise SetupError("Everything is downloaded, but the AI did not start. Restart the computer, then press Turn on in Settings.")
        except _Paused:
            pass
        except SetupError as exc:
            self._error = str(exc)
        except OSError:
            self._error = "The files could not be saved. Check the free space on the disk, then try again."
        except Exception as exc:  # noqa: BLE001 - the page must never be left waiting
            self._error = f"The setup stopped ({type(exc).__name__}). Press the button to go on from here."
        finally:
            self._phase = ""

    def _get(self, part: Part) -> None:
        if self._have(part) == part.size and not (ai_dir(self.settings) / (part.name + ".part")).exists():
            return
        base = ai_dir(self.settings)
        partial = base / (part.name + ".part")
        self._now = part.title
        self._phase = "downloading"
        fails = 0
        while not partial.exists() or partial.stat().st_size < part.size:
            before = partial.stat().st_size if partial.exists() else 0
            try:
                self._fetch(part, partial)
            except (httpx.TransportError, PermissionError):  # PermissionError: the network guard's own refusal
                if partial.exists() and partial.stat().st_size > before:
                    fails = 0  # it is moving: a weak connection may break many times
                fails += 1
                if fails >= TRIES:
                    raise SetupError("The connection keeps failing. What is downloaded is kept: check the internet, "
                                     "then press the button to go on.") from None
                for _ in range(2 ** fails):
                    if self._stop.is_set():
                        raise _Paused from None
                    self._sleep(0.5)
        self._phase = "checking"
        if partial.stat().st_size != part.size or _sha256(partial, self._stop.is_set) != part.sha256:
            partial.unlink(missing_ok=True)
            raise SetupError("A downloaded file was damaged, so I removed it. Press the button to get it again.")
        if part.unpacked:
            self._phase = "unpacking"
            _unpack(partial, self._engine_dir())
            (self._engine_dir() / (part.name + ".ok")).write_text(part.sha256, encoding="ascii")
            partial.unlink(missing_ok=True)
        else:
            partial.replace(base / part.name)

    def _fetch(self, part: Part, partial: Path) -> None:
        have = partial.stat().st_size if partial.exists() else 0
        url = part.url
        with self._client() as client:
            for _hop in range(6):
                if not _allowed(url):
                    raise SetupError("The download was sent to an unknown address, so I stopped it.")
                egress.expect_host(urlsplit(url).hostname or "", minutes=5, category=egress.AI_DOWNLOAD)
                headers = {"Range": f"bytes={have}-"} if have else {}
                with client.stream("GET", url, headers=headers) as r:
                    if r.status_code in (301, 302, 303, 307, 308):
                        url = urljoin(url, r.headers.get("location", ""))
                        continue
                    if r.status_code == 200:
                        have = 0  # the server sent the whole file again
                    elif r.status_code >= 500 or r.status_code == 429:
                        raise httpx.ReadError(f"HTTP {r.status_code}")
                    elif r.status_code != 206:
                        raise SetupError(f"The download site refused the file (HTTP {r.status_code}). Try again later.")
                    with open(partial, "ab" if have else "wb") as f:
                        for block in r.iter_raw(CHUNK):
                            have += len(block)
                            if have > part.size:
                                f.close()
                                partial.unlink(missing_ok=True)
                                raise SetupError("The download is not the file I expected, so I removed it.")
                            f.write(block)
                            if self._stop.is_set():
                                raise _Paused
                    if have < part.size:
                        raise httpx.ReadError("the connection closed early")
                    return
        raise SetupError("The download was redirected too many times. Try again later.")


def save_paths(db_path: Path, settings: Any) -> Callable[[dict[str, str]], None]:
    """Saves the paths like a change made in Settings (audited, on top of .env, used at once)."""
    def save(values: dict[str, str]) -> None:
        from secretary import settings_edit
        from secretary.store.db import connect

        conn = connect(db_path)
        try:
            settings_edit.save_installed_files(conn, settings, values, now=datetime.now(timezone.utc))
        finally:
            conn.close()
    return save
