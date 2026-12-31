"""Check for and download Deskside app updates from GitHub Releases.

Only the owner's button press calls GitHub. Requests are plain HTTPS GETs with no
user data, cookies, or tokens, checked against ALLOWED_HOSTS on every redirect.
Downloaded installers are stored under `<data>/updates/` and never executed
automatically — the owner presses Install update to open the installer.
"""
from __future__ import annotations

import hashlib
import os
import platform
import re
import subprocess
import sys
import threading
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import httpx

from secretary.procutil import NO_WINDOW
from secretary.safety import egress

GITHUB_REPO = "GwongY/campus-secretary-agent"
LATEST_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
ALLOWED_HOSTS = ("api.github.com", "github.com", "githubusercontent.com")
CHUNK = 1 << 18  # 256 KB
MAX_REDIRECTS = 5
MAX_ASSET_BYTES = 1_500_000_000  # 1.5 GB safety cap
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class UpdateError(RuntimeError):
    """A plain sentence shown in the dashboard."""


def current_version() -> str:
    """Read the app version from pyproject.toml or installed package metadata."""
    try:
        pyproj = Path(__file__).resolve().parent.parent / "pyproject.toml"
        if pyproj.is_file():
            data = tomllib.loads(pyproj.read_text(encoding="utf-8"))
            ver = str((data.get("project") or {}).get("version") or "").strip()
            if ver:
                return ver
    except Exception:
        pass
    try:
        from importlib.metadata import version

        return version("campus-secretary")
    except Exception:
        return "0.1.0"


def parse_version(raw: str) -> tuple[int, int, int] | None:
    m = _VERSION_RE.search(str(raw or ""))
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def is_newer(latest: str, current: str) -> bool:
    lv = parse_version(latest)
    cv = parse_version(current)
    if lv is not None and cv is not None:
        return lv > cv
    clean_l = str(latest or "").strip().lstrip("vV")
    clean_c = str(current or "").strip().lstrip("vV")
    return bool(clean_l and clean_l != clean_c)


def _allowed_url(url: str) -> bool:
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or not parts.hostname:
        return False
    host = parts.hostname.lower().rstrip(".")
    return any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)


def _safe_filename(name: str) -> str:
    base = Path(str(name or "")).name
    if not base or base in (".", "..") or not _SAFE_NAME_RE.match(base):
        raise UpdateError("The release file name looked unsafe, so it was skipped.")
    return base


def _expect_host(url: str) -> None:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host:
        egress.expect_host(host, category=egress.APP_UPDATE)


def _get_following_redirects(
    client: httpx.Client, url: str, *, stream: bool = False
) -> httpx.Response:
    cur = url
    for _ in range(MAX_REDIRECTS + 1):
        if not _allowed_url(cur):
            raise UpdateError("Refused an update address outside GitHub.")
        _expect_host(cur)
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "Deskside-Updater"}
        if stream:
            req = client.build_request("GET", cur, headers=headers)
            resp = client.send(req, stream=True, follow_redirects=False)
        else:
            resp = client.get(cur, headers=headers, follow_redirects=False)
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location") or ""
            if stream:
                resp.close()
            if not loc:
                raise UpdateError("GitHub sent an empty redirect.")
            cur = urljoin(cur, loc)
            continue
        return resp
    raise UpdateError("GitHub redirected too many times.")


def updates_dir(settings: Any) -> Path:
    return Path(settings.db_path).resolve().parent / "updates"


def _pick_asset(assets: list[dict[str, Any]], *, system: str = "", arch: str = "") -> dict[str, Any] | None:
    plat = system or sys.platform
    machine = (arch or platform.machine()).lower()
    if plat == "win32":
        exts = (".exe", ".msi")
    elif plat == "darwin":
        exts = (".dmg", ".app.tar.gz")
    else:
        return None
    candidates: list[tuple[int, dict[str, Any]]] = []
    for a in assets:
        name = str(a.get("name") or "")
        low = name.lower()
        if not any(low.endswith(ext) for ext in exts):
            continue
        score = 0
        if plat == "win32":
            if low.endswith(".exe"):
                score += 2
            if "setup" in low or "nsis" in low:
                score += 1
            if "x64" in low or "amd64" in low:
                score += 1
        elif plat == "darwin":
            if low.endswith(".dmg"):
                score += 2
            if machine in ("arm64", "aarch64") and ("arm64" in low or "aarch64" in low):
                score += 2
            elif machine in ("x86_64", "amd64") and ("x64" in low or "x86_64" in low):
                score += 2
        candidates.append((score, a))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return candidates[0][1]


def _extract_sha256(asset: dict[str, Any]) -> str:
    digest = str(asset.get("digest") or "").strip().lower()
    if digest.startswith("sha256:"):
        hex_part = digest[7:].strip()
        if len(hex_part) == 64 and all(c in "0123456789abcdef" for c in hex_part):
            return hex_part
    return ""


@dataclass
class ReleaseInfo:
    version: str
    name: str
    notes: str
    published_at: str
    html_url: str
    asset_name: str = ""
    asset_url: str = ""
    asset_size: int = 0
    asset_sha256: str = ""


class AppUpdater:
    """In-memory state for checking, downloading, and opening a GitHub release installer."""

    def __init__(
        self,
        settings: Any,
        *,
        client_factory: Callable[[], httpx.Client] | None = None,
        system: str = "",
        arch: str = "",
        opener: Callable[[Path], None] | None = None,
        version_fn: Callable[[], str] = current_version,
    ) -> None:
        self.settings = settings
        self._client_factory = client_factory or (lambda: httpx.Client(timeout=httpx.Timeout(20.0, read=120.0)))
        self._system = system
        self._arch = arch
        self._opener = opener
        self._version_fn = version_fn
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._latest: ReleaseInfo | None = None
        self._checked = False
        self._running = False
        self._phase = ""
        self._done_bytes = 0
        self._total_bytes = 0
        self._downloaded_name = ""
        self._sha256_verified = False
        self._error = ""

    def _check_online(self) -> None:
        if getattr(self.settings, "offline_mode", False):
            raise UpdateError("Offline mode is on. Turn it off to check for updates.")

    def status(self) -> dict[str, Any]:
        cur = self._version_fn()
        with self._lock:
            latest = self._latest
            has_update = bool(latest and is_newer(latest.version, cur))
            return {
                "current_version": cur,
                "repo": GITHUB_REPO,
                "releases_url": RELEASES_PAGE_URL,
                "offline": bool(getattr(self.settings, "offline_mode", False)),
                "checked": self._checked,
                "update_available": has_update,
                "latest_version": latest.version if latest else "",
                "release_name": latest.name if latest else "",
                "release_notes": latest.notes if latest else "",
                "published_at": latest.published_at if latest else "",
                "html_url": latest.html_url if latest else RELEASES_PAGE_URL,
                "asset_name": latest.asset_name if latest else "",
                "asset_size": latest.asset_size if latest else 0,
                "has_asset": bool(latest and latest.asset_url),
                "running": self._running,
                "phase": self._phase,
                "done_bytes": self._done_bytes,
                "total_bytes": self._total_bytes,
                "downloaded": bool(self._downloaded_name),
                "downloaded_name": self._downloaded_name,
                "sha256_verified": self._sha256_verified,
                "error": self._error,
            }

    def check(self) -> dict[str, Any]:
        self._check_online()
        with self._lock:
            self._error = ""
        try:
            with self._client_factory() as client:
                resp = _get_following_redirects(client, LATEST_API_URL)
                if resp.status_code == 404:
                    raise UpdateError("No published GitHub release was found yet.")
                if resp.status_code != 200:
                    raise UpdateError(f"GitHub answered HTTP {resp.status_code}. Try again later.")
                data = resp.json()
        except UpdateError as exc:
            with self._lock:
                self._error = str(exc)
            raise
        except httpx.HTTPError:
            msg = "Could not reach GitHub. Check your internet connection."
            with self._lock:
                self._error = msg
            raise UpdateError(msg) from None

        tag = str(data.get("tag_name") or "").strip()
        if not tag:
            raise UpdateError("GitHub release did not include a version tag.")
        assets = data.get("assets") if isinstance(data.get("assets"), list) else []
        picked = _pick_asset(assets, system=self._system, arch=self._arch)
        raw_url = str(data.get("html_url") or RELEASES_PAGE_URL)
        html_url = raw_url if _allowed_url(raw_url) else RELEASES_PAGE_URL
        body = str(data.get("body") or "").strip()
        if len(body) > 1200:
            body = body[:1200].rstrip() + "..."

        info = ReleaseInfo(
            version=tag,
            name=str(data.get("name") or tag).strip(),
            notes=body,
            published_at=str(data.get("published_at") or "").strip(),
            html_url=html_url,
        )
        if picked:
            asset_url = str(picked.get("browser_download_url") or "").strip()
            if _allowed_url(asset_url):
                info.asset_name = _safe_filename(str(picked.get("name") or ""))
                info.asset_url = asset_url
                info.asset_size = int(picked.get("size") or 0)
                info.asset_sha256 = _extract_sha256(picked)

        with self._lock:
            self._latest = info
            self._checked = True
            self._error = ""
            if info.asset_name and (updates_dir(self.settings) / info.asset_name).is_file():
                self._downloaded_name = info.asset_name
            else:
                self._downloaded_name = ""
                self._sha256_verified = False
        return self.status()

    def start_download(self) -> dict[str, Any]:
        self._check_online()
        with self._lock:
            if self._running:
                return self.status()
            latest = self._latest
            if not latest or not latest.asset_url or not latest.asset_name:
                raise UpdateError("Check for updates first to find a matching installer.")
            if latest.asset_size > MAX_ASSET_BYTES:
                raise UpdateError("The release file is larger than allowed.")
            self._running = True
            self._phase = "downloading"
            self._done_bytes = 0
            self._total_bytes = latest.asset_size
            self._downloaded_name = ""
            self._sha256_verified = False
            self._error = ""
            target = latest

        t = threading.Thread(target=self._run_download, args=(target,), daemon=True, name="app-update")
        with self._lock:
            self._thread = t
        t.start()
        return self.status()

    def join(self, timeout: float = 10.0) -> None:
        with self._lock:
            t = self._thread
        if t is not None:
            t.join(timeout)

    def _run_download(self, target: ReleaseInfo) -> None:
        folder = updates_dir(self.settings)
        folder.mkdir(parents=True, exist_ok=True)
        final_path = folder / target.asset_name
        part_path = folder / (target.asset_name + ".part")
        hasher = hashlib.sha256()
        done = 0
        try:
            with self._client_factory() as client:
                resp = _get_following_redirects(client, target.asset_url, stream=True)
                try:
                    if resp.status_code != 200:
                        raise UpdateError(f"Download failed (HTTP {resp.status_code}).")
                    total = int(resp.headers.get("content-length") or target.asset_size or 0)
                    if total > MAX_ASSET_BYTES:
                        raise UpdateError("The release file is larger than allowed.")
                    with self._lock:
                        self._total_bytes = total
                    with part_path.open("wb") as fh:
                        for chunk in resp.iter_bytes(CHUNK):
                            if not chunk:
                                continue
                            done += len(chunk)
                            if done > MAX_ASSET_BYTES:
                                raise UpdateError("The release file is larger than allowed.")
                            hasher.update(chunk)
                            fh.write(chunk)
                            with self._lock:
                                self._done_bytes = done
                finally:
                    resp.close()

            verified = False
            if target.asset_sha256:
                with self._lock:
                    self._phase = "checking"
                if hasher.hexdigest() != target.asset_sha256:
                    part_path.unlink(missing_ok=True)
                    raise UpdateError("The downloaded file looked damaged (checksum mismatch), so it was removed.")
                verified = True

            part_path.replace(final_path)
            with self._lock:
                self._phase = "done"
                self._downloaded_name = target.asset_name
                self._sha256_verified = verified
                self._running = False
        except UpdateError as exc:
            part_path.unlink(missing_ok=True)
            with self._lock:
                self._error = str(exc)
                self._running = False
                self._phase = ""
        except httpx.HTTPError:
            part_path.unlink(missing_ok=True)
            with self._lock:
                self._error = "The download stopped because the connection failed."
                self._running = False
                self._phase = ""
        except OSError:
            part_path.unlink(missing_ok=True)
            with self._lock:
                self._error = "Could not save the update file on this PC."
                self._running = False
                self._phase = ""

    def open_installer(self) -> dict[str, Any]:
        with self._lock:
            name = self._downloaded_name
        if not name:
            raise UpdateError("Download the update first.")
        path = (updates_dir(self.settings) / _safe_filename(name)).resolve()
        base = updates_dir(self.settings).resolve()
        if path.parent != base or not path.is_file():
            raise UpdateError("The downloaded update file could not be found.")
        if self._opener is not None:
            self._opener(path)
        elif sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)], **NO_WINDOW)
        else:
            raise UpdateError("Open the downloaded file manually to install it.")
        return {"ok": True, "message": "Installer opened. Follow the steps on screen to finish updating."}
