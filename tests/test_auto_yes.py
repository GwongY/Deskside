"""Basic steps run without a card while "Talk to the AI" is on; what reaches people, deletes or shares still asks."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from secretary.agent_loop import auto_yes
from secretary.agent_loop.schemas import ChooseArgs, ClickArgs, PressKeyArgs, TypeArgs


def _session(label, *, front_ok=True):
    obs = SimpleNamespace(controls=(SimpleNamespace(n=1, label=label),), front_ok=front_ok)
    return SimpleNamespace(last_desktop_obs=obs, last_browser_obs=obs)


def _click(label, request="do it", target="desktop", **kw):
    return auto_yes.basic_step(ClickArgs(target=target, n=1, snapshot_hash="h", **kw), _session(label), request)


@pytest.mark.parametrize("label", ["Save", "New note", "Play", "Rename", "儲存", "Turn on dark mode", "Export as PDF"])
def test_small_steps_run(label):
    assert _click(label)


@pytest.mark.parametrize("label", ["Send", "Delete note", "Share", "Upload file", "Invite people", "Book now", "Sign up", "Subscribe", "OK", "Yes",
                                   "Continue", "傳送", "刪除", "分享", "確認", "", "…", "Zxqv", "Save and send", "Post", "Start call", "Pay now"])
def test_what_matters_still_asks(label):
    assert not _click(label, request="tidy my notes")


def test_websites_are_stricter_and_the_owners_mouse_always_asks():
    assert _click("Save", target="browser") and not _click("Add", target="browser")
    assert not _click("Save", allow_foreground=True)
    for label, runs in (("Save", True), ("Send", False)):
        assert auto_yes.basic_step(ClickArgs(target="desktop", n=1, snapshot_hash="h", allow_foreground=True), _session(label), "x",
                                   cursor_ok=True) is runs


def test_typing_runs_but_vault_values_and_enter_ask():
    def typed(text):
        return auto_yes.basic_step(TypeArgs(target="desktop", n=1, text=text, snapshot_hash="h"), _session("Message"), "write hi")

    assert typed("hi") and not typed("vault:hkid")
    assert auto_yes.basic_step(PressKeyArgs(target="desktop", key="Ctrl+S", snapshot_hash="h"), _session("x"), "")
    assert not auto_yes.basic_step(PressKeyArgs(target="desktop", key="Enter", snapshot_hash="h"), _session("x"), "")
    assert not auto_yes.basic_step(ChooseArgs(target="desktop", n=1, option="Delete all", snapshot_hash="h"), _session("x"), "")


def test_changes_the_chat_makes():
    ok = [("pc_change", {"action": "rename"}), ("calendar_change", {"action": "add"}), ("export_calendar", {}),
          ("change_setting", {"setting_key": "desktop_allowed_apps", "old_value": "a", "new_value": "a,spotify"}),
          ("change_setting", {"setting_key": "desktop_control_enabled", "new_value": True})]
    asks = [("send_email", {}), ("pc_change", {"action": "close"}), ("calendar_change", {"action": "remove"}), ("fill_form", {}),
            ("change_setting", {"setting_key": "discord_detail", "new_value": "full"}), ("agent_loop_step", {}), ("forget_data", {}),
            ("change_setting", {"setting_key": "desktop_allowed_apps", "old_value": "a", "new_value": "spotify"})]
    assert all(auto_yes.basic_action(*x) for x in ok) and not any(auto_yes.basic_action(*x) for x in asks)


def test_only_with_the_switch_on_and_at_the_pc():
    on = SimpleNamespace(voice_enabled=True)
    assert auto_yes.is_on(on, "chat") and not auto_yes.is_on(on, "discord") and not auto_yes.is_on(SimpleNamespace(voice_enabled=False), "chat")


def test_the_app_a_request_is_for_is_found_wherever_it_stands(monkeypatch):
    from types import SimpleNamespace

    from secretary.chat import app_requests as ar
    from secretary.collectors.desktop import start_apps

    monkeypatch.setattr(ar, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(start_apps, "installed_apps", lambda: [(n, "x") for n in (
        "Gemini", "WhatsApp", "Spotify", "YouTube Music", "Calendar", "Mail", "Notion", "Windows PowerShell", "Google Chrome")])
    monkeypatch.setattr(start_apps, "open_windows", lambda: [("TeamChat.exe", "Team Chat")])
    s = SimpleNamespace(desktop_control_enabled=True, desktop_allowed_apps="word")
    for said, app in (("send hi to Gemini", "gemini"), ("Send hi to Gemini.", "gemini"), ("喺 WhatsApp 覆 Ben 話好", "whatsapp"),
                      ("play some jazz on YouTube Music", "youtube music"), ("In my team chat app, what did Ben write?", "team chat"),
                      ("write a note in Notion", "notion"), ("add lunch in the Calendar app", "calendar")):
        assert ar.how_to_allow(said, s, False, anywhere=True) == ("allow", f"word,{app}"), said
    for said in ("is this email from Spotify a scam?", "add lunch to my calendar", "unsubscribe from Notion", "reply to Spotify's email",
                 "run it in Windows PowerShell", "open the page in Google Chrome", "what is due this week", "check my mail"):
        got = ar.how_to_allow(said, s, False, anywhere=True)
        assert got is None or got[0] == "say", said
    assert ar.how_to_allow("send hi to Gemini", s, False) is None  # elsewhere only "open ..." is read
