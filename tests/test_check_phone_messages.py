"""Offline tests for scripts/check_phone_messages.py (fake notifications only)."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _load_probe_module():
    spec = importlib.util.spec_from_file_location(
        "check_phone_messages", ROOT / "scripts" / "check_phone_messages.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _fake_notif(notif_id: int, app_name: str, app_id: str, lines: list[str]):
    elements = [SimpleNamespace(text=t) for t in lines]
    binding = SimpleNamespace(get_text_elements=lambda: elements)
    visual = SimpleNamespace(
        get_binding=lambda _name: binding,
        bindings=[binding],
    )
    app_info = SimpleNamespace(
        app_user_model_id=app_id,
        id=app_id,
        display_info=SimpleNamespace(display_name=app_name),
    )
    return SimpleNamespace(
        id=notif_id,
        app_info=app_info,
        notification=SimpleNamespace(visual=visual),
    )


def test_match_phrase_whole_cut_and_not_found():
    mod = _load_probe_module()
    phrase = "blue-mango-4729"
    assert mod.match_phrase(["Alice", "Meet me at blue-mango-4729 tomorrow"], phrase) == "whole"
    assert mod.match_phrase(["Alice", "Very long text ending with blue-mango-..."], phrase) == "cut"
    assert mod.match_phrase(["Alice", "Completely unrelated text"], phrase) == "not found"
    assert mod.match_phrase([], phrase) == "not found"


def test_format_summary_never_leaks_notification_text():
    mod = _load_probe_module()
    secret_sender = "SecretSenderName99"
    secret_body = "Private body with blue-mango-4729 and otp 991234"
    notif = _fake_notif(
        7,
        "WhatsApp",
        "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
        [secret_sender, secret_body],
    )
    rec = mod.summarize_notification(notif, "blue-mango-4729")
    line = mod.format_summary(rec, 12.4)

    assert rec.line_count == 2
    assert rec.line_lengths == (len(secret_sender), len(secret_body))
    assert rec.phrase_status == "whole"
    assert secret_sender not in line
    assert secret_body not in line
    assert "991234" not in line
    assert "blue-mango-4729" not in line
    assert "WhatsApp" in line
    assert "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App" in line


def test_poll_notifications_dedupes_and_stops_at_deadline():
    mod = _load_probe_module()
    now = [0.0]
    emitted: list[str] = []
    batch_seq = [
        [_fake_notif(1, "WhatsApp", "wa!App", ["Bob", "hi blue-mango-4729"])],
        [_fake_notif(1, "WhatsApp", "wa!App", ["Bob", "hi blue-mango-4729"])],
        [
            _fake_notif(1, "WhatsApp", "wa!App", ["Bob", "hi blue-mango-4729"]),
            _fake_notif(2, "Phone Link", "pl!App", ["SMS", "hello"]),
        ],
    ]
    calls = [0]

    async def fake_fetch():
        idx = min(calls[0], len(batch_seq) - 1)
        calls[0] += 1
        return batch_seq[idx]

    async def fake_sleep(dt: float):
        now[0] += dt

    records = asyncio.run(
        mod.poll_notifications(
            fake_fetch,
            "blue-mango-4729",
            duration_s=4.0,
            interval_s=2.0,
            monotonic=lambda: now[0],
            sleep=fake_sleep,
            emit=emitted.append,
        )
    )
    assert len(records) == 2
    assert len(emitted) == 2
    assert all("Bob" not in line and "hello" not in line for line in emitted)


def test_pyproject_lists_winrt_dependencies():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "winrt-Windows.UI.Notifications.Management" in text
    assert "winrt-Windows.UI.Notifications" in text
    assert "winrt-Windows.ApplicationModel" in text
