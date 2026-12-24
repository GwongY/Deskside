"""Replace a name everywhere the chat service uses it (the service is split over several modules).

A test that replaced `connect_cdp` in one module only would let the others reach the owner's real Chrome.
"""
from __future__ import annotations

from secretary.chat import browser_steps, service, service_loop, service_portal, service_records, service_routing, service_targets

_MODULES = (service, browser_steps, service_loop, service_portal, service_records, service_routing, service_targets)


def patch_chat(monkeypatch, name: str, value) -> None:
    users = [m for m in _MODULES if hasattr(m, name)]
    assert users, f"no chat module uses {name}"
    for module in users:
        monkeypatch.setattr(module, name, value)
