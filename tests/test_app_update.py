"""Offline tests for GitHub Releases app updates (no network calls)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from secretary import app_update
from secretary.app_update import AppUpdater, UpdateError, is_newer, parse_version
from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.safety import egress


def _release_payload(tag: str = "v0.2.0", asset_bytes: bytes = b"EXE-DATA", *, digest: str | None = None,
                     asset_url: str = "https://github.com/GwongY/campus-secretary-agent/releases/download/v0.2.0/Deskside-0.2.0-setup-x64.exe") -> dict:
    if digest is None:
        digest = "sha256:" + hashlib.sha256(asset_bytes).hexdigest()
    return {
        "tag_name": tag,
        "name": f"Deskside {tag}",
        "body": "Bug fixes and improvements.",
        "published_at": "2026-12-31T00:00:00Z",
        "html_url": f"https://github.com/GwongY/campus-secretary-agent/releases/tag/{tag}",
        "assets": [
            {
                "name": "Deskside-0.2.0-setup-x64.exe",
                "browser_download_url": asset_url,
                "size": len(asset_bytes),
                "digest": digest,
            },
            {
                "name": "Deskside-0.2.0-arm64.dmg",
                "browser_download_url": "https://github.com/GwongY/campus-secretary-agent/releases/download/v0.2.0/Deskside-0.2.0-arm64.dmg",
                "size": len(asset_bytes),
                "digest": digest,
            },
        ],
    }


def _mock_client(payload: dict, asset_bytes: bytes, *, redirect_to: str = "https://objects.githubusercontent.com/file.exe"):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.github.com":
            return httpx.Response(200, json=payload)
        if req.url.host == "github.com":
            return httpx.Response(302, headers={"location": redirect_to})
        return httpx.Response(200, stream=httpx.ByteStream(asset_bytes))

    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


def _settings(tmp_path: Path, *, offline: bool = False) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "data" / "s.db",
        finance_db_path=tmp_path / "data" / "f.db",
        offline_mode=offline,
    )


def test_version_comparison():
    assert parse_version("v0.2.0") == (0, 2, 0)
    assert is_newer("v0.2.0", "0.1.0") is True
    assert is_newer("0.1.0", "0.1.0") is False
    assert is_newer("0.0.9", "0.1.0") is False


def test_check_download_verify_and_open(tmp_path: Path):
    data = b"FAKE-INSTALLER-" * 50
    opened: list[Path] = []
    u = AppUpdater(
        _settings(tmp_path),
        client_factory=_mock_client(_release_payload(asset_bytes=data), data),
        system="win32",
        opener=opened.append,
        version_fn=lambda: "0.1.0",
    )
    st = u.check()
    assert st["checked"] is True
    assert st["update_available"] is True
    assert st["latest_version"] == "v0.2.0"
    assert st["asset_name"].endswith(".exe")

    u.start_download()
    u.join(10)
    st = u.status()
    assert st["error"] == ""
    assert st["downloaded"] is True
    assert st["sha256_verified"] is True
    assert st["done_bytes"] == len(data)

    res = u.open_installer()
    assert res["ok"] is True
    assert len(opened) == 1 and opened[0].read_bytes() == data


def test_tampered_checksum_is_rejected_and_removed(tmp_path: Path):
    data = b"GOOD-BYTES"
    bad_digest = "sha256:" + ("0" * 64)
    u = AppUpdater(
        _settings(tmp_path),
        client_factory=_mock_client(_release_payload(asset_bytes=data, digest=bad_digest), data),
        system="win32",
        version_fn=lambda: "0.1.0",
    )
    u.check()
    u.start_download()
    u.join(10)
    st = u.status()
    assert st["downloaded"] is False
    assert "checksum" in st["error"]
    assert not list(app_update.updates_dir(u.settings).glob("*.exe*"))


def test_unsafe_redirect_is_refused(tmp_path: Path):
    data = b"EXE"
    u = AppUpdater(
        _settings(tmp_path),
        client_factory=_mock_client(_release_payload(asset_bytes=data), data, redirect_to="https://evil.example/x.exe"),
        system="win32",
        version_fn=lambda: "0.1.0",
    )
    u.check()
    u.start_download()
    u.join(10)
    st = u.status()
    assert st["downloaded"] is False
    assert "outside GitHub" in st["error"]


def test_offline_mode_refuses_update_check(tmp_path: Path):
    u = AppUpdater(_settings(tmp_path, offline=True), version_fn=lambda: "0.1.0")
    assert u.status()["offline"] is True
    with pytest.raises(UpdateError, match="Offline mode"):
        u.check()


def test_egress_category_for_app_update():
    egress.expect_host("api.github.com", category=egress.APP_UPDATE)
    assert egress.classify("api.github.com", 443) == egress.APP_UPDATE


def test_dashboard_app_update_endpoints(tmp_path: Path):
    s = _settings(tmp_path, offline=True)
    c = TestClient(create_dashboard_app(s.db_path, settings=s))
    st = c.get("/api/app-update").json()
    assert st["repo"] == app_update.GITHUB_REPO
    assert st["offline"] is True
    assert c.post("/api/app-update/check", json={}).status_code == 409
