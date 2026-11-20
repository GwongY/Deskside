"""Offline tests for Feature 2: /scout <opp_id>, SSRF/redirect defense, T2 approval, clashes."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from secretary.bot import commands
from secretary.domain import Opportunity
from secretary.pipeline import live_scout
from secretary.store import repo
from tests.helpers import NOW, TZ


class _FakeScoutLLM:
    def __init__(self, result: live_scout.ScoutResult):
        self.result = result
        self.calls = 0

    def complete_json(self, *, user, schema, step, **kw):
        self.calls += 1
        assert step == "scout"
        assert kw.get("private", True) is True
        return self.result


def _settings():
    return SimpleNamespace(tz=TZ, discord_owner_id=42)


@pytest.mark.parametrize("bad_url", [
    "http://127.0.0.1:1234/v1",
    "http://localhost",
    "file:///etc/passwd",
    "http://10.0.0.5",
    "http://user:pw@x.com",
    "http://x.com:8080",
])
def test_blocked_urls_refused(bad_url: str):
    with pytest.raises(live_scout.BlockedURL):
        live_scout.check_url(bad_url)


def test_redirect_to_loopback_is_refused():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/secret"})

    transport = httpx.MockTransport(handler)
    with pytest.raises(live_scout.BlockedURL):
        live_scout.fetch_page(
            "https://example.org/start",
            resolver=lambda host, port: "93.184.216.34",
            transport=transport,
        )


def test_non_allowlisted_creates_pending_action_and_approve_runs_once(conn):
    s = _settings()
    opp_id = repo.insert_opportunity(conn, Opportunity(
        name="External AI Hackathon",
        organiser=None,
        official_url="https://example.org/hack",
        deadline=NOW + timedelta(days=5),
        deadline_time_known=False,
    ))
    fetched: list[str] = []

    def fake_fetch(url: str) -> str:
        fetched.append(url)
        return "<html><body>Official deadline is 2026-11-25. Open to HK students.</body></html>"

    llm = _FakeScoutLLM(live_scout.ScoutResult(
        organiser="HK Tech",
        deadline="2026-11-25",
        eligibility=["HK university students"],
        deliverables=["15-slide deck"],
        prizes=["HKD 50,000"],
        missing_info=[],
    ))

    # Non-allowlisted -> pending action and NO fetch
    reply, action_id = commands.cmd_scout(conn, s, opp_id, now=NOW, llm=llm, fetcher=fake_fetch)
    assert action_id is not None
    assert "has not been checked" in reply
    assert fetched == []

    # Approve runs it once
    res1 = commands.cmd_handle_action(conn, s, "ok", action_id, now=NOW, llm=llm, fetcher=fake_fetch)
    assert len(fetched) == 1
    assert llm.calls == 1
    assert "External AI Hackathon" in res1

    # Second approve does nothing
    res2 = commands.cmd_handle_action(conn, s, "ok", action_id, now=NOW, llm=llm, fetcher=fake_fetch)
    assert "already approved" in res2
    assert len(fetched) == 1


def test_reject_never_fetches(conn):
    s = _settings()
    opp_id = repo.insert_opportunity(conn, Opportunity(
        name="Unknown Comp",
        official_url="https://example.org/comp",
    ))
    fetched: list[str] = []
    _reply, action_id = commands.cmd_scout(conn, s, opp_id, now=NOW, llm=None, fetcher=lambda u: fetched.append(u) or "")
    assert action_id is not None
    out = commands.cmd_handle_action(conn, s, "no", action_id, now=NOW, llm=None, fetcher=lambda u: fetched.append(u) or "")
    assert "Rejected" in out
    assert fetched == []
    assert repo.get_action(conn, action_id)["decision"] == "rejected"


def test_made_up_deadline_ignored_and_clash_detected(conn, add_item):
    s = _settings()
    orig_due = datetime(2026, 11, 25, 0, 0, tzinfo=TZ)
    add_item(title="RS1010 Lab 3", type_="deadline", due=orig_due + timedelta(hours=12), course="RS1010")

    opp_id = repo.insert_opportunity(conn, Opportunity(
        name="PolyU AI Challenge",
        official_url="https://www.polyu.edu.hk/ai-challenge",
        deadline=orig_due,
        deadline_time_known=False,
    ))
    llm = _FakeScoutLLM(live_scout.ScoutResult(
        organiser="PolyU",
        deadline="2099-12-31",  # NOT in page text -> must be ignored
        eligibility=["Full-time PolyU students"],
        deliverables=["Demo video"],
        prizes=[],
        missing_info=[],
    ))

    reply, action_id = commands.cmd_scout(
        conn, s, opp_id, now=NOW, llm=llm,
        fetcher=lambda _u: "<html><body>PolyU AI Challenge for full-time students.</body></html>",
    )
    assert action_id is None  # allowlisted domain runs directly
    updated = repo.get_opportunity(conn, opp_id)
    assert updated is not None
    assert updated.deadline == orig_due  # hallucinated 2099-12-31 was ignored
    assert any("RS1010 Lab 3" in c for c in updated.conflicts)
    assert "PolyU AI Challenge" in reply


def test_non_owner_is_refused():
    s = _settings()
    assert commands.is_owner(999999, s) is False
    assert commands.is_owner(42, s) is True


# ---------- review fixes (21 Nov) ----------

def _page(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/html"}, text="<p>Deadline 15 December 2026</p>")


def test_redirect_to_another_unapproved_site_is_refused():
    def handler(request):
        if request.headers["host"] == "example.org":
            return httpx.Response(302, headers={"Location": "https://tracker.example.net/x"})
        return _page(request)

    with pytest.raises(live_scout.BlockedURL):
        live_scout.fetch_page("https://example.org/a", resolver=lambda h, p: "93.184.216.34",
                              transport=httpx.MockTransport(handler))


def test_same_host_redirect_is_followed_and_pinned_to_the_checked_ip():
    seen = []

    def handler(request):
        seen.append((request.url.host, request.headers["host"]))
        if request.url.path == "/a":
            return httpx.Response(301, headers={"Location": "/b"})
        return _page(request)

    text = live_scout.fetch_page("https://example.org/a", resolver=lambda h, p: "93.184.216.34",
                                 transport=httpx.MockTransport(handler))
    assert "15 December 2026" in text
    assert seen == [("93.184.216.34", "example.org")] * 2  # the IP that was checked, the real Host


@pytest.mark.parametrize("page", ["Apply by 2026-12-15.", "Deadline: 15 Dec 2026", "due 15th December",
                                  "closes December 15, 2026", "截止日期：12月15日", "by 15/12/2026"])
def test_a_deadline_written_any_common_way_counts(page):
    from datetime import date
    assert live_scout.date_on_page(date(2026, 12, 15), page)


def test_a_date_not_on_the_page_does_not_count():
    from datetime import date
    assert not live_scout.date_on_page(date(2026, 12, 15), "Deadline 16 December, results 25 Dec")


def test_an_action_is_decided_once(conn):
    action_id = repo.create_action(conn, kind="scout_url", payload={"opp_id": 1}, proposed_at=NOW)
    assert repo.decide_action(conn, action_id, "approved", decided_at=NOW)
    assert not repo.decide_action(conn, action_id, "rejected", decided_at=NOW)
    assert repo.get_action(conn, action_id)["decision"] == "approved"


def test_without_a_model_approval_stays_pending(conn):
    opp_id = repo.insert_opportunity(conn, Opportunity(name="X", official_url="https://example.org/x"))
    _reply, action_id = commands.cmd_scout(conn, _settings(), opp_id, now=NOW, llm=None)
    commands.cmd_handle_action(conn, _settings(), "ok", action_id, now=NOW, llm=None)
    assert repo.get_action(conn, action_id)["decision"] == "pending"
