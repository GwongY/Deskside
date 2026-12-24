import asyncio

import httpx
import pytest

from secretary.chat.intents import OpenSitesIntent, RunPortalGoalIntent
from secretary.chat.open_sites import parse
from secretary.chat.service import UnifiedChatService
from secretary.collectors import cdp
from secretary.config import Settings
from secretary.store import repo
from secretary.store.db import connect


COURSES = ("Canvas", "Blackboard")


@pytest.mark.parametrize("question, expected", [
    ("open canvas and blackboard", COURSES),
    ("Could you pull up both Canvas and Blackboard in separate tabs please?", COURSES),
    ("bring up my two course sites", COURSES),
    ("Canvas 同 Blackboard 都開", COURSES),
    ("blackboard too", ("Blackboard",)),
    ("leave Canvas where it is and open Blackboard in another tab", ("Blackboard",)),
    ("don't open blackboard in current canvas site, you overwrite canvas", ("Blackboard",)),
    ("open Canvas and show my courses", ()),
    ("don't open blackboard", ()),
    ("open Canvas and submit", ()),
])
def test_exact_requests_only(question, expected):
    direct = parse(question, [*COURSES, "Outlook"], courses=COURSES)
    assert tuple(direct.names if direct else ()) == expected


def test_existing_tabs_never_navigated():
    requests = []

    def respond(req):
        requests.append((req.method, req.url.path))
        if req.url.path == "/json/list":
            return httpx.Response(200, json=[{"type": "page", "id": "ABC", "url": "https://canvas.test/class"}])
        return httpx.Response(200)

    states = cdp.open_site_tabs("http://127.0.0.1:9333", ["https://canvas.test/", "https://bb.test/"],
                                transport=httpx.MockTransport(respond))
    assert states == ["existing", "opened"]
    assert requests == [("GET", "/json/list"), ("GET", "/json/activate/ABC"), ("PUT", "/json/new")]


def test_open_starts_once_then_stops_without_planning(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    svc = UnifiedChatService(db, Settings(_env_file=None, db_path=db), llm=object())
    conn = connect(db)
    repo.ensure_default_sites(conn, now=svc._now())
    conn.close()
    launched, tabs = [], []

    def open_tabs(url, targets):
        if not launched:
            raise cdp.CDPConnectionError("closed")
        tabs.append(targets)
        return ["opened"] * len(targets)

    monkeypatch.setattr(cdp, "open_site_tabs", open_tabs)
    monkeypatch.setattr(svc, "_start_agent_chrome", lambda: (launched.append(True) or 0, "ok"))
    monkeypatch.setattr(svc, "_route", lambda text: pytest.fail("model should not be called"))
    for text in ("open canvas and blackboard", "retry", "blackboard too", "the other one"):
        env = asyncio.run(svc.parse_intent(text))
        assert isinstance(env.parsed, OpenSitesIntent)
        assert not svc.should_use_agent_loop(text, env)
        asyncio.run(svc.execute_safe_intent(env.parsed))
    assert launched == [True]
    assert len(tabs[0]) == 2 and tabs[0] == tabs[1] == tabs[3] + tabs[2]
    svc.llm = None
    assert isinstance(asyncio.run(svc.parse_intent("open Canvas and show my courses")).parsed, RunPortalGoalIntent)
