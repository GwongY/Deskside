"""Offline tests for the screen-reading helper (loopback guard, server command)."""
from __future__ import annotations

import pytest

from secretary.collectors.portal.vision_cua import (
    _loopback_url,
    fara_server_command,
)


def test_loopback_guard_rejects_remote_urls():
    assert _loopback_url("http://127.0.0.1:8092/v1/") == "http://127.0.0.1:8092/v1"
    assert _loopback_url("http://localhost:8092/v1") == "http://localhost:8092/v1"
    with pytest.raises(ValueError):
        _loopback_url("https://api.openai.com/v1")


def test_fara_server_command_includes_mmproj():
    cmd = fara_server_command(port=8095)
    assert "--mmproj" in cmd and "8095" in cmd and "127.0.0.1" in cmd
