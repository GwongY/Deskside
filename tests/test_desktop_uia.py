"""Tests for Layer 3 desktop UI Automation + MSAA policy, background-first input, PNG encoder, and settings_edit."""
from __future__ import annotations

from pathlib import Path

import pytest

from secretary import settings_edit
from secretary.collectors.desktop import (
    BackgroundInputRefusedError,
    DesktopRefusedError,
    DesktopUnavailableError,
    MockDesktopBackend,
    SafeDesktopSurface,
    StaleDesktopSnapshotError,
    Win32DesktopBackend,
    classify_desktop_control,
    classify_shortcut,
    is_explorer_path_allowed,
    is_process_allowed,
    parse_allowed_apps,
)
from secretary.collectors.desktop.win_uia import _rgba_to_png
from secretary.config import Settings
from secretary.safety import outbound_preview


def test_process_allowlist_denies_settings_terminals_and_unlisted():
    for exe in ("systemsettings.exe", "regedit.exe", "cmd.exe", "powershell.exe", "windowsterminal.exe", "msiexec.exe", "taskmgr.exe"):
        ok, _app, _reason = is_process_allowed(exe)
        assert not ok, f"{exe} must be blocked"
    # Edge allowed ONLY for .pdf titles
    assert is_process_allowed("msedge.exe", title="slides.pdf - Microsoft Edge")[0] is True
    assert is_process_allowed("msedge.exe", title="My Bank - Microsoft Edge")[0] is False
    # Explorer, Outlook, PDF, Word allowed
    assert is_process_allowed("explorer.exe", title="notes")[0] is True
    assert is_process_allowed("outlook.exe", title="Inbox - Outlook")[0] is True
    assert is_process_allowed("winword.exe", title="form.docx - Word")[0] is True


def test_explorer_scoped_to_notes_dir(tmp_path: Path):
    notes = tmp_path / "notes"
    sub = notes / "COMP1011"
    sub.mkdir(parents=True)
    assert is_explorer_path_allowed(str(notes), notes)[0] is True
    assert is_explorer_path_allowed(str(sub), notes)[0] is True
    assert is_explorer_path_allowed(str(tmp_path), notes)[0] is False
    assert is_explorer_path_allowed(str(notes), None)[0] is False


def test_control_classification_password_outlook_readonly_and_shortcuts():
    # Password marked by OS accessibility tree is always T3
    assert classify_desktop_control(app_id="word", control_type="edit", label="Field 1", is_password=True)[0] == "T3"
    # Outlook is strictly read-only
    for lbl in ("Send", "Reply", "Forward", "Delete", "New email", "Archive"):
        assert classify_desktop_control(app_id="outlook", control_type="button", label=lbl)[0] == "T3"
    assert classify_desktop_control(app_id="outlook", control_type="listitem", label="Inbox")[0] == "T0"
    assert classify_shortcut("Ctrl+Enter", app_id="outlook")[0] == "T3"
    assert classify_shortcut("Ctrl+Enter", app_id="word")[0] == "T2"
    assert classify_shortcut("Alt+S")[0] == "T2"
    assert classify_shortcut("PageDown")[0] == "T0"
    # Explorer blocks executables and Delete
    assert classify_desktop_control(app_id="explorer", control_type="listitem", label="setup.exe")[0] == "T3"
    assert classify_desktop_control(app_id="explorer", control_type="listitem", label="notes.pdf")[0] == "T0"


def test_background_input_keeps_focus_and_cursor_untouched_and_msaa_works(tmp_path: Path):
    notes = tmp_path / "notes"
    notes.mkdir()
    mock = MockDesktopBackend(notes_dir=notes, include_outside_explorer=True, include_settings=True)
    surf = SafeDesktopSurface(mock, allowed_apps="explorer,outlook,pdf,word", notes_dir=notes)

    # Outside Explorer & Settings are excluded from allowed windows and refused directly
    ids = {w["window_id"] for w in surf.list_allowed_windows()}
    assert "win_explorer" in ids and "win_outlook" in ids and "win_pdf" in ids and "win_legacy_pdf" in ids
    assert "win_explorer_outside" not in ids and "win_settings" not in ids
    with pytest.raises(DesktopRefusedError):
        surf.observe("win_settings")
    with pytest.raises(DesktopRefusedError):
        surf.observe("win_explorer_outside")

    # MSAA legacy PDF fallback works seamlessly
    legacy = surf.observe("win_legacy_pdf")
    assert legacy.source_backend == "msaa" and "Lab safety quiz" in legacy.text

    # Background click on PDF Next Page does NOT disturb foreground window or cursor
    obs = surf.observe("win_pdf")
    res = surf.click(obs.window_id, 2, expected_hash=obs.snapshot_hash)
    assert res.changed and not res.used_foreground and not res.focus_disturbed and not res.cursor_moved
    assert surf.focus_disturbances == 0 and surf.cursor_disturbances == 0
    assert mock.foreground_window == "win_user_editor" and mock.cursor_pos == (420, 310)

    # Stale hash rejected
    with pytest.raises(StaleDesktopSnapshotError):
        surf.click(obs.window_id, 2, expected_hash=obs.snapshot_hash)


def test_refuses_silent_foreground_fallback_until_explicitly_approved(tmp_path: Path):
    notes = tmp_path / "notes"
    notes.mkdir()
    mock = MockDesktopBackend(notes_dir=notes, stubborn_word=True)
    surf = SafeDesktopSurface(mock, allowed_apps="word", notes_dir=notes)
    obs = surf.observe("win_word")
    with pytest.raises(BackgroundInputRefusedError):
        surf.fill(obs.window_id, 3, "91234567", expected_hash=obs.snapshot_hash, approved=True, allow_foreground=False)
    assert mock.foreground_calls == []
    # Explicit approval with allow_foreground=True proceeds
    res = surf.fill(obs.window_id, 3, "91234567", expected_hash=obs.snapshot_hash, approved=True, allow_foreground=True)
    assert res.used_foreground is True and len(mock.foreground_calls) == 1


def test_png_encoder_and_non_win32_guard_and_settings_and_preview():
    # Pure-Python 2x1 BGRA -> PNG encoder works cross-platform
    png = _rgba_to_png(2, 1, bytes([0, 0, 255, 255, 0, 255, 0, 255]))
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and b"IHDR" in png and b"IEND" in png

    import sys

    if sys.platform != "win32":
        with pytest.raises(DesktopUnavailableError):
            Win32DesktopBackend()

    # parse_allowed_apps & settings_edit reject dangerous apps
    assert parse_allowed_apps("explorer, pdf") == ("explorer", "pdf")
    assert parse_allowed_apps("off") == ()
    with pytest.raises(ValueError):
        parse_allowed_apps("settings")
    spec = settings_edit.find_spec("desktop_allowed_apps")
    assert spec is not None and spec.safety is True
    with pytest.raises(settings_edit.SettingEditError):
        spec.parse("explorer,powershell")

    # Outbound preview: browser leaves device, desktop stays on PC
    s = Settings(_env_file=None, data_label="simulated")
    pv_desk = outbound_preview.preview("agent_loop_step", {"tool": "click", "target": "pdf", "args_display": {"target": "desktop"}}, s)
    assert pv_desk["leaves_device"] is False and "Stays on this PC" in pv_desk["destination"]
    pv_br = outbound_preview.preview("agent_loop_step", {"tool": "click", "target": "Canvas", "args_display": {"target": "browser"}}, s)
    assert pv_br["leaves_device"] is True


def test_win_uia_vtable_constants_and_control_types():
    from secretary.collectors.desktop import win_uia

    assert win_uia._VTBL_UIA_ELEM_FROM_HANDLE == 6
    assert win_uia._VTBL_UIA_ELEM_FROM_POINT == 7
    assert win_uia._VTBL_UIA_CONTROL_VIEW_WALKER == 14
    assert win_uia._VTBL_WALKER_FIRST_CHILD == 4
    assert win_uia._VTBL_WALKER_NEXT_SIBLING == 6
    assert win_uia._VTBL_ELEM_GET_PATTERN_AS == 14
    assert win_uia._VTBL_ELEM_CONTROL_TYPE == 21
    assert win_uia._VTBL_ELEM_NAME == 23
    assert win_uia._VTBL_ELEM_IS_ENABLED == 28
    assert win_uia._VTBL_ELEM_AUTOMATION_ID == 29
    assert win_uia._VTBL_ELEM_IS_PASSWORD == 35
    assert win_uia._VTBL_ELEM_BOUNDING_RECT == 43
    assert win_uia._UIA_TYPES[50028] == "datagrid"
    assert win_uia._UIA_TYPES[50029] == "dataitem"
    assert settings_edit._desktop_apps_loosens("explorer,pdf", "explorer,word") is True
    assert settings_edit._desktop_apps_loosens("explorer,pdf", "explorer") is False
    assert settings_edit._desktop_apps_loosens("explorer", "off") is False
    assert settings_edit._desktop_apps_loosens("off", "pdf") is True

