"""Simpler dashboard for students (21 Dec): readable AI replies, basics-only Settings, advanced behind one button."""
from __future__ import annotations

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "secretary" / "dashboard" / "static" / "index.html"


def _js(html: str, start: str, end: str) -> str:
    return html.split(start, 1)[1].split(end, 1)[0]


def test_ai_replies_are_formatted_without_innerhtml():
    html = STATIC.read_text(encoding="utf-8")
    body = _js(html, "function richInline(", "function card(title)")
    # paragraphs, lists, bold and code are built from elements; the model's text never becomes HTML
    assert "innerHTML" not in body and "insertAdjacentHTML" not in body
    assert "createTextNode" in body and "el('li')" in body and "'strong'" in body
    assert "rich(tn, tn._raw)" in html  # every streamed delta is re-rendered through rich()
    assert "white-space: pre-wrap" not in html.split(".msg-bot, .chat-log > .card {", 1)[1].split("}", 1)[0]


def test_first_message_offers_tap_to_ask_examples():
    html = STATIC.read_text(encoding="utf-8")
    assert 'class="chip" data-ask="What\'s due this week?"' in html
    assert "closest('.chip[data-ask]')" in html


def test_settings_shows_basics_and_hides_the_rest_behind_advanced():
    html = STATIC.read_text(encoding="utf-8")
    basic = _js(html, "function loadSettings() {", "function loadAdvancedSettings(host)")
    for fn in ("loadAiHelper(host)", "loadSetupChecklist(host)", "loadMailAccount(host)", "'Moving background'"):
        assert fn in basic, fn
    for fn in ("loadModelServer(host)", "loadDiscordBot(host)", "loadSites(host)", "loadMyData(host)"):
        assert fn not in basic, fn
    adv = _js(html, "function loadAdvancedSettings(host) {", "/* ----")
    for fn in ("loadModelServer(host)", "loadDiscordBot(host)", "loadSites(host)", "loadMyData(host)", "settingsNav(host)"):
        assert fn in adv, fn
    assert "Show advanced settings" in basic and "aria-expanded" in basic
    # a jump to an advanced section opens Advanced first
    assert "openAdvancedSettings();" in _js(html, "function jumpToPendingSettingsSection()", "\n}\n")
    assert "jumpToPendingSettingsSection();" in _js(html, "function openSettingsSection(title)", "\n}\n")
