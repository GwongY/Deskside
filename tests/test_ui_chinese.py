"""Offline checks for the English / Traditional Chinese (HK) dashboard UI."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from secretary.config import Settings
from secretary.dashboard.app import create_dashboard_app
from secretary.dashboard.page import page_html


def test_dashboard_includes_chinese_ui_in_settings_and_welcome(tmp_path: Path) -> None:
    html = page_html()
    assert html is not None
    # Language switch should live in Settings and the first-start welcome step, not the sidebar
    assert 'id="lang-btn"' not in html
    assert "langWrap.id = 'guide-lang'" in html
    assert "choiceRow(s, 'lang', 'Language'" in html
    assert "var ZH_UI = {" in html
    assert "function setUiLang(" in html
    assert "'繁體中文'" in html
    assert "'是否詐騙？'" in html
    assert "'不再錯過任何重要期限'" in html

    # Check bundled JS syntax with node --check when available
    node = shutil.which("node")
    if node:
        js = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        js_file = tmp_path / "bundle.js"
        js_file.write_text(js, encoding="utf-8")
        proc = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr


def test_dashboard_root_serves_chinese_ui(tmp_path: Path) -> None:
    db_path = tmp_path / "ui_zh.db"
    settings = Settings(_env_file=None, db_path=db_path)
    client = TestClient(create_dashboard_app(db_path, settings=settings))
    r = client.get("/")
    assert r.status_code == 200
    assert 'id="lang-btn"' not in r.text
    assert "guide-lang" in r.text
    assert "guide-study-tools" in r.text
    assert "繁體中文" in r.text


def test_about_you_independent_study_tools_toggle(tmp_path: Path) -> None:
    db_path = tmp_path / "study_toggle.db"
    settings = Settings(_env_file=None, db_path=db_path)
    client = TestClient(create_dashboard_app(db_path, settings=settings))
    hdr = {"X-Secretary-Request": "1"}

    r1 = client.post("/api/about-you", json={"user_kind": "working"}, headers=hdr)
    assert r1.status_code == 200
    assert r1.json()["user_kind"] == "working"
    assert r1.json()["show_study_tools"] is False

    r2 = client.post("/api/about-you", json={"show_study_tools": True}, headers=hdr)
    assert r2.status_code == 200
    assert r2.json()["user_kind"] == "working"
    assert r2.json()["show_study_tools"] is True

    r3 = client.get("/api/about-you")
    assert r3.status_code == 200
    assert r3.json() == {"user_kind": "working", "show_study_tools": True}
