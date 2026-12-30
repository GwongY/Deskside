"""The endpoints behind the chat record, the memory page, scheduled tasks and the approval history."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from secretary.chat import threads
from secretary.store.db import connect

H = {"X-Secretary-Request": "1"}


@pytest.fixture
def app(tmp_path):
    from test_ai_router import FakeRouterLLM, _make_service

    from secretary.dashboard.app import create_dashboard_app

    svc = _make_service(tmp_path, FakeRouterLLM([]))
    return TestClient(create_dashboard_app(svc.db_path, settings=svc.settings, llm=FakeRouterLLM([])), base_url="http://127.0.0.1:8000"), svc


def test_everything_can_be_seen_and_changed(app):
    client, svc = app
    from datetime import datetime

    c = connect(svc.db_path)
    threads.save(c, "k", "hello", "Hi!", now=datetime.now(svc.settings.tz))
    c.close()
    assert [t["said"] for t in client.get("/api/chat/history").json()["turns"]] == ["hello"]
    assert client.post("/api/chat/clear", json={}, headers={"Origin": "https://evil.example"}).status_code == 403  # another page cannot do it
    assert client.post("/api/chat/clear", json={}, headers=H).json()["cleared"] == 1
    assert client.post("/api/chat/news", json={"after": 0}, headers=H).json() == {"turns": [], "learned": 0, **{}}

    def post(url, **body):
        return client.post(url, json=body, headers=H)
    assert post("/api/about-ai", part="ai_name", text="Momo").json()["text"] == "Momo"
    assert client.get("/api/about-ai").json()["parts"]["ai_name"] == "Momo"
    assert post("/api/about-ai", part="paused", text="1").status_code == 400
    assert post("/api/memory-facts", do="add", text="I like tea").json()["ok"]
    fact = client.get("/api/memory-facts").json()["facts"][0]
    assert post("/api/memory-facts", do="source", source="mail", on=False).json()["ok"]
    assert client.get("/api/memory-facts").json()["sources"] == {"chat": True, "mail": False, "calendar": True}
    assert post("/api/memory-facts", do="forget", id=fact["id"]).json()["ok"]
    assert post("/api/scheduled", do="save", text="What is due?", kind="ask", at="08:30", days=[0, 1]).json()["ok"]
    task = client.get("/api/scheduled").json()["tasks"][0]
    assert task["when"] == "Every Monday, Tuesday at 08:30"
    assert post("/api/scheduled", do="save", text="x", kind="ask", at="late", days=[0]).status_code == 400
    assert post("/api/scheduled", do="delete", id=task["id"]).json()["ok"]
    assert client.get("/api/approval-history").json() == {"rows": [], "more": False}


def test_app_opens_on_home_and_keeps_first_start_guide(app):
    client, _svc = app
    html = client.get("/").text
    assert '<button type="button" data-view="home" aria-current="page">' in html
    assert 'id="nav-ask" aria-current="page"' not in html
    assert "var h = (location.hash || '').replace('#', '') || 'home';" in html
    assert "showView(VIEWS.indexOf(h) < 0 ? 'home' : h);" in html
    assert "getJSON('/api/first-start').then(function (d) { if (d.show) Guide.open(0); })" in html
    assert "hello-setup" not in html
