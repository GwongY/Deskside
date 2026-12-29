"""Pressing an item opens the message it came from; the address to open never comes from the message. Offline."""
from __future__ import annotations

import pytest

from helpers import NOW
from secretary.config import Settings
from secretary.dashboard import source_link
from secretary.dashboard.page import page_html
from secretary.store import repo
from secretary.store.db import connect
from test_trust_provenance import LMS_DUE, ORG_DUE, _client, add_item


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "t.db", data_label="simulated")


@pytest.fixture
def conn(settings):
    c = connect(settings.db_path)
    repo.ensure_default_sites(c, now=NOW)
    yield c
    c.close()


@pytest.fixture
def opened(monkeypatch):
    urls: list[str] = []
    monkeypatch.setattr(source_link, "open_in_browser", lambda url: urls.append(url) or True)
    return urls


def test_the_message_is_shown_with_its_quote(settings, conn):
    item_id, _, _ = add_item(conn, kind="outlook", source="outlook:Registry <reg@example.edu>", due=ORG_DUE,
                             quote="Register by 5 Dec", subject='Course "registration"', ext="email_1")
    conn.commit()
    body = _client(settings).get(f"/api/items/{item_id}/source").json()
    assert body["text"] == "Register by 5 Dec" and body["evidence_quote"] == "Register by 5 Dec"
    assert body["open_label"] == "Find it in Gmail" and "mail.google.com" not in str(body)
    assert _client(settings).get("/api/items/99999/source").status_code == 404


def test_gmail_is_searched_by_subject(settings, conn, opened):
    item_id, _, _ = add_item(conn, kind="outlook", source="outlook:Registry <reg@example.edu>", due=ORG_DUE,
                             quote="see https://evil.example", subject='Course "registration"', ext="email_1")
    conn.commit()
    assert _client(settings).post(f"/api/items/{item_id}/open-source", json={}).json()["ok"]
    assert opened[0].startswith("https://mail.google.com/mail/") and "evil" not in opened[0]


@pytest.mark.parametrize("path, opens", [("https://{host}/lab2", True), ("http://{host}/lab2", False),
                                         ("https://evil.example/lab2", False), ("https://{host}@evil.example/x", False),
                                         ("javascript:alert(1)", False)])
def test_a_course_page_only_on_the_owners_own_site(settings, conn, opened, path, opens):
    host = next(source_link._host(s.start_url) for s in repo.list_sites(conn) if s.kind != "outlook")
    url = path.format(host=host)
    item_id, _, _ = add_item(conn, kind="blackboard", source="Blackboard ABCT2326", due=LMS_DUE, url=url)
    conn.commit()
    assert _client(settings).post(f"/api/items/{item_id}/open-source", json={}).status_code == (200 if opens else 404)
    assert opened == ([url] if opens else [])


def test_a_held_message_opens_nothing(settings, conn, opened):
    item_id, _, _ = add_item(conn, kind="outlook", source="outlook:X <x@evil.example>", due=ORG_DUE, ext="email_9")
    conn.execute("UPDATE item SET suspicious = 1 WHERE id = ?", (item_id,))
    conn.commit()
    client = _client(settings)
    assert client.get(f"/api/items/{item_id}/source").json()["open_label"] is None
    assert client.post(f"/api/items/{item_id}/open-source", json={}).status_code == 404 and not opened


def test_the_layout_of_the_page():
    html = page_html()
    home = html[html.index('id="today-scroll"'):html.index('id="pane-ask"')]
    assert 'id="home-life-box"' in home and 'id="wk-rows"' in home  # one scroll, nothing pinned under it
    menu = html[html.index('id="nav"'):html.index("</nav>")]
    assert 'data-view="ask"' in menu and "Privacy" not in menu
    assert "Open the privacy page" in html and 'id="v-privacy"' in html
