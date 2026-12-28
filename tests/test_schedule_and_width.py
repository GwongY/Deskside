"""Schedule shows one part at a time, Home is about today, opportunity links are safe to press, the page width is a setting. Offline."""
from __future__ import annotations

from datetime import timedelta

import pytest

from helpers import NOW
from secretary import settings_edit
from secretary.chat import settings_chat
from secretary.config import Settings
from secretary.dashboard import source_link
from secretary.dashboard.page import page_html
from secretary.domain import Opportunity
from secretary.store import repo
from secretary.store.db import connect
from test_trust_provenance import ORG_DUE, _client, add_item


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "t.db", data_label="simulated")


@pytest.fixture
def conn(settings):
    c = connect(settings.db_path)
    yield c
    c.close()


@pytest.fixture
def opened(monkeypatch):
    urls: list[str] = []
    monkeypatch.setattr(source_link, "open_in_browser", lambda url: urls.append(url) or True)
    return urls


def _mail(conn, **kw):
    return add_item(conn, kind="outlook", source="outlook:Careers <cc@example.edu>", due=ORG_DUE, quote="Apply by 5 Dec",
                    subject="Internship", ext="email_1", **kw)


def test_a_long_link_is_shown_as_the_website_name_and_opened_by_number(settings, conn, opened):
    item_id, _, _ = _mail(conn)
    url = "https://www.example.org/apply?token=" + "a1b2" * 60
    opp = repo.insert_opportunity(conn, Opportunity(name="Internship", official_url=url, item_id=item_id))
    conn.commit()
    card = _client(settings).get("/api/opportunities").json()["opportunities"][0]
    assert card["link_host"] == "example.org" and card["item_id"] == item_id and card["time_known"] is False
    assert _client(settings).post(f"/api/opportunities/{opp}/open", json={}).json()["ok"]
    assert opened == [url]
    assert _client(settings).post("/api/opportunities/999/open", json={}).status_code == 404


@pytest.mark.parametrize("url", [None, "javascript:alert(1)", "file:///c:/x", "http://127.0.0.1/x", "https://localhost/x",
                                 "https://a:b@example.org/", "https://polyu-edu.hk/apply", "not a link"])
def test_a_bad_address_is_never_pressable(settings, conn, opened, url):
    item_id, _, _ = _mail(conn)
    opp = repo.insert_opportunity(conn, Opportunity(name="Internship", official_url=url, item_id=item_id))
    conn.commit()
    assert _client(settings).get("/api/opportunities").json()["opportunities"][0]["link_host"] is None
    assert _client(settings).post(f"/api/opportunities/{opp}/open", json={}).status_code == 404 and not opened


def test_a_link_from_a_held_message_is_never_pressable(settings, conn, opened):
    item_id, _, _ = _mail(conn)
    opp = repo.insert_opportunity(conn, Opportunity(name="Internship", official_url="https://example.org/", item_id=item_id))
    conn.execute("UPDATE item SET suspicious = 1 WHERE id = ?", (item_id,))
    conn.commit()
    assert _client(settings).post(f"/api/opportunities/{opp}/open", json={}).status_code == 404 and not opened


def test_a_calendar_row_from_mail_says_where_it_is_from(settings, conn):
    item_id, _, _ = _mail(conn)
    conn.commit()
    start = (ORG_DUE - timedelta(days=1)).date().isoformat()
    d = _client(settings).get(f"/api/calendar/events?days=7&start={start}").json()
    row = next(e for e in d["events"] if e.get("item_id") == item_id)
    assert row["calendar"] == "" and row["source_label"] and d["not_for_you"] == []


def test_schedule_and_home_on_the_page():
    html = page_html()
    assert "Found in your mail and sites" not in html and "SCHED_TABS" in html and "cal-week" in html
    assert "<h2>Today</h2>" in html and "See the whole week" in html and 'id="wk-count"' not in html


def test_page_width_by_button_and_by_chat(settings, conn):
    client = _client(settings)
    assert client.get("/api/home").json()["page_width"] == "wide"
    assert client.put("/api/look", json={"width": "normal"}).json() == {"ok": True, "width": "normal"}
    assert client.put("/api/look", json={"width": "normal"}).status_code == 200
    assert client.get("/api/home").json()["page_width"] == "normal"
    assert client.put("/api/look", json={"width": "huge"}).status_code == 422
    planned = settings_edit.plan_change(conn, settings, "page width", "wide")
    assert planned.key == "page_width" and settings_chat.is_everyday(planned)
    settings_edit.apply_change(conn, settings, planned.arguments(), now=NOW)
    assert client.get("/api/home").json()["page_width"] == "wide"
    assert "page_width" in settings_chat.WORDS and any(s.key == "page_width" for s in settings_chat.changeable())
